"""Request contracts for the local API; reject ambiguous or empty mutations."""
from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
