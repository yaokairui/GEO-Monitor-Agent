-- 0008_stage_d_optimization_units.sql
-- 设计依据：Stage D 设计 V9（ITERATION 8，基线对象 V8 SHA-256 149471c2...df5f3b）。
-- 纯 DDL，无数据回填。D-01 未决：本文件为方案 A 基线，不含 acceptance_deviation。
-- 关键约定：
--   * 所有 *_json 列以 COALESCE(表达式, 0) 包裹 JSON 判定，避免 NULL 让 CHECK 静默通过；
--   * is_mock 无 DEFAULT，写入必须显式（P2-2 保留）；
--   * 冻结字段的不可变性由触发器 + CHECK 双重表达（V9 §6.1）。

CREATE TABLE optimization_units (
  id TEXT PRIMARY KEY,
  brand_id TEXT NOT NULL REFERENCES brands(id) ON DELETE RESTRICT,
  code TEXT NOT NULL CHECK (length(trim(code)) BETWEEN 1 AND 100),
  name TEXT NOT NULL CHECK (length(trim(name)) > 0),              -- API 字段 title
  objective TEXT NOT NULL CHECK (length(trim(objective)) > 0),
  business_context TEXT NOT NULL DEFAULT '',
  scope_json TEXT CHECK (
    scope_json IS NULL
    OR (json_valid(scope_json)
        AND COALESCE(json_type(scope_json, '$') = 'object', 0)
        AND COALESCE(json_type(scope_json, '$.platforms') = 'array', 0)
        AND COALESCE(json_array_length(scope_json, '$.platforms') >= 1, 0)
        AND COALESCE(json_type(scope_json, '$.coverage') = 'array', 0)
        AND COALESCE(json_array_length(scope_json, '$.coverage') >= 1, 0)
        AND COALESCE(json_type(scope_json, '$.sample_types') = 'array', 0)
        AND COALESCE(json_array_length(scope_json, '$.sample_types') >= 1, 0)
        AND COALESCE(json_type(scope_json, '$.window_days') = 'integer', 0)
        AND COALESCE(json_extract(scope_json, '$.window_days') BETWEEN 1 AND 365, 0))
  ),
  success_criteria_json TEXT NOT NULL CHECK (
    json_valid(success_criteria_json)
    AND COALESCE(json_type(success_criteria_json, '$') = 'array', 0)
    AND COALESCE(json_array_length(success_criteria_json) >= 1, 0)
  ),
  metric_targets_json TEXT CHECK (
    metric_targets_json IS NULL
    OR (json_valid(metric_targets_json)
        AND COALESCE(json_type(metric_targets_json, '$') = 'array', 0)
        AND COALESCE(json_array_length(metric_targets_json) >= 1, 0))
  ),
  acceptance_policy_json TEXT NOT NULL CHECK (
    json_valid(acceptance_policy_json)
    AND COALESCE(json_type(acceptance_policy_json, '$') = 'object', 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.required_retests') = 'integer', 0)
    AND COALESCE(json_extract(acceptance_policy_json, '$.required_retests') >= 1, 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.max_waivers') = 'integer', 0)
    AND COALESCE(json_extract(acceptance_policy_json, '$.max_waivers') >= 0, 0)
    AND COALESCE(json_extract(acceptance_policy_json, '$.max_waivers')
                 <= json_extract(acceptance_policy_json, '$.required_retests'), 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.baseline_window_days') = 'integer', 0)
    AND COALESCE(json_extract(acceptance_policy_json, '$.baseline_window_days') BETWEEN 1 AND 365, 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.manual_review_required') = 'true'
              OR json_type(acceptance_policy_json, '$.manual_review_required') = 'false', 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.require_quality_statement') = 'true'
              OR json_type(acceptance_policy_json, '$.require_quality_statement') = 'false', 0)
    AND COALESCE(json_type(acceptance_policy_json, '$.allowed_alternatives') = 'array', 0)
  ),
  priority INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','active','paused','completed','archived')),
  cycle_no INTEGER NOT NULL DEFAULT 1 CHECK (cycle_no >= 1),
  cycle_started_at TEXT,
  owner_label TEXT,
  baseline_snapshot_json TEXT CHECK (
    baseline_snapshot_json IS NULL
    OR (json_valid(baseline_snapshot_json)
        AND COALESCE(json_type(baseline_snapshot_json, '$') = 'object', 0))
  ),
  last_reviewed_at TEXT,
  is_mock INTEGER NOT NULL CHECK (is_mock IN (0,1)),              -- P2-2：无 DEFAULT
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  archived_at TEXT,
  row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
  -- V8 P1-1：状态↔事件数据库级配对。每次状态转换必须携带一个「新鲜」事件 id，
  -- 并在提交前（同事务）插入对应生命周期事件；延迟外键保证事件行真实存在。
  last_transition_event_id TEXT NOT NULL,
  last_transition_from_status TEXT
    CHECK (last_transition_from_status IS NULL
           OR last_transition_from_status IN ('draft','active','paused','completed','archived')),
  UNIQUE (brand_id, id),
  UNIQUE (brand_id, code),
  FOREIGN KEY (last_transition_event_id, id)
    REFERENCES optimization_unit_events(id, optimization_unit_id)
    DEFERRABLE INITIALLY DEFERRED,  -- V8 P1-1：事件 id 与 Unit 归属同时配对
  CHECK ((status = 'archived') = (archived_at IS NOT NULL)),
  CHECK (status IN ('draft','archived')
         OR (cycle_started_at IS NOT NULL AND baseline_snapshot_json IS NOT NULL
             AND scope_json IS NOT NULL AND metric_targets_json IS NOT NULL))
);

CREATE TABLE optimization_unit_intents (
  brand_id TEXT NOT NULL,
  optimization_unit_id TEXT NOT NULL,
  intent_id TEXT NOT NULL,
  relation_type TEXT NOT NULL DEFAULT 'primary'
    CHECK (relation_type IN ('primary','supporting')),
  created_at TEXT NOT NULL,
  PRIMARY KEY (optimization_unit_id, intent_id),
  FOREIGN KEY (brand_id, optimization_unit_id)
    REFERENCES optimization_units(brand_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (brand_id, intent_id)
    REFERENCES user_intents(brand_id, id) ON DELETE RESTRICT        -- 0007:66-67 UNIQUE(brand_id,id)
);

CREATE TABLE optimization_unit_questions (
  brand_id TEXT NOT NULL,
  optimization_unit_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  question_version INTEGER NOT NULL CHECK (question_version >= 1),
  scope_role TEXT NOT NULL
    CHECK (scope_role IN ('baseline','monitoring','exploratory','acceptance')),
  is_required INTEGER NOT NULL DEFAULT 1 CHECK (is_required IN (0,1)),
  mapping_status TEXT NOT NULL DEFAULT 'active'
    CHECK (mapping_status IN ('active','needs_review')),
  review_required_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (optimization_unit_id, question_id, scope_role),
  FOREIGN KEY (brand_id, optimization_unit_id)
    REFERENCES optimization_units(brand_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (question_id, question_version)
    REFERENCES question_versions(question_id, version) ON DELETE RESTRICT,  -- 0002:24-26
  CHECK (mapping_status = 'needs_review' OR review_required_at IS NULL)
);

CREATE TABLE task_optimization_unit_links (
  brand_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  optimization_unit_id TEXT NOT NULL,
  relation_type TEXT NOT NULL DEFAULT 'primary'
    CHECK (relation_type IN ('primary','supporting')),
  created_at TEXT NOT NULL,
  PRIMARY KEY (task_id, optimization_unit_id),
  FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE RESTRICT,   -- 0002:62 tasks.id 是主键
  FOREIGN KEY (brand_id, optimization_unit_id)
    REFERENCES optimization_units(brand_id, id) ON DELETE RESTRICT
);

CREATE TABLE optimization_unit_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,          -- 权威排序；SQLite 写锁下单调
  id TEXT NOT NULL UNIQUE,                        -- 幂等键
  -- V8 P1-1：复合唯一键供 Unit 的延迟复合外键使用，杜绝跨 Unit 事件替代。
  brand_id TEXT NOT NULL,
  optimization_unit_id TEXT NOT NULL,
  cycle_no INTEGER NOT NULL CHECK (cycle_no >= 1),
  event_type TEXT NOT NULL CHECK (event_type IN (
    'created','activated','paused','resumed','cycle_started','completed','archived',
    'goal_updated','attributes_updated','intents_changed','questions_changed',
    'tasks_linked','tasks_unlinked','question_scope_stale')),
  from_status TEXT CHECK (from_status IS NULL
    OR from_status IN ('draft','active','paused','completed','archived')),
  to_status TEXT NOT NULL CHECK (to_status IN
    ('draft','active','paused','completed','archived')),
  actor_label TEXT NOT NULL CHECK (length(trim(actor_label)) > 0),
  reason TEXT,
  before_snapshot_json TEXT NOT NULL CHECK (
    json_valid(before_snapshot_json)
    AND COALESCE(json_type(before_snapshot_json, '$') = 'object', 0)),
  after_snapshot_json TEXT NOT NULL CHECK (
    json_valid(after_snapshot_json)
    AND COALESCE(json_type(after_snapshot_json, '$') = 'object', 0)),
  -- V8 P1-2：冻结型事件携带的完整快照（历史快照唯一权威存储）。
  -- activated / cycle_started 必填；resumed 仅重冻结时填；其余事件必须为 NULL。
  baseline_snapshot_json TEXT CHECK (
    baseline_snapshot_json IS NULL
    OR (json_valid(baseline_snapshot_json)
        AND COALESCE(json_type(baseline_snapshot_json, '$') = 'object', 0))),
  created_at TEXT NOT NULL,
  FOREIGN KEY (brand_id, optimization_unit_id)
    REFERENCES optimization_units(brand_id, id) ON DELETE RESTRICT,
  UNIQUE (id, optimization_unit_id),
  CHECK ((from_status IS NULL) = (event_type = 'created'))
);

-- ============================================================
-- 索引（V9 §5）：6 条非唯一 + 6 条唯一 = 12 条索引语句
-- ============================================================

-- 主表
CREATE INDEX stage_d_units_brand_status ON optimization_units(brand_id, status, priority);
CREATE INDEX stage_d_units_brand_updated ON optimization_units(brand_id, updated_at);

-- 关联表反向查询
CREATE INDEX stage_d_oui_brand_intent ON optimization_unit_intents(brand_id, intent_id);
CREATE INDEX stage_d_ouq_brand_question ON optimization_unit_questions(brand_id, question_id);
CREATE INDEX stage_d_toul_brand_unit ON task_optimization_unit_links(brand_id, optimization_unit_id);

-- 事件：按单元 + 周期 + 类型过滤（T-E1 配平计数与 Timeline 过滤共用）
CREATE INDEX stage_d_events_unit_type
  ON optimization_unit_events(optimization_unit_id, cycle_no, event_type, seq);

-- 事件槽位唯一性
CREATE UNIQUE INDEX stage_d_event_once_created
  ON optimization_unit_events(optimization_unit_id) WHERE event_type = 'created';
CREATE UNIQUE INDEX stage_d_event_once_activated
  ON optimization_unit_events(optimization_unit_id) WHERE event_type = 'activated';
CREATE UNIQUE INDEX stage_d_event_once_completed
  ON optimization_unit_events(optimization_unit_id, cycle_no) WHERE event_type = 'completed';
CREATE UNIQUE INDEX stage_d_event_once_archived
  ON optimization_unit_events(optimization_unit_id) WHERE event_type = 'archived';
CREATE UNIQUE INDEX stage_d_event_once_cycle_started
  ON optimization_unit_events(optimization_unit_id, cycle_no) WHERE event_type = 'cycle_started';
CREATE UNIQUE INDEX stage_d_events_unit_seq
  ON optimization_unit_events(optimization_unit_id, seq);

-- ============================================================
-- 触发器（V9 §6）：27 个
-- ============================================================

-- T-U1 身份字段 write-once（P1-3：父/自身身份不可变）
-- 采用「值变化」条件而非纯列名条件：幂等写入（SET brand_id = brand_id）不误伤。
CREATE TRIGGER stage_d_units_identity_immutable
BEFORE UPDATE OF brand_id, code, is_mock ON optimization_units
WHEN NEW.brand_id IS NOT OLD.brand_id
  OR NEW.code IS NOT OLD.code
  OR NEW.is_mock IS NOT OLD.is_mock
BEGIN
  SELECT RAISE(ABORT, 'stage d: unit identity fields (brand_id, code, is_mock) are write-once');
END;

-- T-U2 周期单调 + 重启强制换证据与周期起点 + 归档终态（V9 双向闭环）
-- Completed→Active 不仅“若改 cycle_no 则只能 +1”，而是必须同时满足：
-- cycle_no 恰好 +1、完整快照及 digest 均更新、cycle_started_at 更新且非空。
CREATE TRIGGER stage_d_units_cycle_monotonic
BEFORE UPDATE OF cycle_no, status ON optimization_units
WHEN (NEW.cycle_no != OLD.cycle_no
      AND NOT (OLD.status = 'completed' AND NEW.status = 'active'
               AND NEW.cycle_no = OLD.cycle_no + 1))
  OR (OLD.status = 'completed' AND NEW.status = 'active'
      AND (NEW.cycle_no != OLD.cycle_no + 1
           OR NEW.baseline_snapshot_json IS NULL
           OR NEW.baseline_snapshot_json IS OLD.baseline_snapshot_json
           OR COALESCE(json_extract(NEW.baseline_snapshot_json, '$.snapshot_digest'), '') = ''
           OR json_extract(NEW.baseline_snapshot_json, '$.snapshot_digest') IS
              json_extract(OLD.baseline_snapshot_json, '$.snapshot_digest')
           OR NEW.cycle_started_at IS NULL
           OR NEW.cycle_started_at IS OLD.cycle_started_at))
  OR (OLD.status = 'archived' AND NEW.status != 'archived')
  OR NEW.cycle_no < 1
BEGIN
  SELECT RAISE(ABORT,
    'stage d: completed->active requires cycle+1, a new snapshot digest and a new cycle start; archived units are terminal');
END;

-- T-U3 状态转换合法性（P1-5 状态机侧防线：禁止跳过中间状态，例如 draft 直达 completed）
CREATE TRIGGER stage_d_units_status_transition_guard
BEFORE UPDATE OF status ON optimization_units
WHEN NEW.status != OLD.status
  AND NOT (
       (OLD.status = 'draft'     AND NEW.status IN ('active','archived'))
    OR (OLD.status = 'active'    AND NEW.status IN ('paused','completed','archived'))
    OR (OLD.status = 'paused'    AND NEW.status IN ('active','archived'))
    OR (OLD.status = 'completed' AND NEW.status IN ('active','archived'))
  )
BEGIN
  SELECT RAISE(ABORT, 'stage d: illegal optimization unit status transition');
END;

-- T-U4 冻结字段守卫
-- 两条显式例外，语义严格分离：
--   E1 新周期：completed -> active，cycle_no+1，提供新快照与新 cycle_started_at → 目标字段可改；
--   E2 重冻结：paused -> active，仅换快照 → 目标字段一律交由 T-U5 拒绝。
-- 首次写入快照（OLD 为 NULL）不进入本触发器范围，由 T-U9 绑定到 draft->active 转换（V8）。
CREATE TRIGGER stage_d_units_frozen_guard
BEFORE UPDATE ON optimization_units
WHEN OLD.baseline_snapshot_json IS NOT NULL
  AND NOT (
       (OLD.status = 'completed' AND NEW.status = 'active'
        AND NEW.cycle_no = OLD.cycle_no + 1
        AND NEW.baseline_snapshot_json IS NOT NULL
        AND NEW.baseline_snapshot_json IS NOT OLD.baseline_snapshot_json
        AND NEW.cycle_started_at IS NOT NULL
        AND NEW.cycle_started_at IS NOT OLD.cycle_started_at)
    OR (OLD.status = 'paused' AND NEW.status = 'active'
        AND NEW.baseline_snapshot_json IS NOT NULL
        AND NEW.baseline_snapshot_json IS NOT OLD.baseline_snapshot_json)
  )
  AND (
       NEW.name IS NOT OLD.name
    OR NEW.objective IS NOT OLD.objective
    OR NEW.business_context IS NOT OLD.business_context
    OR NEW.scope_json IS NOT OLD.scope_json
    OR NEW.success_criteria_json IS NOT OLD.success_criteria_json
    OR NEW.metric_targets_json IS NOT OLD.metric_targets_json
    OR NEW.acceptance_policy_json IS NOT OLD.acceptance_policy_json
    OR NEW.baseline_snapshot_json IS NOT OLD.baseline_snapshot_json
    OR NEW.cycle_started_at IS NOT OLD.cycle_started_at
  )
BEGIN
  SELECT RAISE(ABORT,
    'stage d: frozen goal/baseline fields are immutable outside an explicit re-freeze transition');
END;

-- T-U5 重冻结范围守卫（P1-4 核心修复；V8 追加 priority / owner_label / last_reviewed_at）
-- paused -> active 且换了快照时，只允许快照列与系统维护列（row_version/updated_at）变化；
-- 目标/范围/验收/周期起点/运营字段一律拒绝。
CREATE TRIGGER stage_d_units_refreeze_scope_guard
BEFORE UPDATE ON optimization_units
WHEN OLD.status = 'paused' AND NEW.status = 'active'
  AND NEW.baseline_snapshot_json IS NOT NULL
  AND NEW.baseline_snapshot_json IS NOT OLD.baseline_snapshot_json
  AND (
       NEW.name IS NOT OLD.name
    OR NEW.objective IS NOT OLD.objective
    OR NEW.business_context IS NOT OLD.business_context
    OR NEW.scope_json IS NOT OLD.scope_json
    OR NEW.success_criteria_json IS NOT OLD.success_criteria_json
    OR NEW.metric_targets_json IS NOT OLD.metric_targets_json
    OR NEW.acceptance_policy_json IS NOT OLD.acceptance_policy_json
    OR NEW.cycle_started_at IS NOT OLD.cycle_started_at
    OR NEW.priority IS NOT OLD.priority
    OR NEW.owner_label IS NOT OLD.owner_label
    OR NEW.last_reviewed_at IS NOT OLD.last_reviewed_at
  )
BEGIN
  SELECT RAISE(ABORT,
    'stage d: a paused->active re-freeze may only replace the baseline snapshot');
END;

-- T-U6 禁止 DELETE（领域数据永不删除）
CREATE TRIGGER stage_d_units_no_delete
BEFORE DELETE ON optimization_units
BEGIN
  SELECT RAISE(ABORT, 'stage d: optimization_units rows are never deleted');
END;

-- T-U7 创建形态守卫（V8 P1-1/P1-4：Unit 只能以 Draft 出生，配对槽位必须指向新鲜事件 id）
-- 延迟外键在提交时保证 last_transition_event_id 指向的 created 事件真实存在；
-- 不写 created 事件的创建事务必然提交失败（N42）。
CREATE TRIGGER stage_d_units_insert_guard
BEFORE INSERT ON optimization_units
WHEN NEW.status != 'draft'
  OR NEW.cycle_no != 1
  OR NEW.baseline_snapshot_json IS NOT NULL
  OR NEW.cycle_started_at IS NOT NULL
  OR NEW.archived_at IS NOT NULL
  OR NEW.last_transition_from_status IS NOT NULL
  OR NEW.last_transition_event_id IS NULL
  OR EXISTS (SELECT 1 FROM optimization_unit_events e
             WHERE e.id = NEW.last_transition_event_id)
BEGIN
  SELECT RAISE(ABORT,
    'stage d: units must be created as draft with a fresh created-event id and no baseline state');
END;

-- T-U8 转换配对守卫（V8 P1-1 核心：状态变化必须换新鲜事件 id 并记录真实旧状态）
-- 联合生效的三条不变式：
--   (1) status 变化 ⟺ last_transition_event_id 换新 ⟺ last_transition_from_status = OLD.status；
--   (2) status 不变时配对列不得变化（防「不转换却伪造生命周期事件」）；
--   (3) 新事件 id 不得已存在于事件表（防重用历史事件 id，N43）。
-- 延迟外键（V9 §4）在提交时保证配对 id 指向的事件真实存在（N34/N41）。
CREATE TRIGGER stage_d_units_transition_pair_guard
BEFORE UPDATE OF status, last_transition_event_id, last_transition_from_status
ON optimization_units
WHEN (NEW.status != OLD.status
      AND (NEW.last_transition_event_id = OLD.last_transition_event_id
           OR NEW.last_transition_from_status IS NOT OLD.status))
  OR (NEW.status = OLD.status
      AND (NEW.last_transition_event_id IS NOT OLD.last_transition_event_id
           OR NEW.last_transition_from_status IS NOT OLD.last_transition_from_status))
  OR EXISTS (SELECT 1 FROM optimization_unit_events e
             WHERE e.id = NEW.last_transition_event_id)
BEGIN
  SELECT RAISE(ABORT,
    'stage d: a status change must carry a fresh, unused transition event id and record the previous status');
END;

-- T-U9 首次冻结绑定守卫（V8 P1-4：首次快照只能与 draft->active 同一 UPDATE 写入）
-- 补齐 T-U4 的盲区（OLD 快照为 NULL 时 T-U4 不触发）：Draft 直接写快照、
-- Draft→Draft 写快照、先写快照再补激活事件，全部 ABORT（N44）。
CREATE TRIGGER stage_d_units_first_freeze_guard
BEFORE UPDATE OF baseline_snapshot_json, status ON optimization_units
WHEN OLD.baseline_snapshot_json IS NULL
  AND NEW.baseline_snapshot_json IS NOT NULL
  AND NOT (OLD.status = 'draft' AND NEW.status = 'active'
           AND NEW.cycle_started_at IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT,
    'stage d: the first baseline snapshot may only be written together with the draft->active transition');
END;

-- T-U10 Archived 数据库级只读（V8 P2-4）
-- 归档转换本身（OLD.status != 'archived'）不受影响；归档后任何 UPDATE（含
-- priority / owner_label / last_reviewed_at / updated_at）全部 ABORT（N71）。
-- 归档时间由 CHECK ((status='archived') = (archived_at IS NOT NULL)) 强制与归档转换同语句写入。
CREATE TRIGGER stage_d_units_archived_immutable
BEFORE UPDATE ON optimization_units
WHEN OLD.status = 'archived'
BEGIN
  SELECT RAISE(ABORT, 'stage d: archived units are read-only');
END;

-- T-I1 终态禁止新增关联
CREATE TRIGGER stage_d_oui_insert_guard
BEFORE INSERT ON optimization_unit_intents
WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id)
       IN ('completed','archived')
BEGIN
  SELECT RAISE(ABORT, 'stage d: cannot link intents to a completed or archived unit');
END;

-- T-I2 关联身份不可变（改 = 先解除再建立）
CREATE TRIGGER stage_d_oui_update_guard
BEFORE UPDATE OF brand_id, optimization_unit_id, intent_id ON optimization_unit_intents
BEGIN
  SELECT RAISE(ABORT, 'stage d: intent link identity is immutable; unlink and relink instead');
END;

-- T-I3 终态禁止解除关联
CREATE TRIGGER stage_d_oui_delete_guard
BEFORE DELETE ON optimization_unit_intents
WHEN (SELECT status FROM optimization_units WHERE id = OLD.optimization_unit_id)
       IN ('completed','archived')
BEGIN
  SELECT RAISE(ABORT, 'stage d: intent links of a completed or archived unit are immutable');
END;

-- T-Q1 插入守卫（P1-2 第一层：创建即必须绑定当前最新版本）
CREATE TRIGGER stage_d_ouq_insert_guard
BEFORE INSERT ON optimization_unit_questions
BEGIN
  SELECT RAISE(ABORT, 'stage d: question brand mismatch or question missing')
  WHERE NOT EXISTS (
    SELECT 1 FROM questions q
    WHERE q.id = NEW.question_id AND q.brand_id = NEW.brand_id);
  SELECT RAISE(ABORT, 'stage d: question version does not exist')
  WHERE NOT EXISTS (
    SELECT 1 FROM question_versions v
    WHERE v.question_id = NEW.question_id AND v.version = NEW.question_version);
  SELECT RAISE(ABORT, 'stage d: inserted question version is not the current question version')
  WHERE (SELECT version FROM questions WHERE id = NEW.question_id) != NEW.question_version;
  SELECT RAISE(ABORT, 'stage d: unit/question environment identity mismatch')
  WHERE (SELECT q.is_mock FROM questions q WHERE q.id = NEW.question_id)
        != (SELECT u.is_mock FROM optimization_units u WHERE u.id = NEW.optimization_unit_id);
  SELECT RAISE(ABORT, 'stage d: cannot link questions to a completed or archived unit')
  WHERE (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id)
        IN ('completed','archived');
  SELECT RAISE(ABORT, 'stage d: new question scope rows must be active at the current version')
  WHERE NEW.mapping_status != 'active' OR NEW.review_required_at IS NOT NULL;
END;

-- T-Q2 行身份不可变（scope_role 是主键成分）
CREATE TRIGGER stage_d_ouq_row_identity_guard
BEFORE UPDATE OF brand_id, optimization_unit_id, question_id, scope_role
ON optimization_unit_questions
BEGIN
  SELECT RAISE(ABORT, 'stage d: question scope row identity is immutable');
END;

-- T-Q3 复核版本守卫（P1-2 第二层：两条触发条件，堵住 needs_review -> active 绕过）
-- 触发条件必须同时覆盖：
--   (a) question_version 发生变化；
--   (b) mapping_status 从 needs_review 恢复为 active（版本未变也必须校验最新性）。
CREATE TRIGGER stage_d_ouq_review_version_guard
BEFORE UPDATE OF question_version, mapping_status ON optimization_unit_questions
WHEN NEW.question_version != OLD.question_version
  OR (OLD.mapping_status = 'needs_review' AND NEW.mapping_status = 'active')
BEGIN
  SELECT RAISE(ABORT, 'stage d: reviewed question version does not exist')
  WHERE NOT EXISTS (
    SELECT 1 FROM question_versions v
    WHERE v.question_id = NEW.question_id AND v.version = NEW.question_version);
  SELECT RAISE(ABORT, 'stage d: reviewed version is not the current question version')
  WHERE (SELECT version FROM questions WHERE id = NEW.question_id) != NEW.question_version;
  SELECT RAISE(ABORT, 'stage d: reviewed version may not regress')
  WHERE NEW.question_version < OLD.question_version;
  SELECT RAISE(ABORT, 'stage d: reviewed mapping must become active')
  WHERE NEW.mapping_status != 'active';
END;

-- T-Q4 终态 Unit 的映射行只读
CREATE TRIGGER stage_d_ouq_closed_update_guard
BEFORE UPDATE ON optimization_unit_questions
WHEN (SELECT status FROM optimization_units WHERE id = OLD.optimization_unit_id)
       IN ('completed','archived')
BEGIN
  SELECT RAISE(ABORT, 'stage d: question scope of a completed or archived unit is immutable');
END;

-- T-Q5 终态 Unit 的映射行禁删
CREATE TRIGGER stage_d_ouq_closed_delete_guard
BEFORE DELETE ON optimization_unit_questions
WHEN (SELECT status FROM optimization_units WHERE id = OLD.optimization_unit_id)
       IN ('completed','archived')
BEGIN
  SELECT RAISE(ABORT, 'stage d: question scope of a completed or archived unit cannot be deleted');
END;

-- T-Q6 新版本发布 -> needs_review（系统事件；bump row_version 并写 stale 事件）
-- 说明：
--   1) 只作用于 draft/active/paused（completed/archived 不因版本发布失败）；
--   2) row_version/updated_at 由本触发器负责（此路径唯一递增方，V9 §6.6）；
--   3) 该 UPDATE 使 mapping_status 由 active 变为 needs_review，不满足 T-Q3 的触发条件，
--      因此不会被复核守卫反向阻断（下行变更不在守卫范围内）。
CREATE TRIGGER stage_d_ouq_needs_review_on_new_version
AFTER INSERT ON question_versions
BEGIN
  UPDATE optimization_unit_questions
     SET mapping_status = 'needs_review',
         review_required_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'),
         updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
   WHERE question_id = NEW.question_id
     AND question_version < NEW.version
     AND mapping_status = 'active'
     AND (SELECT status FROM optimization_units WHERE id = optimization_unit_id)
           IN ('draft','active','paused');

  UPDATE optimization_units
     SET row_version = row_version + 1,
         updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
   WHERE status IN ('draft','active','paused')
     AND EXISTS (
       SELECT 1 FROM optimization_unit_questions x
       WHERE x.optimization_unit_id = optimization_units.id
         AND x.question_id = NEW.question_id
         AND x.question_version < NEW.version);

  INSERT INTO optimization_unit_events
    (id, brand_id, optimization_unit_id, cycle_no, event_type,
     from_status, to_status, actor_label, reason,
     before_snapshot_json, after_snapshot_json, created_at)
  SELECT 'evt_stale_' || u.id || '_' || NEW.question_id || '_' || NEW.version,
         u.brand_id, u.id, u.cycle_no, 'question_scope_stale',
         u.status, u.status, 'system',
         'question version published: ' || NEW.question_id || ' v' || NEW.version,
         json_object('question_id', NEW.question_id,
                     'unit_status', u.status,
                     'prior_max_mapped_version',
                       (SELECT MAX(question_version) FROM optimization_unit_questions x
                        WHERE x.optimization_unit_id = u.id
                          AND x.question_id = NEW.question_id)),
         json_object('question_id', NEW.question_id,
                     'published_version', NEW.version,
                     'review_required', 1),
         strftime('%Y-%m-%dT%H:%M:%fZ','now')
    FROM optimization_units u
   WHERE u.status IN ('draft','active','paused')
     AND EXISTS (
       SELECT 1 FROM optimization_unit_questions x
       WHERE x.optimization_unit_id = u.id
         AND x.question_id = NEW.question_id
         AND x.question_version < NEW.version);
END;

-- T-Q7 questions 父记录身份 write-once（P1-3：父表身份不可变）
-- 必须使用「值变化」条件：store.py:196-198 的 upsert_question 会把所有列写进 SET 子句
-- （含 brand_id / is_mock，即使值未变），纯列名触发会误伤正常题目编辑。
CREATE TRIGGER stage_d_questions_identity_immutable
BEFORE UPDATE OF brand_id, is_mock ON questions
WHEN NEW.brand_id IS NOT OLD.brand_id OR NEW.is_mock IS NOT OLD.is_mock
BEGIN
  SELECT RAISE(ABORT, 'stage d: questions.brand_id and questions.is_mock are write-once');
END;

-- T-T1 插入守卫：品牌一致 + is_mock 一致 + Unit 非终态
CREATE TRIGGER stage_d_toul_insert_guard
BEFORE INSERT ON task_optimization_unit_links
BEGIN
  SELECT RAISE(ABORT, 'stage d: task brand mismatch or task missing')
  WHERE NOT EXISTS (
    SELECT 1 FROM tasks t WHERE t.id = NEW.task_id AND t.brand_id = NEW.brand_id);
  SELECT RAISE(ABORT, 'stage d: task/unit environment identity mismatch')
  WHERE (SELECT t.is_mock FROM tasks t WHERE t.id = NEW.task_id)
        != (SELECT u.is_mock FROM optimization_units u WHERE u.id = NEW.optimization_unit_id);
  SELECT RAISE(ABORT, 'stage d: cannot link tasks to a completed or archived unit')
  WHERE (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id)
        IN ('completed','archived');
END;

-- T-T2 关联身份不可变
CREATE TRIGGER stage_d_toul_update_guard
BEFORE UPDATE OF brand_id, task_id, optimization_unit_id ON task_optimization_unit_links
BEGIN
  SELECT RAISE(ABORT, 'stage d: task link identity is immutable; unlink and relink instead');
END;

-- T-T3 终态禁止解除关联（历史关系不可删）
CREATE TRIGGER stage_d_toul_delete_guard
BEFORE DELETE ON task_optimization_unit_links
WHEN (SELECT status FROM optimization_units WHERE id = OLD.optimization_unit_id)
       IN ('completed','archived')
BEGIN
  SELECT RAISE(ABORT, 'stage d: task links of a completed or archived unit are immutable');
END;

-- T-T4 tasks 父记录身份 write-once（P1-3）
-- 已核验：现有两条 UPDATE tasks 语句（store.py:329、api.py:2411）均不写 brand_id / is_mock。
CREATE TRIGGER stage_d_tasks_identity_immutable
BEFORE UPDATE OF brand_id, is_mock ON tasks
WHEN NEW.brand_id IS NOT OLD.brand_id OR NEW.is_mock IS NOT OLD.is_mock
BEGIN
  SELECT RAISE(ABORT, 'stage d: tasks.brand_id and tasks.is_mock are write-once');
END;

-- T-E1 事件守卫（P1-5：类型白名单 + 真实状态一致性 + 槽位配平）
CREATE TRIGGER stage_d_events_insert_guard
BEFORE INSERT ON optimization_unit_events
BEGIN
  -- 1) Unit 存在且同品牌
  SELECT RAISE(ABORT, 'stage d: event references a missing unit')
  WHERE NOT EXISTS (
    SELECT 1 FROM optimization_units u
    WHERE u.id = NEW.optimization_unit_id AND u.brand_id = NEW.brand_id);

  -- 2) cycle_no 必须等于 Unit 当前周期
  SELECT RAISE(ABORT, 'stage d: event cycle_no must equal the unit cycle_no')
  WHERE (SELECT cycle_no FROM optimization_units WHERE id = NEW.optimization_unit_id)
        != NEW.cycle_no;

  -- 2b) V8 P1-1：生命周期转换事件必须占用 Unit 当前配对槽位
  --     （状态 UPDATE 先行写入配对槽位，事件 INSERT 必须引用该 id；两者不同事务必然失败）
  SELECT RAISE(ABORT, 'stage d: transition event must occupy the unit pairing slot')
  WHERE NEW.event_type IN ('created','activated','paused','resumed','cycle_started','completed','archived')
    AND NEW.id != (SELECT last_transition_event_id
                   FROM optimization_units WHERE id = NEW.optimization_unit_id);

  -- 2c) V8 P1-1：from_status 必须等于配对槽位记录的真实旧状态
  --     （T-U8 强制 last_transition_from_status = 转换前状态，伪造 from_status 在此被拒）
  SELECT RAISE(ABORT, 'stage d: event from_status does not match the recorded previous status')
  WHERE NEW.event_type IN ('activated','paused','resumed','cycle_started','completed','archived')
    AND NEW.from_status IS NOT (SELECT last_transition_from_status
                                FROM optimization_units WHERE id = NEW.optimization_unit_id);

  -- 3) created 事件形态固定
  SELECT RAISE(ABORT, 'stage d: created event must be NULL -> draft')
  WHERE NEW.event_type = 'created'
    AND NOT (NEW.from_status IS NULL AND NEW.to_status = 'draft');

  -- 4) 生命周期转换事件的 to_status 必须等于已持久化的 Unit 状态
  --    （状态 UPDATE 与事件 INSERT 同事务且状态先行；伪造 to_status 必然与本行状态冲突）
  SELECT RAISE(ABORT, 'stage d: event to_status does not match the persisted unit status')
  WHERE NEW.event_type IN ('activated','paused','resumed','cycle_started','completed','archived')
    AND NEW.to_status != (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id);

  -- 5) 每种转换的 from_status 固定（activated / resumed 语义分离，消除 V6 冲突）
  SELECT RAISE(ABORT, 'stage d: activated is only draft -> active')
  WHERE NEW.event_type = 'activated'
    AND NOT (NEW.from_status = 'draft' AND NEW.to_status = 'active');
  SELECT RAISE(ABORT, 'stage d: resumed is only paused -> active')
  WHERE NEW.event_type = 'resumed'
    AND NOT (NEW.from_status = 'paused' AND NEW.to_status = 'active');
  SELECT RAISE(ABORT, 'stage d: cycle_started is only completed -> active')
  WHERE NEW.event_type = 'cycle_started'
    AND NOT (NEW.from_status = 'completed' AND NEW.to_status = 'active');
  SELECT RAISE(ABORT, 'stage d: paused is only active -> paused')
  WHERE NEW.event_type = 'paused'
    AND NOT (NEW.from_status = 'active' AND NEW.to_status = 'paused');
  SELECT RAISE(ABORT, 'stage d: completed is only active -> completed')
  WHERE NEW.event_type = 'completed'
    AND NOT (NEW.from_status = 'active' AND NEW.to_status = 'completed');
  SELECT RAISE(ABORT, 'stage d: archived requires a non-archived source status')
  WHERE NEW.event_type = 'archived'
    AND NOT (NEW.from_status IN ('draft','active','paused','completed')
             AND NEW.to_status = 'archived');

  -- 6) 非转换事件：from_status = to_status = 当前 Unit 状态；且不得占用配对槽位
  --    （配对槽位属于已提交的转换事件；B 类事件占用即撞 events.id UNIQUE，此处显式拒绝）
  SELECT RAISE(ABORT,
    'stage d: non-transition event must carry from_status = to_status = current unit status')
  WHERE NEW.event_type IN ('goal_updated','attributes_updated','intents_changed',
                           'questions_changed','tasks_linked','tasks_unlinked',
                           'question_scope_stale')
    AND NOT (NEW.from_status IS NOT NULL
             AND NEW.from_status = NEW.to_status
             AND NEW.to_status = (SELECT status FROM optimization_units
                                  WHERE id = NEW.optimization_unit_id));
  SELECT RAISE(ABORT,
    'stage d: non-transition event may not reference the transition pairing slot')
  WHERE NEW.event_type IN ('goal_updated','attributes_updated','intents_changed',
                           'questions_changed','tasks_linked','tasks_unlinked',
                           'question_scope_stale')
    AND NEW.id = (SELECT last_transition_event_id
                  FROM optimization_units WHERE id = NEW.optimization_unit_id);

  -- 7) 当前状态白名单（goal_updated 仅 draft；active/paused 的优先级与负责人修改走 attributes_updated）
  SELECT CASE
    WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id) = 'draft'
         AND NEW.event_type IN ('created','goal_updated','attributes_updated','intents_changed',
                                'questions_changed','tasks_linked','tasks_unlinked',
                                'question_scope_stale') THEN 1
    WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id) = 'active'
         AND NEW.event_type IN ('activated','resumed','cycle_started','attributes_updated',
                                'intents_changed','questions_changed','tasks_linked',
                                'tasks_unlinked','question_scope_stale') THEN 1
    WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id) = 'paused'
         AND NEW.event_type IN ('paused','attributes_updated','intents_changed',
                                'questions_changed','tasks_linked','tasks_unlinked',
                                'question_scope_stale') THEN 1
    WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id) = 'completed'
         AND NEW.event_type IN ('completed') THEN 1
    WHEN (SELECT status FROM optimization_units WHERE id = NEW.optimization_unit_id) = 'archived'
         AND NEW.event_type IN ('archived') THEN 1
    ELSE RAISE(ABORT, 'stage d: event type not allowed for the current unit status')
  END;

  -- 8) paused / resumed 同周期配平（保证交替顺序，无法凭空插入第二条暂停或恢复）
  SELECT RAISE(ABORT, 'stage d: paused requires an odd number of prior pause/resume pairs')
  WHERE NEW.event_type = 'paused'
    AND (SELECT COUNT(*) FROM optimization_unit_events e
         WHERE e.optimization_unit_id = NEW.optimization_unit_id
           AND e.cycle_no = NEW.cycle_no AND e.event_type = 'paused')
        != (SELECT COUNT(*) FROM optimization_unit_events e
            WHERE e.optimization_unit_id = NEW.optimization_unit_id
              AND e.cycle_no = NEW.cycle_no AND e.event_type = 'resumed');

  SELECT RAISE(ABORT, 'stage d: resumed requires a preceding pause in the same cycle')
  WHERE NEW.event_type = 'resumed'
    AND (SELECT COUNT(*) FROM optimization_unit_events e
         WHERE e.optimization_unit_id = NEW.optimization_unit_id
           AND e.cycle_no = NEW.cycle_no AND e.event_type = 'resumed')
        != (SELECT COUNT(*) FROM optimization_unit_events e
            WHERE e.optimization_unit_id = NEW.optimization_unit_id
              AND e.cycle_no = NEW.cycle_no AND e.event_type = 'paused') - 1;

  -- 9) V8 P1-2：快照承载规则（历史快照唯一权威存储 = 本事件行）
  --    9a) activated / cycle_started 必须携带完整快照，且与 Unit 当前（新）快照逐字节一致；
  --    9b) resumed 携带快照时必须与 Unit 当前快照一致（重冻结路径）；
  --        不携带（无漂移恢复）时不得伪造；
  --    9c) 其余事件必须为 NULL。
  SELECT RAISE(ABORT,
    'stage d: activated/cycle_started must carry the frozen snapshot identical to the unit snapshot')
  WHERE NEW.event_type IN ('activated','cycle_started')
    AND NOT (NEW.baseline_snapshot_json IS NOT NULL
             AND NEW.baseline_snapshot_json IS
                 (SELECT baseline_snapshot_json FROM optimization_units
                  WHERE id = NEW.optimization_unit_id));
  --    9b) resumed 必须与「当前快照相对本周期最近一次冻结快照是否变化」一致：
  --        有漂移 → 必须携带当前新快照；无漂移 → 必须为 NULL，禁止伪造/重复快照。
  SELECT RAISE(ABORT,
    'stage d: a refreezing resumed event must carry the new unit snapshot')
  WHERE NEW.event_type = 'resumed'
    AND (SELECT baseline_snapshot_json FROM optimization_units
         WHERE id = NEW.optimization_unit_id) IS NOT
        (SELECT e.baseline_snapshot_json FROM optimization_unit_events e
         WHERE e.optimization_unit_id = NEW.optimization_unit_id
           AND e.cycle_no = NEW.cycle_no
           AND e.event_type IN ('activated','cycle_started','resumed')
           AND e.baseline_snapshot_json IS NOT NULL
         ORDER BY e.seq DESC LIMIT 1)
    AND NEW.baseline_snapshot_json IS NOT
        (SELECT baseline_snapshot_json FROM optimization_units
         WHERE id = NEW.optimization_unit_id);
  SELECT RAISE(ABORT,
    'stage d: a non-refreezing resumed event may not duplicate the unchanged snapshot')
  WHERE NEW.event_type = 'resumed'
    AND (SELECT baseline_snapshot_json FROM optimization_units
         WHERE id = NEW.optimization_unit_id) IS
        (SELECT e.baseline_snapshot_json FROM optimization_unit_events e
         WHERE e.optimization_unit_id = NEW.optimization_unit_id
           AND e.cycle_no = NEW.cycle_no
           AND e.event_type IN ('activated','cycle_started','resumed')
           AND e.baseline_snapshot_json IS NOT NULL
         ORDER BY e.seq DESC LIMIT 1)
    AND NEW.baseline_snapshot_json IS NOT NULL;
  --    9d) 冻结事件的 after 结构化快照 digest 必须与完整快照内 digest 一致。
  SELECT RAISE(ABORT,
    'stage d: freeze event after_snapshot digest must match the embedded baseline snapshot digest')
  WHERE NEW.baseline_snapshot_json IS NOT NULL
    AND NOT (COALESCE(json_extract(NEW.baseline_snapshot_json, '$.snapshot_digest'), '') != ''
             AND json_extract(NEW.after_snapshot_json, '$.baseline_snapshot_digest') IS
                 json_extract(NEW.baseline_snapshot_json, '$.snapshot_digest'));
  SELECT RAISE(ABORT,
    'stage d: only freeze-bearing events (activated, cycle_started, refreezing resumed) may carry a baseline snapshot')
  WHERE NEW.baseline_snapshot_json IS NOT NULL
    AND NOT (NEW.event_type IN ('activated','cycle_started','resumed'));
END;

-- T-E2 事件不可覆盖（追加式审计）
CREATE TRIGGER stage_d_events_no_update
BEFORE UPDATE ON optimization_unit_events
BEGIN
  SELECT RAISE(ABORT, 'stage d: lifecycle events are append-only');
END;

-- T-E3 事件不可删除
CREATE TRIGGER stage_d_events_no_delete
BEFORE DELETE ON optimization_unit_events
BEGIN
  SELECT RAISE(ABORT, 'stage d: lifecycle events are never deleted');
END;
