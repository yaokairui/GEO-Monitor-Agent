"""Stage D OptimizationUnit DTOs (V9 §18).

API field names follow the 07/08 contract; database column names stay the
0 008 DDL names. Translation happens only in ``optimization_service``.

Contract notes (V9):
- Create allows an *incomplete* Draft: scope / metric_targets / intent_ids /
  question_scope may be omitted; completeness is enforced at Draft->Active.
- Explicit null is rejected everywhere except ``MetricTarget.channel`` where
  omitted and null both mean "all channels of the platform".
- ``is_mock`` is server-derived; submitting it is a 422.
- ``observed_value`` / ``baseline_value`` on metric criteria are server-only.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

BRAND_EXPOSURE_LABELS = ('首位推荐', '包含推荐', '仅背景提及', '未提及')
NUMERIC_METRICS = ('score', 'mention_rate')
ALL_METRICS = NUMERIC_METRICS + ('exposure_label',)
NUMERIC_COMPARISONS = ('gte', 'lte', 'change_gte', 'change_lte')


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


# ---------------------------------------------------------------- requests

class ScopeSpec(StrictModel):
    platforms: list[str] = Field(min_length=1)
    coverage: list[str] = Field(min_length=1)
    sample_types: list[str] = Field(min_length=1)
    window_days: int = Field(ge=1, le=365)


class MetricTarget(StrictModel):
    metric: str  # validated in service against ALL_METRICS
    platform: str | None = None
    channel: str | None = None  # the ONLY general null exception (V9 P2-3)
    comparison: str  # gte/lte/change_gte/change_lte/share_gte
    target_value: float | None = None
    target_labels: list[str] | None = None  # exposure_label only


class SuccessCriterion(StrictModel):
    criterion_id: str = Field(min_length=1, max_length=100)
    kind: str  # 'metric' | 'qualitative'
    description: str = Field(min_length=1, max_length=2000)
    metric: str | None = None
    platform: str | None = None
    channel: str | None = None
    comparison: str | None = None
    target_value: float | None = None
    target_labels: list[str] | None = None
    required: bool = True


class AcceptancePolicy(StrictModel):
    required_retests: int = Field(ge=1)
    max_waivers: int = Field(ge=0)
    baseline_window_days: int = Field(ge=1, le=365)
    manual_review_required: bool
    require_quality_statement: bool
    allowed_alternatives: list[str] = Field(default_factory=list)


class QuestionScopeItem(StrictModel):
    question_id: str
    question_version: int = Field(ge=1)
    scope_role: str  # baseline/monitoring/exploratory/acceptance
    is_required: bool = True


class OptimizationUnitCreate(StrictModel):
    brand_id: str
    code: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1)               # DB column: name
    objective: str = Field(min_length=1)
    business_context: str = ''
    scope: ScopeSpec | None = None                 # Draft may defer (V9 P2-2)
    success_criteria: list[SuccessCriterion] = Field(min_length=1)
    metric_targets: list[MetricTarget] | None = None
    acceptance_policy: AcceptancePolicy
    priority: int = 3
    owner_label: str | None = None
    intent_ids: list[str] = Field(default_factory=list)
    question_scope: list[QuestionScopeItem] = Field(default_factory=list)
    actor_label: str


class OptimizationUnitUpdate(StrictModel):
    """PATCH: only explicitly present keys are written (Stage C semantics).

    ``model_fields_set`` is the precise record of what the client sent. The
    service rejects an explicit null with 422 for every field except
    ``owner_label`` — the one sanctioned nullable write field whose null
    clears the owner (06 contract). ``MetricTarget.channel`` keeps its
    approved null exception inside nested payloads.
    """
    model_config = ConfigDict(extra='forbid')

    title: str | None = None
    objective: str | None = None
    business_context: str | None = None
    scope: ScopeSpec | None = None
    success_criteria: list[SuccessCriterion] | None = None
    metric_targets: list[MetricTarget] | None = None
    acceptance_policy: AcceptancePolicy | None = None
    priority: int | None = None
    owner_label: str | None = None
    intent_ids: list[str] | None = None
    question_scope: list[QuestionScopeItem] | None = None
    expected_version: int = Field(ge=1)
    actor_label: str


class UnitTransition(StrictModel):
    target_status: str  # draft->active, paused, active(resume), completed, archived
    baseline_batch_id: str | None = None
    objective: str | None = None          # completed->active new-cycle goal only;
    scope: ScopeSpec | None = None        # completed->active new-cycle scope only;
    metric_targets: list[MetricTarget] | None = None  # ...; explicit null on any
    # of these three goal fields is a 422 (omit the field to keep the old value).
    acceptance: AcceptanceResultIn | None = None  # required for target_status=completed
    reason: str | None = None
    expected_version: int = Field(ge=1)
    actor_label: str


class QuestionScopeReviewRequest(StrictModel):
    question_version: int = Field(ge=1)
    expected_version: int = Field(ge=1)
    actor_label: str


class IntentLinkRequest(StrictModel):
    intent_id: str
    relation_type: str = 'primary'
    expected_version: int = Field(ge=1)
    actor_label: str


class TaskAssociationRequest(StrictModel):
    task_id: str
    relation_type: str = 'primary'
    expected_version: int = Field(ge=1)
    actor_label: str


# ---------------------------------------------------------------- responses

class UnitCoverage(StrictModel):
    total_questions: int
    needs_review_count: int
    stale_question_ids: list[str]


class UnitListItem(StrictModel):
    id: str
    brand_id: str
    code: str
    title: str
    status: str
    priority: int
    cycle_no: int
    is_mock: bool
    row_version: int
    created_at: str
    updated_at: str


class UnitListResponse(StrictModel):
    items: list[UnitListItem]
    total: int
    limit: int
    offset: int


class TimelineEvent(StrictModel):
    id: str
    seq: int
    event_type: str
    from_status: str | None
    to_status: str
    actor_label: str
    reason: str | None
    before_snapshot: dict
    after_snapshot: dict
    baseline_snapshot: dict | None
    cycle_no: int
    created_at: str


class TimelineResponse(StrictModel):
    unit_id: str
    events: list[TimelineEvent]


class RetestEligibility(StrictModel):
    unit_id: str
    cycle_no: int
    required_retests: int
    qualifying_pairs: int
    unique_pairs: int
    candidates: list[dict]
    evidence_integrity_ok: bool
    snapshot_digest_ok: bool
    reason_codes: list[str]


class CriterionReview(StrictModel):
    criterion_id: str
    reviewer_label: str
    outcome: str  # approved/rejected
    note: str | None = None
    reviewed_at: str


class AcceptanceResultIn(StrictModel):
    """Submitted with the active->completed transition (V9 §26)."""
    model_config = ConfigDict(extra='forbid')

    criterion_reviews: list[CriterionReview] = Field(default_factory=list)
    manual_review: CriterionReview | None = None
    data_quality_statement: str | None = None
    reason: str = Field(min_length=1, max_length=4000)
    actor_label: str


class UnitDetailResponse(StrictModel):
    model_config = ConfigDict(extra='forbid')

    id: str
    brand_id: str
    code: str
    title: str | None
    objective: str
    business_context: str
    status: str
    priority: int
    cycle_no: int
    cycle_started_at: str | None
    owner_label: str | None
    last_reviewed_at: str | None
    is_mock: bool
    scope: dict | None
    success_criteria: list[dict]
    metric_targets: list[dict] | None
    acceptance_policy: dict
    baseline_snapshot: dict | None
    baseline_batch_id: str | None
    intent_ids: list[str]
    question_scope: list[dict]
    linked_task_ids: list[str]
    coverage: UnitCoverage
    eligibility: RetestEligibility | None
    row_version: int
    created_at: str
    updated_at: str
    archived_at: str | None
