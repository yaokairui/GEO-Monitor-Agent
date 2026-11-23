"""Static OpenAPI contract checks for the reviewed V1.0 document.

The tests read docs/product/06-openapi-v1.0.yaml and the FastAPI route
declarations in workbench/api.py. They never import the application or touch a
database, so they stay side-effect free.
"""

import ast
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
OPENAPI_PATH = ROOT / 'docs' / 'product' / '06-openapi-v1.0.yaml'
API_PATH = ROOT / 'workbench' / 'api.py'

HTTP_METHODS = {'get', 'post', 'put', 'patch', 'delete'}

# Contract status markers defined in section 15.3 of the design document.
CONTRACT_STATUSES = {
    'existing-main-snapshot',
    'existing-local-worktree',
    'verify-local-worktree',
    'proposed',
    'deprecated',
}

# The Discovery surface that exists in the current worktree. The earlier count of
# six routes came from a GET-only scan; the adopt endpoint is a POST and is part
# of the same surface.
DISCOVERY_ROUTES = {
    ('get', '/api/discovery/registry'),
    ('get', '/api/discovery/windows'),
    ('get', '/api/discovery/windows/{window_id}/coverage'),
    ('get', '/api/discovery/windows/compare'),
    ('get', '/api/discovery/metrics'),
    ('get', '/api/discovery/opportunities'),
    ('post', '/api/discovery/opportunities/{opportunity_id}/task'),
}

# Target APIs that must stay marked as not implemented. Stage C audiences and
# intents plus Stage D optimization-units are implemented now and are checked
# by the route-contract suites below.
PROPOSED_PATHS = {
    '/api/opportunities',
    '/api/content-documents',
    '/api/publications',
}

# Implemented Stage C surface (10 operations). Kept explicit so an accidental
# route addition or a regression back to `proposed` fails the contract suite.
STAGE_C_OPERATIONS = {
    ('get', '/api/audiences'),
    ('post', '/api/audiences'),
    ('get', '/api/audiences/{audience_id}'),
    ('patch', '/api/audiences/{audience_id}'),
    ('get', '/api/intents'),
    ('post', '/api/intents'),
    ('get', '/api/intents/{intent_id}'),
    ('patch', '/api/intents/{intent_id}'),
    ('post', '/api/intents/{intent_id}/questions'),
    ('delete', '/api/intents/{intent_id}/questions/{question_id}'),
}


@pytest.fixture(scope='module')
def document():
    return yaml.safe_load(OPENAPI_PATH.read_text(encoding='utf-8'))


def _operations(document):
    for path, item in document['paths'].items():
        for method, operation in item.items():
            if method in HTTP_METHODS:
                yield method, path, operation


def _fastapi_routes():
    tree = ast.parse(API_PATH.read_text(encoding='utf-8'))
    routes = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            target = decorator.func
            if not isinstance(target, ast.Attribute):
                continue
            if not isinstance(target.value, ast.Name) or target.value.id != 'app':
                continue
            method = target.attr.lower()
            if method not in HTTP_METHODS or not decorator.args:
                continue
            argument = decorator.args[0]
            if not isinstance(argument, ast.Constant) or not isinstance(argument.value, str):
                continue
            routes[(method, argument.value)] = node
    return routes


def _is_body_parameter(annotation):
    """A Pydantic request DTO is a bare uppercase class name annotation."""
    if isinstance(annotation, ast.Name):
        return annotation.id[:1].isupper() and annotation.id != 'Annotated'
    return False


def _code_query_parameters(node, path):
    """Return {name: required} for query parameters of one route function."""
    placeholders = set(re.findall(r'{(\w+)}', path))
    positional = node.args.posonlyargs + node.args.args
    names = [item.arg for item in positional]
    defaults = node.args.defaults
    required_from = len(names) - len(defaults)
    parameters = {}
    for index, argument in enumerate(positional):
        name = argument.arg
        if name in placeholders or _is_body_parameter(argument.annotation):
            continue
        parameters[name] = index < required_from
    return parameters


def _yaml_parameters(document, operation):
    resolved = []
    for parameter in operation.get('parameters', []):
        if '$ref' in parameter:
            target = _resolve_ref(document, parameter['$ref'])
            if target is not None:
                resolved.append(target)
        else:
            resolved.append(parameter)
    return resolved


def _yaml_query_parameters(document, operation):
    parameters = {}
    for parameter in _yaml_parameters(document, operation):
        if parameter.get('in') == 'query':
            parameters[parameter['name']] = bool(parameter.get('required'))
    return parameters


def _resolve_ref(document, ref):
    if not ref.startswith('#/'):
        return None
    node = document
    for part in ref[2:].split('/'):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _walk_refs(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == '$ref' and isinstance(item, str):
                yield item
            else:
                yield from _walk_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_refs(item)


def test_document_parses_as_openapi_31(document):
    assert document['openapi'] == '3.1.0'
    assert isinstance(document['paths'], dict) and document['paths']


def test_every_operation_is_labelled(document):
    declared_tags = {tag['name'] for tag in document.get('tags', [])}
    operation_ids = []
    for method, path, operation in _operations(document):
        assert operation.get('operationId'), f'{method} {path} has no operationId'
        operation_ids.append(operation['operationId'])
        status = operation.get('x-contract-status')
        assert status in CONTRACT_STATUSES, f'{method} {path} has status {status!r}'
        for tag in operation.get('tags', []):
            assert tag in declared_tags, f'{method} {path} uses undeclared tag {tag}'
        assert operation.get('responses'), f'{method} {path} has no responses'
        assert any(str(code).startswith('2') for code in operation['responses']), (
            f'{method} {path} has no success response'
        )
    assert len(operation_ids) == len(set(operation_ids))


def test_path_parameters_are_declared(document):
    for method, path, operation in _operations(document):
        placeholders = set(re.findall(r'{(\w+)}', path))
        declared = {
            parameter['name']
            for parameter in _yaml_parameters(document, operation)
            if parameter.get('in') == 'path'
        }
        assert placeholders == declared, f'{method} {path} path parameters do not match'


def test_request_bodies_use_schemas(document):
    for method, path, operation in _operations(document):
        body = operation.get('requestBody')
        if body is None:
            continue
        schema = body['content']['application/json']['schema']
        assert '$ref' in schema, f'{method} {path} request body is not a schema reference'


def test_all_refs_resolve(document):
    missing = sorted(
        {
            ref
            for ref in _walk_refs(document)
            if _resolve_ref(document, ref) is None
        }
    )
    assert missing == []


def test_discovery_routes_in_code_match_contract(document):
    routes = _fastapi_routes()
    code_routes = {
        key for key in routes if key[1].startswith('/api/discovery')
    }
    assert code_routes == DISCOVERY_ROUTES
    documented = {
        (method, path)
        for method, path, operation in _operations(document)
        if path.startswith('/api/discovery')
    }
    assert documented == code_routes


def test_discovery_routes_are_marked_existing(document):
    for method, path, operation in _operations(document):
        if not path.startswith('/api/discovery'):
            continue
        assert operation['x-contract-status'] == 'existing-local-worktree', (
            f'{method} {path} must be marked as an existing local-worktree route'
        )


def test_discovery_query_parameters_match_code(document):
    routes = _fastapi_routes()
    for method, path, operation in _operations(document):
        key = (method, path)
        if key not in DISCOVERY_ROUTES:
            continue
        code_parameters = _code_query_parameters(routes[key], path)
        yaml_parameters = _yaml_query_parameters(document, operation)
        assert yaml_parameters == code_parameters, (
            f'{method} {path} query parameters drifted from the route signature'
        )


def test_discovery_task_request_requires_projection_digest(document):
    operation = document['paths']['/api/discovery/opportunities/{opportunity_id}/task']['post']
    schema = operation['requestBody']['content']['application/json']['schema']
    assert schema == {'$ref': '#/components/schemas/DiscoveryOpportunityTaskRequest'}
    request = document['components']['schemas']['DiscoveryOpportunityTaskRequest']
    assert set(request['required']) == {'action_type', 'expected_projection_digest'}
    assert 'optimization_unit_id' in request['properties']


def test_proposed_paths_are_not_marked_as_implemented(document):
    for path in PROPOSED_PATHS:
        assert path in document['paths'], f'{path} disappeared from the contract'
        for method, operation in document['paths'][path].items():
            if method not in HTTP_METHODS:
                continue
            assert operation['x-contract-status'] == 'proposed', (
                f'{method} {path} must stay proposed'
            )


def test_stage_c_routes_are_marked_existing(document):
    documented = {
        (method, path)
        for method, path, operation in _operations(document)
        if path.startswith(('/api/audiences', '/api/intents'))
    }
    assert documented == STAGE_C_OPERATIONS, (
        f'Stage C route set changed: {documented ^ STAGE_C_OPERATIONS}'
    )
    for method, path, operation in _operations(document):
        if (method, path) not in STAGE_C_OPERATIONS:
            continue
        assert operation['x-contract-status'] == 'existing-local-worktree', (
            f'{method} {path} must be marked as implemented'
        )


def test_stage_c_routes_in_code_match_contract(document):
    routes = _fastapi_routes()
    code_routes = {
        key for key in routes
        if key[1].startswith(('/api/audiences', '/api/intents'))
    }
    assert code_routes == STAGE_C_OPERATIONS


# ITERATION 2: PATCH collection fields are plain array/object in the published
# contract. An explicit null is a 422, never an implicit "clear".
STAGE_C_COLLECTION_FIELDS = {
    'AudienceUpdate': {
        'scenarios': 'array', 'needs': 'array', 'pain_points': 'array',
        'decision_factors': 'array', 'evidence_summary': 'object',
    },
    'IntentUpdate': {
        'audience_ids': 'array', 'context': 'object',
        'success_criteria': 'object', 'source_snapshot': 'object',
    },
}


@pytest.mark.parametrize('schema_name', sorted(STAGE_C_COLLECTION_FIELDS))
def test_stage_c_patch_collections_are_not_nullable(document, schema_name):
    schema = document['components']['schemas'][schema_name]
    assert schema['required'] == ['expected_version']
    assert schema['additionalProperties'] is False
    assert 'code' not in schema['properties'], 'code must stay immutable'
    for field, expected_type in STAGE_C_COLLECTION_FIELDS[schema_name].items():
        declared = schema['properties'][field]
        assert declared.get('type') == expected_type, (
            f'{schema_name}.{field} must not admit null'
        )


@pytest.mark.parametrize('path', ['/api/audiences', '/api/intents'])
def test_stage_c_list_brand_parameter_uses_the_brand_enum(document, path):
    refs = [
        parameter['$ref']
        for parameter in document['paths'][path]['get']['parameters']
        if '$ref' in parameter
    ]
    assert '#/components/parameters/BrandId' in refs
    assert set(_resolve_ref(document, '#/components/schemas/BrandId')['enum']) == {
        'hongdetang', 'hepu', 'mediste',
    }
