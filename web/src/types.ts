export type Brand = { id: string; name: string; color: string };
export type Platform = {
  name: string;
  modes: string[];
  available?: boolean;
  reason?: string;
};
export type Capabilities = {
  platforms: Platform[];
  scenes: string[];
  questions_count: number;
  source_status: string;
  source_error?: string;
  demo: boolean;
  sync_targets?: string[];
  sync_default?: boolean;
  sync_target?: { system: string; document?: string; record_table?: string; source_table?: string; configured?: boolean } | null;
};
export type Batch = {
  parent_batch_id?: string;
  id: string;
  status: string;
  planned: number;
  completed: number;
  failed: number;
  current_platform?: string;
  error?: string;
  created_at: string;
  started_at?: string;
  finished_at?: string;
  brand_ids: string[];
  platforms: string[];
  mode: string;
  is_mock?: boolean;
  sync_status?: string;
  sync_remote?: boolean;
  sync_targets?: string[];
  jobs?: Record<string, unknown>[];
};
export type Evidence = {
  answer_quote?: string;
  type?: string;
  observation_id?: string;
  fact_id?: string;
  asset_id?: string;
  claim?: string;
  reported_claim?: string;
  id?: string;
  url?: string;
  title?: string;
  kind?: string;
  verification_status?: string;
  source_ownership?: string;
  quote?: string;
};
export type Observation = {
  requested_deep_mode?: boolean | null;
  requested_web_search?: boolean | null;
  effective_deep_mode?: boolean | null;
  effective_web_search?: boolean | null;
  conversation_url?: string;
  model?: string;
  requested_model?: string;
  effective_model?: string;
  requested_settings?: unknown;
  effective_settings?: unknown;
  question_version?: number | string;
  capture_settings?: Record<string, unknown>;
  id: string;
  brand_id: string;
  batch_id?: string;
  question: string;
  question_id?: string;
  platform: string;
  answer: string;
  status: string;
  channel: string;
  score?: number | null;
  exposure?: string;
  collected_at: string;
  is_mock?: boolean;
  sync_status?: string;
  error?: string;
  raw_capture?: string;
  raw_record?: unknown;
  evidence?: Evidence[];
  diagnoses?: Diagnosis[];
};
export type Diagnosis = {
  id: string;
  brand_id: string;
  observation_id: string;
  platform?: string;
  question?: string;
  kind: string;
  title: string;
  observation: string;
  evidence: Evidence[];
  hypothesis: string;
  unknowns: string[];
  suggested_action: string;
  acceptance: string;
  priority: string;
  status: string;
};
export type Task = {
  id: string;
  brand_id: string;
  diagnosis_id: string;
  title: string;
  action_type: string;
  status: string;
  priority: string;
  acceptance: string;
  version: number;
  fact_gate: string | boolean | Record<string, unknown>;
  created_at: string;
  required_fact_ids?: string[];
  publish_query?: string;
  publisher_mode?: string;
  content_job?: string;
  conversion_owner?: string;
  information_gain?: string;
  strategy_id?: string;
  source_observation_ids?: string[];
  related_asset_ids?: string[];
  content_brief?: ContentBrief;
  website_url?: string;
  finding?: { category?: string; title?: string; url?: string; recommendation?: string };
  events?: Record<string, unknown>[];
  executions?: Record<string, unknown>[];
  retests?: Record<string, unknown>[];
};
export type Fact = {
  id: string;
  brand_id: string;
  subject?: string;
  claim: string;
  source_url?: string;
  source_note?: string;
  status: string;
  valid_until?: string;
};
export type FactCandidate = {
  id: string;
  brand_id: string;
  subject?: string;
  claim: string;
  source_path: string;
  source_excerpt: string;
  source_hash: string;
  line_start: number;
  line_end: number;
  source_kind: string;
  status: string;
};
export type Asset = {
  id: string;
  brand_id: string;
  title: string;
  url?: string;
  body?: string;
  kind: string;
  source_ownership?: "unknown" | "owned" | "third_party";
  status?: string;
  updated_at?: string;
  topic?: string;
  user_questions?: string[];
  key_information?: string[];
  content_version?: string;
  version_group?: string;
  reviewed_fact_ids?: string[];
  geo_citable?: boolean | null;
  publications?: { id?: string; platform?: string; url?: string; published_at?: string; status?: string; version_note?: string }[];
};
export type ContentBrief = {
  user_question?: string;
  audience?: string;
  intent?: string;
  angle: string;
  main_title: string;
  alternate_titles?: string[];
  outline: { level?: string; title: string; purpose?: string; evidence_ids?: string[]; needs_material?: string[] }[];
  information_gain: string;
  verified_facts?: Fact[];
  supporting_evidence?: Evidence[];
  materials_to_collect: string[];
  channels: { name: string; reason?: string; version_difference?: string }[];
  acceptance: string[];
  retest: { questions: string[]; platforms: string[] };
  unknowns?: string[];
  writer_guidance?: { version: string; sources: string[]; rules: string[] };
};
export type ContentStrategyIdea = {
  id: string;
  run_id: string;
  brand_id: string;
  title: string;
  action_type: string;
  priority: string;
  rationale: string;
  priority_basis?: string;
  source_observation_ids: string[];
  source_observations?: { id: string; question?: string; platform?: string; collected_at?: string; answer_excerpt?: string }[];
  supporting_evidence?: Evidence[];
  related_asset_ids: string[];
  related_assets?: Asset[];
  fact_ids: string[];
  verified_facts?: Fact[];
  dedupe_status: string;
  content_brief: ContentBrief;
  review_state: string;
  task_id?: string;
  unknowns?: string[];
  created_at: string;
};
export type ContentStrategyRun = {
  run_id: string;
  ai_status: string;
  model?: string;
  provider?: string;
  prompt_version: string;
  cached: boolean;
  error?: string;
  input_tokens?: number;
  output_tokens?: number;
  cost_usd?: number | null;
  index_ready: boolean;
  observation_count: number;
  opportunities: ContentStrategyIdea[];
  excluded_observations: string[];
};
export type Trend = {
  date: string;
  brand_id: string;
  rate: number;
  samples: number;
};
export type Overview = {
  metrics: {
    pending_issues: number;
    pending_observations: number;
    suggested_actions: number;
    pending_retests: number;
    valid_samples: number;
    mention_rate: number | null;
    unbranded_samples: number;
    natural_discovery_rate: number | null;
  };
  brands: Brand[];
  trend: Trend[];
  recent_batches: Batch[];
  issues: DiagnosisGroup[];
  trend_note: string;
  tasks: Task[];
  last_monitored_at?: string;
  demo: boolean;
};
export type DiscoveryStatus =
  | "not_published"
  | "not_comparable"
  | "insufficient_data"
  | "ready";
export type DiscoveryDataQuality = {
  comparable: boolean;
  reason_codes: string[];
  cohort_count: number;
  valid_cohort_count: number;
};
export type DiscoveryMetric = {
  name?: string;
  question_type?: string;
  numerator: number;
  denominator: number;
  rate: number | null;
  status: DiscoveryStatus;
  exclusions?: { reason: string; count: number }[] | [string, number][];
};
export type DiscoveryCohort = {
  cohort_id: string;
  queue_id: string;
  queue_version: string;
  platforms: string[];
  channel: string;
  effective_config_fingerprint: string;
  alias_version: string;
  metrics?: Record<string, DiscoveryMetric>;
  exploration?: {
    question_type: string;
    valid: number;
    mentioned: number;
    rate: number | null;
    status: DiscoveryStatus;
    exclusions?: { reason: string; count: number }[] | [string, number][];
  };
  independent_by_type: {
    question_type: string;
    valid: number;
    mentioned: number;
    exclusions?: { reason: string; count: number }[] | [string, number][];
  }[];
};
export type DiscoveryMetricsResponse = {
  status: DiscoveryStatus;
  brand_id: string;
  data_quality: DiscoveryDataQuality;
  metrics: Record<string, DiscoveryMetric> | null;
  cohorts: DiscoveryCohort[];
  unassigned_exclusions?: { reason: string; count: number }[];
  exploration: {
    status: DiscoveryStatus;
    data_quality: DiscoveryDataQuality;
    published_queues: { queue_id: string; queue_version: string }[];
    metric: DiscoveryMetric | null;
    cohorts: DiscoveryCohort[];
    unassigned_exclusions: { reason: string; count: number }[];
  };
};
export type DiscoveryOpportunity = {
  id: string;
  brand_id: string;
  type: string;
  title: string;
  status?: string;
  priority?: string;
  projection_digest: string;
  allowed_action_types: string[];
  scope?: Record<string, unknown>;
  evidence?: Record<string, unknown>;
  acceptance?: Record<string, unknown>;
};
export type DiscoveryOpportunitiesResponse = {
  brand_id: string;
  opportunities: DiscoveryOpportunity[];
  competitor_analysis?: {
    opportunities?: DiscoveryOpportunity[];
    status?: string;
  };
};
export type DiscoveryWindowCoverage = {
  expected_slots: number;
  scheduled_slots: number;
  successful_slots: number;
  failed_slots: number;
  missing_slots: number;
  duplicate_slots: number;
  unknown_slots: number;
  unscheduled_slots: number;
  incomplete_slots: number;
  coverage_ratio: number | null;
  coverage_complete: boolean;
};
export type DiscoveryWindowOption = {
  id: string;
  batch_id: string;
  brand_id: string;
  start_at: string;
  end_at: string;
  status: "closed";
  plan_status: string;
  geo_core_version: string | null;
  member_set_digest: string | null;
  alias_version: string | null;
  sampling_rule_version: string;
  coverage: DiscoveryWindowCoverage;
};
export type DiscoveryWindowListResponse = {
  brand_id: string;
  items: DiscoveryWindowOption[];
};
export type DiscoveryComparisonSummary = {
  numerator: number;
  denominator: number;
  rate: number | null;
  exclusions?: { reason: string; count: number }[] | [string, number][];
};
export type DiscoveryComparisonMetric = {
  before: DiscoveryComparisonSummary;
  after: DiscoveryComparisonSummary;
  delta_percentage_points: number | null;
  status: DiscoveryStatus;
};
export type DiscoveryComparisonTypeSummary = {
  before: DiscoveryComparisonSummary;
  after: DiscoveryComparisonSummary;
};
export type DiscoveryComparisonCohort = {
  cohort_id: string;
  before?: {
    pair_validation?: Record<string, unknown> | null;
  };
  after?: {
    pair_validation?: Record<string, unknown> | null;
  };
};
export type DiscoveryWindowComparison = {
  status: DiscoveryStatus;
  reason_codes: string[];
  before_window_id: string;
  after_window_id: string;
  brand_id?: string;
  comparison_type?: "descriptive";
  before?: {
    start_at: string;
    end_at: string;
    coverage_snapshot: DiscoveryWindowCoverage;
  };
  after?: {
    start_at: string;
    end_at: string;
    coverage_snapshot: DiscoveryWindowCoverage;
  };
  metrics?: Record<string, DiscoveryComparisonMetric>;
  independent_by_type?: Record<string, DiscoveryComparisonTypeSummary>;
  cohorts?: DiscoveryComparisonCohort[];
  cohort_ids?: string[];
};
export type DiagnosisGroup = {
  id: string;
  brand_id: string;
  kind: string;
  title: string;
  observation: string;
  suggested_action: string;
  status: string;
  count: number;
  diagnosis_ids: string[];
  platforms: string[];
};
export type MonitorPayload = {
  brand_ids: string[];
  platforms: string[];
  scene?: string;
  mode: string;
  sync_remote: boolean;
  window_end_at?: string;
};
export type Preflight = {
  ok: boolean;
  question_count: number;
  planned: number;
  planned_by_platform: Record<string, number>;
  warnings: string[];
  errors: string[];
  platforms: { name: string; available: boolean; channel: string; planned: number; reason: string }[];
  sync_targets?: string[];
};

// ------------------------------------------------ Stage D: optimization units
export type UnitScopeSpec = {
  platforms: string[];
  coverage: string[];
  sample_types: string[];
  window_days: number;
};
export type UnitMetricTarget = {
  metric: string;
  platform?: string | null;
  channel?: string | null;
  comparison: string;
  target_value?: number | null;
  target_labels?: string[] | null;
};
export type UnitQuestionScopeItem = {
  question_id: string;
  question_version: number;
  scope_role: string;
  is_required: boolean;
};
export type UnitListItem = {
  id: string;
  brand_id: string;
  code: string;
  title: string;
  status: string;
  priority: number;
  cycle_no: number;
  is_mock: boolean;
  row_version: number;
  created_at: string;
  updated_at: string;
};
export type UnitListResponse = {
  items: UnitListItem[];
  total: number;
  limit: number;
  offset: number;
};
export type UnitCoverage = {
  total_questions: number;
  needs_review_count: number;
  stale_question_ids: string[];
};
export type UnitRetestEligibility = {
  unit_id: string;
  cycle_no: number;
  required_retests: number;
  qualifying_pairs: number;
  unique_pairs: number;
  candidates: Record<string, unknown>[];
  evidence_integrity_ok: boolean;
  snapshot_digest_ok: boolean;
  reason_codes: string[];
};
export type UnitDetail = {
  id: string;
  brand_id: string;
  code: string;
  title: string | null;
  objective: string;
  business_context: string;
  status: string;
  priority: number;
  cycle_no: number;
  cycle_started_at: string | null;
  owner_label: string | null;
  last_reviewed_at: string | null;
  is_mock: boolean;
  scope: UnitScopeSpec | null;
  success_criteria: Record<string, unknown>[];
  metric_targets: UnitMetricTarget[] | null;
  acceptance_policy: {
    required_retests: number;
    max_waivers: number;
    baseline_window_days: number;
    manual_review_required: boolean;
    require_quality_statement: boolean;
    allowed_alternatives: string[];
  };
  baseline_snapshot: Record<string, unknown> | null;
  baseline_batch_id: string | null;
  intent_ids: string[];
  question_scope: UnitQuestionScopeItem[];
  linked_task_ids: string[];
  coverage: UnitCoverage;
  eligibility: UnitRetestEligibility | null;
  row_version: number;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
};
export type UnitTimelineEvent = {
  id: string;
  seq: number;
  event_type: string;
  from_status: string | null;
  to_status: string;
  actor_label: string;
  reason: string | null;
  cycle_no: number;
  created_at: string;
};
export type UnitTimelineResponse = {
  unit_id: string;
  events: UnitTimelineEvent[];
};
