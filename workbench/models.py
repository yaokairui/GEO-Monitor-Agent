"""Request contracts for the local API; reject ambiguous or empty mutations."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator

BrandId = Literal['hongdetang', 'hepu', 'mediste']
ActionType = Literal['create_article', 'update_article', 'improve_product', 'verify_credentials',
                     'optimize_faq', 'competitor_diagnosis', 'supplement_sources', 'continue_observing',
                     'no_action', 'publish_existing', 'organize_topic', 'defer', 'optimize_website']


class Request(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    @field_validator('url', 'source_url', 'published_url', check_fields=False)
    @classmethod
    def validate_public_url(cls, value):
        if value:
            parsed = urlparse(value)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('链接须为不含凭据的 HTTP(S) 地址')
        return value


class MonitorRequest(Request):
    brand_ids: list[BrandId] = Field(min_length=1)
    platforms: list[str] = Field(min_length=1)
    scene: str | None = None
    mode: Literal['web', 'api', 'mixed'] = 'web'
    # Omitted means use the workspace policy; an explicit false is local trial mode.
    sync_remote: bool | None = None


class BatchRequest(MonitorRequest):
    idempotency_key: str = Field(min_length=1, max_length=160)
    window_end_at: datetime | None = None

    @field_validator('window_end_at', mode='before')
    @classmethod
    def validate_window_end_at(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            try:
                timestamp = value[:-1] + '+00:00' if value.endswith('Z') else value
                value = datetime.fromisoformat(timestamp)
            except ValueError as exc:
                raise ValueError('window_end_at 须为带时区的 ISO 8601 时间') from exc
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError('window_end_at 须明确包含时区')
        return value.astimezone(UTC)


class DiagnosisRequest(Request):
    brand_id: BrandId | None = None


class WebsiteScanRequest(Request):
    brand_id: BrandId
    url: str = Field(min_length=8, max_length=2048)

    @field_validator('url', mode='before')
    @classmethod
    def add_default_scheme(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if value and not value.lower().startswith(('http://', 'https://')):
                value = f'https://{value}'
        return value

    @field_validator('url')
    @classmethod
    def require_host(cls, value):
        parsed = urlparse(value)
        if not parsed.hostname:
            raise ValueError('请输入有效的官网网址')
        return value.rstrip('/')


class WebsiteTaskRequest(Request):
    finding_index: int = Field(ge=0)


class TaskRequest(Request):
    action_type: ActionType | None = None


class DiscoveryOpportunityTaskRequest(Request):
    action_type: ActionType
    expected_projection_digest: str = Field(pattern=r'^sha256:[0-9a-f]{64}$')
    optimization_unit_id: str | None = Field(default=None, min_length=1)


class TransitionRequest(Request):
    status: Literal['pending_review', 'approved', 'in_progress', 'awaiting_acceptance', 'awaiting_retest', 'closed', 'deferred', 'rejected', 'blocked']
    reason: str = Field(min_length=1, max_length=4000)
    version: int = Field(ge=1)


class ExecutionRequest(Request):
    summary: str = Field(min_length=1, max_length=20000)
    artifact_path: str | None = None
    published_url: str | None = None
    content_version: str | None = None
    version_group: str | None = None


class RetestRequest(Request):
    baseline_observation_id: str = Field(min_length=1)
    followup_observation_id: str = Field(min_length=1)
    summary: str | None = None


class FactRequest(Request):
    brand_id: BrandId
    subject: str | None = None
    claim: str = Field(min_length=1, max_length=20000)
    source_url: str | None = None
    source_note: str | None = None
    status: Literal['draft', 'verified'] = 'draft'
    valid_until: str | None = None

    @field_validator('valid_until')
    @classmethod
    def validate_date(cls, value):
        if value:
            from datetime import date
            date.fromisoformat(value)
        return value


class FactCandidateScanRequest(Request):
    brand_id: BrandId


class FactCandidateAcceptRequest(Request):
    subject: str | None = None
    claim: str | None = Field(default=None, min_length=1, max_length=20000)


class AssetRequest(Request):
    brand_id: BrandId
    title: str = Field(min_length=1, max_length=1000)
    url: str | None = None
    body: str | None = None
    kind: Literal['article', 'product', 'faq', 'video']
    source_ownership: Literal['unknown', 'owned', 'third_party'] = 'unknown'
    updated_at: str | None = None
    status: Literal['active', 'draft', 'archived'] = 'active'
    review_due: str | None = None
    topic: str | None = None
    user_questions: list[str] | None = Field(default=None, max_length=30)
    key_information: list[str] | None = Field(default=None, max_length=30)
    content_version: str | None = None
    reviewed_fact_ids: list[str] | None = Field(default=None, max_length=50)
    geo_citable: bool | None = None
    publications: list[dict] | None = Field(default=None, max_length=50)


class ImportRequest(Request):
    source: Literal['feishu_v1', 'feishu_v2', 'wecom', 'geo_article_writer', 'geo_writer_distribution', 'local_content_archive']
    records: dict[str, list] = Field(default_factory=dict)


class ObservationReview(Request):
    category_terms: list[str] = Field(default_factory=list)
    missing_product_fields: list[str] = Field(default_factory=list)
    fact_conflicts: list[dict[str, str]] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class EvidenceReview(Request):
    kind: Literal['candidate', 'body_link', 'citation', 'unknown'] | None = None
    source_ownership: Literal['unknown', 'owned', 'third_party'] | None = None
    answer_quote: str | None = None
    verification_status: Literal['unverified', 'verified', 'invalid', 'contradicted', 'broken']
    quote: str | None = None
    reason: str = Field(min_length=1)


class TaskPlanRequest(Request):
    version: int = Field(ge=1)
    required_fact_ids: list[str] = Field(default_factory=list)
    publish_query: str | None = None
    publisher_mode: Literal['official', 'affiliated_distribution'] | None = None
    content_job: Literal['brand_knowledge', 'consumer_education', 'channel_acquisition', 'manufacturing_service'] | None = None
    conversion_owner: Literal['hongdetang', 'hepu', 'mediste', 'none'] | None = None
    information_gain: str | None = None
    content_brief: dict | None = None


class ContentStrategyRequest(Request):
    brand_id: BrandId
    objective: Literal['brand_awareness', 'category_association', 'product_explanation',
                       'b2b_partnership', 'content_improvement'] = 'brand_awareness'
    channels: list[str] = Field(default_factory=list, max_length=8)
    max_tasks: int = Field(default=5, ge=1, le=10)


class StrategyIdeaUpdateRequest(Request):
    title: str = Field(min_length=1, max_length=300)
    action_type: ActionType
    priority: Literal['high', 'medium', 'low']
    rationale: str = Field(min_length=1, max_length=4000)
    content_brief: dict
    review_state: Literal['pending_review', 'approved', 'rejected'] = 'pending_review'


class RetryRequest(Request):
    idempotency_key: str = Field(min_length=1, max_length=160)


class MaterialFileRequest(Request):
    path: str = Field(min_length=1, max_length=1024)
    content_base64: str = Field(max_length=14_000_000)


class MaterialLocalRequest(Request):
    brand_id: BrandId
    files: list[MaterialFileRequest] = Field(min_length=1, max_length=100)


class MaterialReviewRequest(Request):
    asset_ids: list[str] = Field(default_factory=list, max_length=10000)
    fact_ids: list[str] = Field(default_factory=list, max_length=10000)
    decision: Literal['accept', 'reject']
    confirm_updates: bool = False


class MaterialAnalyzeRequest(Request):
    confirm: bool = False
    source_ids: list[str] = Field(default_factory=list, max_length=100)


# ---------------------------------------------------------------- Stage C DTOs
# Field names follow docs/product/06 and 06-openapi-v1.0.yaml. The service maps
# them explicitly onto the 04 database columns; existing API DTOs are untouched.

AudienceSourceKind = Literal['interview', 'analytics', 'business_hypothesis', 'other']
EvidenceStatus = Literal['hypothesis', 'verified']
AudienceStatus = Literal['draft', 'active', 'archived']
IntentStatus = Literal['draft', 'active', 'paused', 'archived']
MappingRole = Literal['primary', 'supporting', 'exploratory']

# Runtime JSON Schema overrides. A PATCH field must be optional (omittable) but
# NOT nullable: Pydantic expresses both with ``T | None = None`` and therefore
# emits ``anyOf[T, null]``, which contradicts the reviewed static contract and
# the real behaviour (an explicit null is rejected with 422). WithJsonSchema
# replaces only the generated *documentation*; validation, field validators and
# model_dump(exclude_unset=True) are untouched.
BRAND_ID_JSON_SCHEMA = {'type': 'string', 'enum': ['hongdetang', 'hepu', 'mediste']}
_STRING_ARRAY_JSON_SCHEMA = {'type': 'array', 'items': {'type': 'string'}}
_OBJECT_JSON_SCHEMA = {'type': 'object'}
# Query-parameter schema overrides for the two Stage C list routes. They mirror
# components/parameters/Limit and /Cursor in 06-openapi-v1.0.yaml exactly.
LIMIT_JSON_SCHEMA = {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50}
CURSOR_JSON_SCHEMA = {'type': 'string'}

PatchBrandId = Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)]
PatchStringArray = Annotated[list[str] | None, WithJsonSchema(_STRING_ARRAY_JSON_SCHEMA)]
PatchObject = Annotated[dict | None, WithJsonSchema(_OBJECT_JSON_SCHEMA)]

# Every collection field that is declared as a plain array/object in the
# published OpenAPI contract. Registered with check_fields=False so the shared
# validator can serve both PATCH DTOs without each field existing on both.
_STAGE_C_COLLECTION_FIELDS = (
    'scenarios', 'needs', 'pain_points', 'decision_factors', 'evidence_summary',
    'audience_ids', 'context', 'success_criteria', 'source_snapshot',
)


class StageCPatch(Request):
    """Shared PATCH contract: distinguish "omitted" from "explicitly null".

    Collection fields are ``T | None = None`` only so they can be left out, but
    the published OpenAPI schema declares them as a plain array/object (no
    null). An explicit ``null`` MUST be rejected with 422: coercing it to an
    empty collection would silently erase stored data. A field-level validator
    (rather than a model validator) keeps the offending field name in the 422
    detail. Omitted fields never reach this validator because the API layer
    uses ``model_dump(exclude_unset=True)``.

    The generated JSON Schema is post-processed to drop the ``default: null``
    annotation that ``= None`` would otherwise advertise. Omission is already
    expressed by the field not being in ``required``; a null default would
    wrongly suggest that null is an accepted value.
    """

    NULL_FORBIDDEN_FIELDS: ClassVar[frozenset[str]] = frozenset()
    # Fields whose static contract explicitly declares ``type: [T, "null"]``.
    # Every other PATCH property is non-nullable in 06-openapi-v1.0.yaml.
    NULLABLE_FIELDS: ClassVar[frozenset[str]] = frozenset({
        'source_note', 'situation', 'category', 'description', 'source_type',
    })

    @field_validator(*_STAGE_C_COLLECTION_FIELDS, mode='before', check_fields=False)
    @classmethod
    def reject_explicit_null_collections(cls, value, info):
        if value is None and info.field_name in cls.NULL_FORBIDDEN_FIELDS:
            raise ValueError(
                f'{info.field_name} 不接受显式 null；'
                '省略表示保留原值，传空数组/对象表示清空'
            )
        return value

    @classmethod
    def __get_pydantic_json_schema__(cls, schema, handler):
        """Make the runtime document describe the real PATCH contract.

        Pydantic uses ``T | None = None`` for every omittable field and emits
        ``anyOf[T, null]`` plus ``default: null``. Neither is true here: an
        explicit null is rejected with 422 -- by the collection validator for
        the nine collection fields, and by the Service's scope guard for
        ``brand_id`` (an explicit ``brand_id=null`` is never silently ignored).
        Omission is already expressed by the property not being required.
        Fields whose static contract really allows null are left untouched.
        """
        document = handler(schema)
        for name, property_schema in document.get('properties', {}).items():
            if not isinstance(property_schema, dict):
                continue
            if 'default' in property_schema and property_schema['default'] is None:
                property_schema.pop('default')
            if name in cls.NULLABLE_FIELDS:
                continue
            branches = property_schema.get('anyOf')
            if not branches:
                continue
            non_null = [item for item in branches if item.get('type') != 'null']
            nulls = [item for item in branches if item.get('type') == 'null']
            if len(non_null) == 1 and len(nulls) == 1:
                property_schema.pop('anyOf')
                property_schema.update(non_null[0])
        return document


class AudienceCreate(Request):
    brand_id: BrandId
    name: str = Field(min_length=1, max_length=200)
    definition: str = Field(min_length=1, max_length=4000)
    code: str | None = Field(default=None, max_length=100)
    scenarios: list[str] = Field(default_factory=list)
    needs: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    decision_factors: list[str] = Field(default_factory=list)
    evidence_summary: dict = Field(default_factory=dict)
    source_kind: AudienceSourceKind
    source_note: str | None = None
    evidence_status: EvidenceStatus = 'hypothesis'
    status: AudienceStatus = 'draft'


class AudienceUpdate(StageCPatch):
    """Independent PATCH contract: only explicitly submitted fields are applied.

    It deliberately does NOT inherit ``AudienceCreate``. Create's defaults
    (``status='draft'``, ``evidence_status='hypothesis'``, empty arrays) would
    be serialised by ``model_dump()`` and silently overwrite stored values.
    ``code`` is immutable and therefore absent; ``extra='forbid'`` rejects it
    with 422 instead of silently ignoring it. ``brand_id`` is optional and,
    when present, is a scope assertion (it can never be changed).
    """

    NULL_FORBIDDEN_FIELDS = frozenset({
        'scenarios', 'needs', 'pain_points', 'decision_factors',
        'evidence_summary',
    })

    expected_version: int = Field(ge=1)
    brand_id: PatchBrandId = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    definition: str | None = Field(default=None, min_length=1, max_length=4000)
    scenarios: PatchStringArray = None
    needs: PatchStringArray = None
    pain_points: PatchStringArray = None
    decision_factors: PatchStringArray = None
    evidence_summary: PatchObject = None
    source_kind: AudienceSourceKind | None = None
    source_note: str | None = None
    evidence_status: EvidenceStatus | None = None
    status: AudienceStatus | None = None


class IntentCreate(Request):
    brand_id: BrandId
    name: str = Field(min_length=1, max_length=200)
    user_job: str = Field(min_length=1, max_length=4000)
    situation: str | None = None
    desired_outcome: str = Field(min_length=1, max_length=4000)
    audience_ids: list[str] = Field(default_factory=list)
    code: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=100)
    description: str | None = None
    context: dict = Field(default_factory=dict)
    success_criteria: dict = Field(default_factory=dict)
    priority: int = Field(default=3, ge=1, le=5)
    source_type: str | None = Field(default=None, max_length=100)
    source_snapshot: dict = Field(default_factory=dict)
    status: IntentStatus = 'draft'


class IntentUpdate(StageCPatch):
    """Independent PATCH contract for UserIntent (see AudienceUpdate).

    ``audience_ids`` absent means "leave every existing link untouched"; an
    explicitly submitted list is reconciled as a diff. ``code`` is immutable and
    is not accepted here. ``brand_id`` is an optional scope assertion.
    """

    NULL_FORBIDDEN_FIELDS = frozenset({
        'audience_ids', 'context', 'success_criteria', 'source_snapshot',
    })

    expected_version: int = Field(ge=1)
    brand_id: PatchBrandId = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    user_job: str | None = Field(default=None, min_length=1, max_length=4000)
    situation: str | None = None
    desired_outcome: str | None = Field(default=None, min_length=1, max_length=4000)
    audience_ids: PatchStringArray = None
    category: str | None = Field(default=None, max_length=100)
    description: str | None = None
    context: PatchObject = None
    success_criteria: PatchObject = None
    priority: int | None = Field(default=None, ge=1, le=5)
    source_type: str | None = Field(default=None, max_length=100)
    source_snapshot: PatchObject = None
    status: IntentStatus | None = None


class IntentQuestionLinkCreate(Request):
    question_id: str = Field(min_length=1)
    question_version: int = Field(ge=1)
    role: MappingRole
    coverage_note: str = Field(min_length=1, max_length=2000)
