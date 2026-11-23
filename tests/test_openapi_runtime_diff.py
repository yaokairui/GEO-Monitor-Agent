"""Compare the runtime FastAPI document with the reviewed static OpenAPI file.

Stage B requires an explicit, testable explanation for every difference between
``app.openapi()`` and ``docs/product/06-openapi-v1.0.yaml``. The app is built on a
temporary SQLite file; no worker, collector or network call is started.
"""

from pathlib import Path

import pytest
import yaml
from db_fixture import make_store
from fastapi.testclient import TestClient

from workbench.api import create_app

ROOT = Path(__file__).resolve().parents[1]
OPENAPI_PATH = ROOT / 'docs' / 'product' / '06-openapi-v1.0.yaml'
HTTP_METHODS = {'get', 'post', 'put', 'patch', 'delete'}


class RuntimeStub:
    demo = False

    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}

    def capabilities(self):
        return {'platforms': [], 'scenes': [], 'questions_count': 0}


@pytest.fixture(scope='module')
def runtime_paths(runtime_document):
    return runtime_document['paths']


@pytest.fixture(scope='module')
def static_document():
    return yaml.safe_load(OPENAPI_PATH.read_text(encoding='utf-8'))


@pytest.fixture(scope='module')
def static_paths(static_document):
    return static_document['paths']


@pytest.fixture(scope='module')
def runtime_document(tmp_path_factory):
    directory = tmp_path_factory.mktemp('openapi-runtime-schema')
    store = make_store(directory / 'contract.db')
    app = create_app(store, RuntimeStub())
    TestClient(app, base_url='http://localhost')
    return app.openapi()


def _operations(paths):
    operations = {}
    for path, item in paths.items():
        for method, operation in item.items():
            if method in HTTP_METHODS:
                operations[(method.upper(), path)] = operation
    return operations


def test_no_implemented_route_is_missing_from_the_contract(runtime_paths, static_paths):
    runtime = _operations(runtime_paths)
    static = _operations(static_paths)
    missing = sorted(set(runtime) - set(static))
    assert missing == [], f'runtime routes missing from the contract: {missing}'


def test_static_only_routes_are_proposed(runtime_paths, static_paths):
    runtime = _operations(runtime_paths)
    static = _operations(static_paths)
    unimplemented = set(static) - set(runtime)
    assert unimplemented, 'expected the proposed target surface to remain documented'
    wrong = sorted(
        f'{method} {path} -> {static[(method, path)].get("x-contract-status")}'
        for method, path in unimplemented
        if static[(method, path)].get('x-contract-status') != 'proposed'
    )
    assert wrong == [], f'undocumented as proposed: {wrong}'


def test_implemented_routes_are_marked_as_existing(runtime_paths, static_paths):
    runtime = _operations(runtime_paths)
    static = _operations(static_paths)
    wrong = sorted(
        f'{method} {path} -> {static[(method, path)].get("x-contract-status")}'
        for method, path in set(runtime) & set(static)
        if static[(method, path)].get('x-contract-status') not in {
            'existing-main-snapshot',
            'existing-local-worktree',
        }
    )
    assert wrong == [], f'implemented routes not marked as existing: {wrong}'


def test_difference_count_matches_reviewed_expectation(runtime_paths, static_paths):
    """Pin the reviewed gap so an accidental contract or route change is visible."""
    runtime = _operations(runtime_paths)
    static = _operations(static_paths)
    # Stage D implemented 11 previously proposed operations and added 5 new
    # contract-only operations, so the runtime surface grew from 72 to 83,
    # the static surface grew from 93 to 98, and the reviewed gap shrank
    # from 21 to 16.
    assert len(runtime) == 83
    assert len(static) == 98
    assert len(set(static) - set(runtime)) == 15


def _parameter(operation, name):
    """FastAPI emits query parameters inline, so no $ref resolution is needed."""
    for parameter in operation.get('parameters', []):
        if parameter.get('name') == name:
            return parameter
    return None


def _resolve(ref, document):
    node = document
    for part in ref.lstrip('#/').split('/'):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def test_stage_c_list_brand_scope_matches_the_static_brand_enum(
    runtime_document, static_document,
):
    """Runtime BrandId must be a non-nullable enum matching the static contract.

    ITERATION 2 aligned the enum; ITERATION 3 removed the misleading ``null``
    branch: "optional" is expressed by ``required: false``, not nullability.
    """
    static_enum = set(
        _resolve(
            static_document['components']['parameters']['BrandId']['schema']['$ref'],
            static_document,
        )['enum']
    )
    assert static_enum == {'hongdetang', 'hepu', 'mediste'}

    for path in ('/api/audiences', '/api/intents'):
        operation = runtime_document['paths'][path]['get']
        parameter = _parameter(operation, 'brand_id')
        assert parameter is not None, f'{path} has no brand_id parameter'
        assert parameter['in'] == 'query' and parameter['required'] is False
        schema = parameter['schema']
        branches = schema.get('anyOf', [schema])
        enum_values = {
            value
            for branch in branches
            for value in branch.get('enum', [])
        }
        assert enum_values == static_enum, (
            f'{path} runtime brand_id enum drifted from the static BrandId'
        )
        # "Optional" is expressed by required=false, NOT by a nullable schema.
        # The static BrandId parameter declares a plain enum with no null type,
        # and the runtime document must say the same thing.
        assert not any(branch.get('type') == 'null' for branch in branches), (
            f'{path} brand_id must not be nullable in the runtime schema'
        )


# ---------------------------------------------------------------- ITERATION 3
# P2-4: runtime request-body schemas must describe the same non-nullable PATCH
# contract as the reviewed static document, not just reject null at runtime.
PATCH_COLLECTION_FIELDS = {
    'AudienceUpdate': {
        'scenarios': 'array', 'needs': 'array', 'pain_points': 'array',
        'decision_factors': 'array', 'evidence_summary': 'object',
    },
    'IntentUpdate': {
        'audience_ids': 'array', 'context': 'object',
        'success_criteria': 'object', 'source_snapshot': 'object',
    },
}
# Static contract fields that genuinely allow null (type: [T, "null"]).
PATCH_NULLABLE_FIELDS = {
    'source_note', 'situation', 'category', 'description', 'source_type',
}


def _is_nullable(prop):
    declared = prop.get('type')
    if isinstance(declared, list):
        return 'null' in declared
    if declared == 'null':
        return True
    return any(branch.get('type') == 'null' for branch in prop.get('anyOf', []))


def _concrete_types(prop):
    declared = prop.get('type')
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return set(declared) - {'null'}
    return {
        branch['type'] for branch in prop.get('anyOf', [])
        if 'type' in branch and branch['type'] != 'null'
    }


@pytest.mark.parametrize('schema_name', sorted(PATCH_COLLECTION_FIELDS))
def test_runtime_patch_request_body_matches_static_nullability(
    runtime_document, static_document, schema_name,
):
    """All 9 collection fields + PATCH brand_id must be non-nullable at runtime."""
    runtime = runtime_document['components']['schemas'][schema_name]
    static = static_document['components']['schemas'][schema_name]

    assert runtime['required'] == static['required'] == ['expected_version']
    assert runtime['additionalProperties'] is False
    assert static['additionalProperties'] is False
    assert 'code' not in runtime['properties']

    for field, expected_type in PATCH_COLLECTION_FIELDS[schema_name].items():
        prop = runtime['properties'][field]
        assert prop.get('type') == expected_type, (
            f'runtime {schema_name}.{field} is not a plain {expected_type}'
        )
        assert not _is_nullable(prop), f'runtime {schema_name}.{field} admits null'
        assert 'default' not in prop, f'runtime {schema_name}.{field} advertises a null default'
        # Static and runtime must agree on the concrete type.
        assert _concrete_types(static['properties'][field]) == {expected_type}

    # PATCH brand_id: a non-nullable BrandId enum, with the same enum values as
    # the static $ref target. Omission remains legal (not in `required`).
    brand = runtime['properties']['brand_id']
    assert not _is_nullable(brand)
    assert 'default' not in brand
    assert 'brand_id' not in runtime['required']
    static_brand = _resolve(
        static['properties']['brand_id']['$ref'], static_document
    )
    assert set(brand['enum']) == set(static_brand['enum'])


@pytest.mark.parametrize('schema_name', sorted(PATCH_COLLECTION_FIELDS))
def test_runtime_and_static_patch_fields_agree_field_by_field(
    runtime_document, static_document, schema_name,
):
    """Every PATCH property: static nullability == runtime nullability.

    The 5 fields declared ``[T, "null"]`` in the static contract are the only
    ones allowed to remain nullable; everything else must be non-nullable in
    both documents.
    """
    runtime = runtime_document['components']['schemas'][schema_name]
    static = static_document['components']['schemas'][schema_name]
    assert set(runtime['properties']) == set(static['properties']), (
        f'{schema_name} field sets drifted'
    )
    for field, runtime_prop in runtime['properties'].items():
        static_prop = static['properties'][field]
        should_be_nullable = field in PATCH_NULLABLE_FIELDS
        assert _is_nullable(runtime_prop) is should_be_nullable, (
            f'runtime {schema_name}.{field} nullability mismatch'
        )
        assert _is_nullable(static_prop) is should_be_nullable, (
            f'static {schema_name}.{field} nullability mismatch'
        )
        assert 'default' not in runtime_prop or runtime_prop['default'] is not None
        # Compare concrete types, allowing a static $ref for BrandId.
        if '$ref' in static_prop:
            static_prop = _resolve(static_prop['$ref'], static_document)
        assert _concrete_types(runtime_prop) == _concrete_types(static_prop), (
            f'{schema_name}.{field} concrete types differ between documents'
        )


@pytest.mark.parametrize('path,schema_name', [
    ('/api/audiences/{audience_id}', 'AudienceUpdate'),
    ('/api/intents/{intent_id}', 'IntentUpdate'),
])
def test_patch_request_bodies_reference_the_aligned_schema(
    runtime_document, static_document, path, schema_name,
):
    """Both documents must point the PATCH body at the same named schema."""
    runtime_ref = runtime_document['paths'][path]['patch']['requestBody'][
        'content']['application/json']['schema']
    static_ref = static_document['paths'][path]['patch']['requestBody'][
        'content']['application/json']['schema']
    assert runtime_ref['$ref'].endswith('/' + schema_name)
    assert static_ref['$ref'].endswith('/' + schema_name)


def test_non_nullable_runtime_schema_matches_real_http_rejection(tmp_path):
    """The document and the endpoint must agree: non-nullable means 422 on null.

    Guards against a regression where only the generated schema is fixed but
    the field silently accepts null again (or vice versa).
    """
    from workbench.audience_intent_service import AudienceIntentService

    store = make_store(tmp_path / 'schema-behaviour.db')
    app = create_app(store, RuntimeStub())
    client = TestClient(app, base_url='http://localhost')
    service = AudienceIntentService(store)
    audience = service.create_audience({
        'brand_id': 'hepu', 'name': '成分关注者', 'definition': '关注成分',
        'scenarios': ['购买前比较'], 'source_kind': 'business_hypothesis',
    })
    intent = service.create_intent({
        'brand_id': 'hepu', 'name': '比较场景', 'user_job': '了解差异',
        'desired_outcome': '获得建议', 'audience_ids': [audience['id']],
    })
    runtime = app.openapi()['components']['schemas']

    cases = (
        ('AudienceUpdate', f'/api/audiences/{audience["id"]}', audience['version'],
         'scenarios', audience['scenarios'], 'scenarios'),
        ('IntentUpdate', f'/api/intents/{intent["id"]}', intent['version'],
         'audience_ids', [audience['id']], 'audience_ids'),
    )
    for schema_name, path, version, field, original, read_key in cases:
        assert not _is_nullable(runtime[schema_name]['properties'][field])
        response = client.patch(path, json={field: None, 'expected_version': version})
        assert response.status_code == 422, f'{path} accepted null for {field}'
        unchanged = client.get(path).json()
        assert unchanged[read_key] == original, f'{field} was silently cleared'


# ---------------------------------------------------------------- ITERATION 4
# P2-5: all THREE list query parameters must match their static $ref targets,
# not just brand_id. Static references are resolved before comparison.
STAGE_C_LIST_PATHS = ('/api/audiences', '/api/intents')
STAGE_C_QUERY_REF_NAMES = ('BrandId', 'Limit', 'Cursor')


def _static_parameter(static_document, ref):
    return _resolve(ref, static_document)


def _resolved_schema(parameter, document):
    schema = parameter['schema']
    if '$ref' in schema:
        return _resolve(schema['$ref'], document)
    return schema


@pytest.mark.parametrize('path', STAGE_C_LIST_PATHS)
def test_stage_c_list_query_parameters_use_the_same_static_refs(
    runtime_document, static_document, path,
):
    """Both documents must declare exactly the same three query parameters."""
    static_params = static_document['paths'][path]['get']['parameters']
    static_refs = [item['$ref'] for item in static_params]
    assert [ref.split('/')[-1] for ref in static_refs] == list(
        STAGE_C_QUERY_REF_NAMES
    ), f'{path} static parameter refs changed'
    runtime_names = [
        parameter['name']
        for parameter in runtime_document['paths'][path]['get']['parameters']
    ]
    assert runtime_names == [
        _static_parameter(static_document, ref)['name'] for ref in static_refs
    ]


@pytest.mark.parametrize('path', STAGE_C_LIST_PATHS)
def test_stage_c_list_query_schemas_match_static_field_by_field(
    runtime_document, static_document, path,
):
    """ITERATION 4: limit/cursor/brand_id schemas equal their static targets.

    ``limit`` must carry minimum=1, maximum=200, default=50; ``cursor`` must be
    a plain non-nullable string; ``brand_id`` must be a non-nullable BrandId
    enum with no ``default: null`` residue.
    """
    runtime_params = {
        item['name']: item
        for item in runtime_document['paths'][path]['get']['parameters']
    }
    for ref in (
        item['$ref']
        for item in static_document['paths'][path]['get']['parameters']
    ):
        static_param = _static_parameter(static_document, ref)
        name = static_param['name']
        runtime_param = runtime_params[name]
        assert runtime_param['in'] == static_param['in'] == 'query'
        assert runtime_param['required'] is False
        assert static_param.get('required', False) is False

        static_schema = _resolved_schema(static_param, static_document)
        runtime_schema = runtime_param['schema']
        for key, value in static_schema.items():
            assert runtime_schema.get(key) == value, (
                f'{path} {name}: runtime {key}={runtime_schema.get(key)!r} '
                f'!= static {value!r}'
            )
        assert not _is_nullable(runtime_schema), (
            f'{path} {name} must not be nullable'
        )
        assert runtime_schema.get('default', 'absent') is not None, (
            f'{path} {name} must not advertise default: null'
        )


@pytest.mark.parametrize('path', STAGE_C_LIST_PATHS)
def test_stage_c_list_query_constraints_are_explicit(
    runtime_document, path,
):
    """Pin the three concrete constraints even if the static file drifts."""
    params = {
        item['name']: item['schema']
        for item in runtime_document['paths'][path]['get']['parameters']
    }
    assert params['limit']['type'] == 'integer'
    assert params['limit']['minimum'] == 1
    assert params['limit']['maximum'] == 200
    assert params['limit']['default'] == 50
    assert params['cursor']['type'] == 'string'
    assert 'anyOf' not in params['cursor']
    assert 'default' not in params['cursor']
    assert params['brand_id']['type'] == 'string'
    assert set(params['brand_id']['enum']) == {'hongdetang', 'hepu', 'mediste'}
    assert 'default' not in params['brand_id']


@pytest.mark.parametrize('path', STAGE_C_LIST_PATHS)
def test_stage_c_list_query_behaviour_still_matches_schema(tmp_path, path):
    """Schema constraints must correspond to real endpoint behaviour."""
    store = make_store(tmp_path / f'query-{path.strip("/").replace("/", "-")}.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    # Omitting every optional parameter keeps its default.
    assert client.get(path).status_code == 200
    assert client.get(f'{path}?limit=1').status_code == 200
    assert client.get(f'{path}?cursor=0').status_code == 200
    # Service still enforces the documented bounds (not only the schema).
    assert client.get(f'{path}?limit=0').status_code == 422
    assert client.get(f'{path}?limit=201').status_code == 422
    assert client.get(f'{path}?brand_id=not-a-brand').status_code == 422
