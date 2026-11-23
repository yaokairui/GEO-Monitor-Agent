# discovery-opportunity-cohort-comparison Specification

## Purpose

定义 Discovery 采样窗口的完整性与跨窗口描述性比较能力：从已验证的 `geo-core` 发布冻结预期采样位置，按 UTC 半开窗口记录覆盖与迟到重试的排除结果，并在 Overview 中只读比较两个完整队列的三项基线率。未发布、覆盖不完整、版本或身份不一致时必须返回明确状态与原因码，不得以估计值、补造版本或改写历史数据代替。

## Requirements

### Requirement: Sampling plans freeze the expected published queue
The system SHALL create a sampling plan only from a validated, brand-specific immutable `geo-core` release and SHALL enumerate its complete published member set before inspecting local enabled questions or calling `Runtime._select()`. A plan SHALL freeze the brand, exact release version and member-set digest, each member's stable question ID, question version, mutually exclusive question type and applicable platforms, alias version, sampling-rule version, and creation time. It SHALL also freeze `platform_channel_assignments`, with each assignment identifying its question ID/version, platform, actual effective channel, and that position's verified effective-configuration fingerprint. It SHALL enumerate one expected slot for every published member and applicable platform assignment; assignment values MUST NOT be formed by a global channel/configuration Cartesian product. A platform not listed as applicable SHALL NOT create an expected slot. Local question/version mismatches or disabled local questions MUST remain in the expected-slot audit as unscheduled positions with a concrete reason. Missing or unknown required identity or configuration evidence SHALL leave the affected plan/slot unavailable for comparable sampling; the system MUST NOT infer it from current question configuration or request parameters. The initial sampling rule SHALL expect one slot per member-platform assignment per window; additional repeats MUST use an explicit sample ordinal under a new sampling-rule version.

#### Scenario: Plan uses the published member snapshot
- **WHEN** a validated fixed-set release contains members with explicit applicable-platform sets
- **THEN** the plan freezes that exact release and digest and enumerates each published member × applicable platform's explicit frozen assignment; the actual channel and position-level configuration are assignment attributes, not independent global cross-product dimensions

#### Scenario: Current questions differ from the published release
- **WHEN** current enabled questions or versions differ from the referenced immutable release
- **THEN** the plan uses only the release membership and does not silently include, replace, or rewrite members

#### Scenario: A platform's actual channel differs from its planned assignment
- **WHEN** a successful-looking observation uses a channel other than the channel frozen for its slot
- **THEN** the slot is unknown/not-comparable with a channel-mismatch reason and is not a qualifying success

#### Scenario: Required plan metadata is unknown
- **WHEN** a required release, member, channel, alias version, or effective configuration identity is missing or cannot be validated
- **THEN** the system records an unavailable/not-comparable plan with concrete reasons and creates no complete-cohort claim

#### Scenario: Inapplicable platform is absent
- **WHEN** a published member does not apply to a selected platform
- **THEN** no expected slot is created for that member-platform combination and it is not counted as missing

#### Scenario: Repeated sampling is requested
- **WHEN** a later plan requests multiple samples per frozen member-platform assignment
- **THEN** each repeat has an explicit stable sample ordinal and sampling-rule version attached to its frozen member/platform assignment; repeats are not implicit extra denominator positions or additional channel/configuration assignments

#### Scenario: A published member is disabled locally
- **WHEN** an immutable release contains a member but the local question is disabled, missing, or version-mismatched
- **THEN** every otherwise applicable expected slot remains in the plan audit as unscheduled with a concrete mapping reason; the plan does not derive its member set from enabled jobs

#### Scenario: Platform assignments have different channels or configurations
- **WHEN** two platforms or question/platform positions resolve to different actual channels or effective configuration fingerprints
- **THEN** each expected slot freezes its own assignment and the system does not create cross-product slots for channels/configurations that will not run

### Requirement: Window slots retain immutable identities and attempt lineage
Each sampling window SHALL have a stable `window_id`, an immutable sampling-plan snapshot, UTC `start_at` and `end_at` defining the half-open interval `[start_at, end_at)`, a lifecycle status (`planned`, `open`, or `closed`), and stable slot IDs for all expected positions. `planned` means the scope is frozen but sampling has not opened; `open` allows in-window sampling and retries; `closed` means the window has ended and its final coverage state is frozen. A window MUST NOT close before `end_at`. Every job, retry, batch, observation, collection timestamp, status, actual effective channel/configuration fingerprint, alias version, and source release identity SHALL be traceable to its original slot. A retry MUST remain attached to the original slot and MUST NOT increase the expected denominator. Idempotent observation replay MUST be counted once by stable observation ID. An observation with collection time outside the window MUST NOT complete that window's slot. After closure, late-arriving observations/retries SHALL remain auditable but MUST NOT rewrite the slot's final state or the window's coverage result. For each successful slot, the frozen coverage snapshot SHALL include a SHA-256 digest of the exact stored answer body used for its metrics, but MUST NOT contain answer text. Comparisons MUST verify that the current observation body matches this digest and fail closed if the digest is absent or differs.

#### Scenario: Window uses half-open UTC bounds
- **WHEN** a successful observation has `collected_at` equal to `start_at` or earlier than `end_at`
- **THEN** it is assigned to that window; an observation exactly at `end_at` belongs outside that window

#### Scenario: Window remains open at its end boundary
- **WHEN** the current time is before `end_at` or the window status is `planned`/`open`
- **THEN** the window cannot be used for queue comparison, even if every currently visible job has succeeded

#### Scenario: Window closes with unresolved positions
- **WHEN** `end_at` has passed and a position is unscheduled, failed, or incomplete
- **THEN** closing freezes that position as incomplete and the window remains not coverage-complete

#### Scenario: A retry arrives after window closure
- **WHEN** a retry or delayed observation arrives after a window has been closed
- **THEN** the attempt is retained for audit but cannot rewrite the frozen slot outcome or coverage result

#### Scenario: Failed attempt is retried successfully
- **WHEN** one slot has a failed job attempt followed by a successful retry
- **THEN** the failed attempt remains in coverage diagnostics, the retry completes the same slot, and only one successful slot is counted

#### Scenario: Idempotent observation is replayed
- **WHEN** the same stable observation ID is imported or processed more than once for a slot
- **THEN** it contributes once to slot completion and the rate denominator

#### Scenario: Multiple distinct successes claim one slot
- **WHEN** more than one non-equivalent successful observation claims the same slot
- **THEN** the slot is marked duplicate/ambiguous and is not silently resolved by choosing a record

#### Scenario: Retry completes outside the planned window
- **WHEN** a retry observation's collection timestamp falls outside its original window interval
- **THEN** the attempt lineage remains visible but that observation does not complete the original window slot

### Requirement: Window coverage is separate from metric eligibility
The system SHALL report `expected_slots`, `scheduled_slots`, `successful_slots`, `failed_slots`, `missing_slots`, `duplicate_slots`, `unknown_slots`, `coverage_complete`, and coverage ratio separately from each GEO metric's valid observation denominator. A slot SHALL be successful only when exactly one traceable observation has an explicit successful status, non-empty answer body, identifiable target brand and platform, matching published member/version/type, applicable platform, actual effective channel matching that slot's frozen assignment, verified position-level effective-configuration fingerprint and alias version, and collection time within the window. The complete published member set MUST remain represented even when a local question is disabled, missing, or version-mismatched; a slot that cannot be mapped to a job SHALL be reported as unscheduled with a concrete reason. Failures and unknown attempts MUST remain in coverage diagnostics and MUST NOT enter valid mention-rate denominators. A window SHALL be `coverage_complete` only when it is closed, expected slots are non-empty, and every expected slot has exactly one qualifying success with no missing, failed-only, duplicate, unknown, or identity-conflict condition. A zero expected-slot count MUST NOT be reported as a complete window or as a zero-percent rate.

#### Scenario: Every expected slot has one valid success
- **WHEN** all non-empty expected slots have exactly one qualifying in-window success and no unresolved identity issue
- **THEN** the window reports `coverage_complete=true` and the coverage ratio uses successful slots divided by expected slots

#### Scenario: A slot was never scheduled
- **WHEN** a plan contains an expected slot but no job was created for it
- **THEN** the slot is reported as missing/unscheduled and the window is not complete

#### Scenario: A job fails without a successful retry
- **WHEN** a slot has attempts but none yields one qualifying success
- **THEN** it is reported as failed/incomplete, excluded from metric denominators, and prevents complete coverage

#### Scenario: A successful observation has missing required evidence
- **WHEN** a record is nominally successful but a required release, question version, platform, channel, configuration, alias, status, or target-brand association is unknown or mismatched
- **THEN** the slot is unknown/not-comparable with a concrete reason and is not counted as a valid success

#### Scenario: Window has no expected positions
- **WHEN** the expected position set is empty
- **THEN** coverage is incomplete or unavailable, rates remain null, and the system does not return zero percent

#### Scenario: Coverage is complete but one metric denominator is zero
- **WHEN** all slots are valid but a particular metric scope has zero eligible observations
- **THEN** that metric has a null rate and insufficient-data reason while coverage remains independently reported

### Requirement: Historical windows remain unknown without frozen plans
Historical records without a recorded immutable sampling plan, window, slot identity, and required version/configuration evidence SHALL remain unknown or not comparable. The system MUST NOT reconstruct historical expected positions from the current question list, current platform/channel settings, request parameters, active aliases, or an observation count. Existing observations, job attempts, batches, and legacy dashboard semantics SHALL be preserved. Any persistence upgrade MUST be nullable and non-destructive; rollback MUST retain original records and extension metadata.

#### Scenario: Legacy batch has only a planned job count
- **WHEN** an old batch contains `planned` and successful observations but no frozen expected-slot set
- **THEN** the system does not treat the batch count as a complete queue plan and returns unknown/not-comparable coverage

#### Scenario: Historical alias or configuration is absent
- **WHEN** a historical observation lacks a provable alias version or effective configuration fingerprint
- **THEN** its metadata remains unknown and the observation is not assigned the current version

#### Scenario: Upgrade is rolled back
- **WHEN** the new feature is disabled or reverted
- **THEN** existing rows, raw answer bodies, attempts, batches, and previously stored extension data remain readable and unchanged

### Requirement: Action-before-and-after comparisons require complete matching windows
The system SHALL calculate a queue-level comparison only for two windows that are both `closed`, coverage-complete, and share exact cohort identity: the same brand, fixed `geo-core` release and member-set digest, question IDs and versions, question types, selected platform set, each member/platform's effective channel assignment, alias version, sampling-plan/inclusion-rule version, and sample ordinal policy. Effective-configuration fingerprints SHALL be matched for corresponding positions/platforms across the before and after windows; fingerprints MAY differ between platforms and MUST NOT be required to match across distinct platforms. A version or scope mismatch SHALL produce `not_comparable` or separately stratified cohorts; the system MUST NOT merge incompatible cohorts. The comparison MUST NOT use single opportunity retests or unrelated task observations as a substitute for complete windows.

#### Scenario: Two windows share complete cohort identity
- **WHEN** both windows are complete and every required cohort dimension matches exactly
- **THEN** the system may calculate descriptive before and after metrics and their difference

#### Scenario: One window is incomplete
- **WHEN** either window has an unscheduled, failed, missing, duplicate, unknown, or conflicting slot
- **THEN** the queue-level comparison is `insufficient_data`, with coverage reasons and no complete-cohort rate difference

#### Scenario: Platform-specific configurations differ across platforms
- **WHEN** the before and after windows have matching per-position fingerprints within each platform, while different platforms use different fingerprints
- **THEN** same-platform cohorts may be compared and any explicit cross-platform summary retains platform-specific breakdowns

#### Scenario: A required cohort dimension changes
- **WHEN** release membership, question version/type, platform, channel, configuration, alias, or sampling policy differs
- **THEN** the results are marked not comparable or retained as separate strata; no merged difference is produced

#### Scenario: Only an opportunity retest exists
- **WHEN** the system has one or more single-observation opportunity retests but no complete before and after windows
- **THEN** no queue-level rate or cohort difference is produced from those retests

### Requirement: Queue comparisons preserve metric denominators and descriptive meaning
For each eligible window the system SHALL reuse the existing formulas for comprehensive fixed-baseline mention rate `(M_u + M_b) / (N_u + N_b)`, unprompted natural discovery rate `M_u / N_u`, and branded-baseline rate `M_b / N_b`. It SHALL return each numerator, denominator, rate, and exclusion reasons independently for both windows. A difference SHALL be computed only when both corresponding rates are defined and the exact cohort matches; a zero denominator SHALL yield null rate and null difference, never zero. The response SHALL separately include expected-slot coverage, successful/missing/failed/duplicate/unknown slot counts, member list/digest, UTC window bounds, release and configuration versions, and per-question/platform/question-type breakdowns. Metric exclusions, window-coverage failures, adapter diagnostics, and identity conflicts MUST remain distinct. Any displayed change MUST be described as a descriptive before/after difference and MUST NOT claim causal attribution.

#### Scenario: Three metrics have independent denominators
- **WHEN** complete matching windows include multiple fixed question types
- **THEN** each rate returns its own numerator and denominator, and question/type/platform breakdowns reconcile with its total

#### Scenario: One rate has a zero denominator
- **WHEN** the cohort is comparable but either window has zero eligible denominator for one rate
- **THEN** that rate and its difference are null with an explicit insufficient-data reason; other defined rates remain independently available

#### Scenario: Multiple platforms are explicitly selected
- **WHEN** the user requests an explicit multi-platform summary
- **THEN** the aggregate is returned only with each platform's own numerator, denominator, rate, and coverage diagnostics

#### Scenario: Platform cohorts differ
- **WHEN** the before and after platform sets are not identical
- **THEN** the result is not comparable or is separately stratified; no combined rate difference is implied

#### Scenario: User views a descriptive difference
- **WHEN** the interface displays a valid before/after difference
- **THEN** it identifies both time windows and denominators and states that the observed difference does not establish that an action caused a change

### Requirement: Fixed and exploration domains remain separate
The system SHALL keep exploration queues outside the fixed `geo-core` cohort and its three rates. Exploration comparisons SHALL require their own immutable queue membership, version, expected slots, and complete matching windows. Explicit cross-platform aggregation MUST preserve platform-level breakdowns. Existing control-pair validation MUST remain one-to-one within the same brand and fixed release; invalid pairing may exclude pair analysis but MUST NOT silently alter other eligible metric denominators.

#### Scenario: Exploration membership changes
- **WHEN** exploration questions are added, removed, or revised
- **THEN** the fixed `geo-core` membership, coverage denominator, and rates remain unchanged

#### Scenario: Exploration window is incomplete
- **WHEN** an exploration queue window lacks a valid expected-slot success for every member position
- **THEN** it is reported independently as incomplete and does not affect fixed queue metrics

#### Scenario: Invalid control pair is present
- **WHEN** a control member lacks a unique same-release pair
- **THEN** pair-specific reporting is excluded with a reason while otherwise eligible fixed metric observations retain their defined independent treatment

### Requirement: Closed sampling windows are discoverable for comparison
The system SHALL expose a read-only, brand-scoped list of closed discovery windows for the currently selected demo or production environment. Each item SHALL include its stable window ID, batch identity, UTC boundaries, lifecycle and plan status, fixed-set and alias release identity, sampling-rule version, and aggregate coverage counts. The list SHALL include incomplete and non-comparable closed windows for diagnosis, SHALL be newest-first, and SHALL be bounded to at most 50 items per request. It MUST NOT return answer text, full plan snapshots, observation records, or per-attempt details, and MUST NOT modify SQLite or start monitoring. The Overview SHALL let the user select two distinct windows for the same brand, show their time bounds and coverage state, and submit their actual window IDs to the existing comparison endpoint. On a brand change, selections and prior results SHALL be cleared. The comparison endpoint remains authoritative for comparability and SHALL explain incomplete or incompatible selections.

#### Scenario: User discovers closed windows for one brand
- **WHEN** the Overview requests windows for a valid brand
- **THEN** the API returns only that brand's closed windows in the current demo/production environment, newest first, with aggregate coverage and release metadata

#### Scenario: Brand has no closed windows
- **WHEN** no closed discovery windows exist for the requested brand and environment
- **THEN** the API returns an empty list and the Overview explains that a completed sampling window is required

#### Scenario: Closed window has incomplete coverage
- **WHEN** a closed window has missing, failed, unknown, duplicate, or unscheduled positions
- **THEN** the list includes the window and shows its incomplete coverage so the user can inspect it; comparison remains subject to server validation

#### Scenario: User selects windows for comparison
- **WHEN** the user selects two different listed windows and requests comparison
- **THEN** the Overview sends their stable window IDs to the existing read-only comparison endpoint and displays the descriptive result or server-provided reason

#### Scenario: User changes the selected brand
- **WHEN** the Overview brand changes while a list or comparison request is pending or displayed
- **THEN** the old selection and result are cleared, stale responses are ignored, and only windows for the new brand are shown

#### Scenario: Window list is requested with invalid scope or excessive limit
- **WHEN** the brand ID is invalid or the requested limit exceeds the endpoint bound
- **THEN** the API rejects the request without querying or modifying business records
