"""Stage D OptimizationUnit service (V9 design, baseline plan A).

Transaction ownership sits here: every mutation runs inside one
``BEGIN IMMEDIATE`` transaction so the status UPDATE and its paired lifecycle
event INSERT are atomic (deferred composite FK enforces the pairing at commit).

Database-level guarantees (0008 triggers/CHECK/FK) are the authority; this
service adds the API-facing rules that cannot live in SQLite: baseline
freezing (§12), evidence fingerprints (§13.2), retest eligibility U1-U20
(§15.3) and acceptance evaluation (§13.1/§26).

D-01/D-02/D-03 are DECISION_REQUIRED: the D-01=B alternative branch, the
``acceptance_deviation`` event and the D-02=A high-priority-task guard are
deliberately NOT implemented here (blocked features, §23).
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from workbench.optimization_models import (
    MetricTarget,
    OptimizationUnitCreate,
    OptimizationUnitUpdate,
    QuestionScopeItem,
    SuccessCriterion,
    UnitTransition,
)
from workbench.store import ConflictError, new_id

UNIT_STATUSES = ('draft', 'active', 'paused', 'completed', 'archived')
TERMINAL_LINK_STATUSES = ('completed', 'archived')
SCOPE_ROLES = ('baseline', 'monitoring', 'exploratory', 'acceptance')
RELATION_TYPES = ('primary', 'supporting')
NUMERIC_METRICS = ('score', 'mention_rate')
EXPOSURE_LABELS = ('首位推荐', '包含推荐', '仅背景提及', '未提及')
EVIDENCE_SCHEMA_VERSION = 1

LEGAL_TRANSITIONS = {
    ('draft', 'active'), ('draft', 'archived'),
    ('active', 'paused'), ('active', 'completed'), ('active', 'archived'),
    ('paused', 'active'), ('paused', 'archived'),
    ('completed', 'active'), ('completed', 'archived'),
}
EVENT_FOR_TRANSITION = {
    'draft->active': 'activated', 'active->paused': 'paused',
    'paused->active': 'resumed', 'active->completed': 'completed',
    'completed->active': 'cycle_started', 'draft->archived': 'archived',
    'active->archived': 'archived', 'paused->archived': 'archived',
    'completed->archived': 'archived',
}

# 05 §6.5「必须记录」列：暂停原因 / 恢复原因 / 重启原因 / 归档原因。
REASON_REQUIRED_TRANSITIONS = {
    ('active', 'paused'), ('paused', 'active'), ('completed', 'active'),
    ('draft', 'archived'), ('active', 'archived'), ('paused', 'archived'),
    ('completed', 'archived'),
}


class OptimizationError(ValueError):
    """A Stage D rule violation; the API maps it to 422 + reason_code."""

    def __init__(self, message: str, reason_code: str):
        super().__init__(message)
        self.reason_code = reason_code


class UnitNotFound(Exception):
    """Missing or out-of-scope Stage D unit; API maps to 404."""


def _numeric_comparisons() -> tuple[str, ...]:
    return ('gte', 'lte', 'change_gte', 'change_lte')


def validate_metric_targets(targets) -> None:
    """Reject semantically impossible metric targets (V9 §12.4 / P1-3).

    ``exposure_label`` is a share gate: ``share_gte`` with ``0 < value <= 1``
    and an explicit label set. Numeric metrics use the numeric comparisons with
    a concrete target value. Anything else is a contract error, not a silent
    "never passes" rule.
    """
    if targets is None:
        return
    for target in targets:
        metric = target.metric
        comparison = target.comparison
        if metric not in ('score', 'mention_rate', 'exposure_label'):
            raise OptimizationError(f'未知指标：{metric}', 'field_invalid')
        if metric == 'exposure_label':
            if comparison != 'share_gte':
                raise OptimizationError('exposure_label 必须使用 share_gte 占比门槛',
                                        'field_invalid')
            value = target.target_value
            if value is None or not (0 < float(value) <= 1):
                raise OptimizationError('share_gte 目标值必须满足 0 < target_value <= 1',
                                        'field_invalid')
            labels = target.target_labels or []
            if not labels or any(item not in EXPOSURE_LABELS for item in labels):
                raise OptimizationError('exposure_label 需要合法的 target_labels',
                                        'field_invalid')
            continue
        if comparison not in _numeric_comparisons():
            raise OptimizationError('数值指标不支持该 comparison', 'field_invalid')
        if target.target_value is None:
            raise OptimizationError('数值指标必须提供 target_value', 'field_invalid')


def validate_criteria(criteria) -> None:
    """Every success criterion must be evaluable by the acceptance engine."""
    seen: set[str] = set()
    for criterion in criteria:
        if criterion.criterion_id in seen:
            raise OptimizationError(f'criterion_id 重复：{criterion.criterion_id}',
                                    'field_invalid')
        seen.add(criterion.criterion_id)
        if criterion.kind not in ('metric', 'qualitative'):
            raise OptimizationError('criterion.kind 必须是 metric 或 qualitative',
                                    'field_invalid')
        if criterion.kind == 'qualitative':
            continue
        if criterion.metric not in ('score', 'mention_rate', 'exposure_label'):
            raise OptimizationError('metric 标准缺少合法 metric', 'field_invalid')
        if criterion.metric == 'exposure_label':
            if criterion.comparison != 'share_gte':
                raise OptimizationError('exposure_label 标准必须使用 share_gte',
                                        'field_invalid')
            value = criterion.target_value
            if value is None or not (0 < float(value) <= 1):
                raise OptimizationError('share_gte 标准的目标值必须满足 0 < value <= 1',
                                        'field_invalid')
            continue
        if criterion.comparison not in _numeric_comparisons():
            raise OptimizationError('metric 标准的 comparison 不合法', 'field_invalid')
        if criterion.target_value is None:
            raise OptimizationError('metric 标准必须提供 target_value', 'field_invalid')


def validate_targets_against_scope(scope, metric_targets) -> None:
    """V9 §18.10 cross-field guard: MetricTarget lives inside the same Scope.

    A concrete ``platform`` MUST be one of ``scope.platforms``; a non-null
    ``channel`` MUST be one of ``scope.coverage``. ``channel=None`` keeps its
    approved P2-3 meaning ("every allowed channel of that platform") and is
    never rejected here; an empty string is a string, not a null, so it fails
    the coverage membership test like any other value. ``platform=None`` keeps
    the runtime-model meaning of "applies across the scope" (the same
    semantics the acceptance engine's ``_target_matches`` gives it), so only a
    *concrete* platform outside the scope is a violation. The runtime
    ScopeSpec models platforms × coverage as a flat cartesian product — no
    per-platform pairing structure exists — so a (platform, channel) pair can
    only be judged set-membership-wise. Raises 422 ``field_invalid``.
    """
    if scope is None or not metric_targets:
        return
    platforms = set(scope.get('platforms') or [])
    coverage = set(scope.get('coverage') or [])
    for target in metric_targets:
        if isinstance(target, dict):
            platform, channel = target.get('platform'), target.get('channel')
        else:
            platform, channel = target.platform, target.channel
        if platform is not None and platform not in platforms:
            raise OptimizationError(
                f"MetricTarget.platform '{platform}' 不在当前 scope.platforms 内",
                'field_invalid')
        if channel is not None and channel not in coverage:
            raise OptimizationError(
                f"MetricTarget.channel '{channel}' 不在当前 scope.coverage 内",
                'field_invalid')


def _now() -> str:
    """UTC RFC3339 with milliseconds and Z suffix (V9 §6.6)."""
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S.') + f'{datetime.now(UTC).microsecond // 1000:03d}Z'


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha256_hex(value) -> str:
    return 'sha256:' + hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def parse_ts(value):
    if not value:
        return None
    try:
        timestamp = value[:-1] + '+00:00' if value.endswith('Z') else value
        parsed = datetime.fromisoformat(timestamp)
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else None


# ---------------------------------------------------------------- evidence

def capture_settings_digest(capture_settings) -> str:
    return sha256_hex(capture_settings)


def evidence_fingerprint(observation: dict) -> dict:
    """Canonical evidence contract for one observation (V9 §13.2)."""
    settings = observation.get('capture_settings')
    if not isinstance(settings, dict) or not settings:
        raise OptimizationError('观测缺少 capture_settings，证据不可冻结', 'evidence_freeze_missing')
    identity = {
        'observation_id': observation.get('id'),
        'brand_id': observation.get('brand_id'),
        'batch_id': observation.get('batch_id'),
        'job_id': observation.get('job_id'),
        'question_id': observation.get('question_id'),
        'question_version': observation.get('question_version'),
        'platform': observation.get('platform'),
        'channel': observation.get('channel'),
        'is_mock': int(bool(observation.get('is_mock'))),
        'status': observation.get('status'),
        'collected_at': observation.get('collected_at'),
    }
    identity_digest = sha256_hex(identity)
    settings_digest = capture_settings_digest(settings)
    content = {
        'answer': observation.get('answer'),
        'score': observation.get('score'),
        'exposure': observation.get('exposure'),
        'raw_record': observation.get('raw_record'),
        'import_versions': observation.get('import_versions') or [],
        'effective_config_fingerprint': observation.get('effective_config_fingerprint'),
    }
    content_digest = sha256_hex(content)
    evidence_digest = sha256_hex({
        'schema_version': EVIDENCE_SCHEMA_VERSION,
        'identity': identity_digest,
        'capture_settings': settings_digest,
        'content': content_digest,
    })
    return {
        'schema_version': EVIDENCE_SCHEMA_VERSION,
        'identity': identity,
        'identity_digest': identity_digest,
        'capture_settings': settings,
        'capture_settings_digest': settings_digest,
        'content_digest': content_digest,
        'evidence_digest': evidence_digest,
    }


def evidence_freeze_payload(baseline: dict, followup: dict) -> dict:
    """Both-side frozen evidence stored additively in retests.result (V9 §15.3)."""
    base_fp, follow_fp = evidence_fingerprint(baseline), evidence_fingerprint(followup)
    return {
        'schema_version': EVIDENCE_SCHEMA_VERSION,
        'frozen_at': _now(),
        'baseline': base_fp,
        'followup': follow_fp,
        'capture_settings_match': base_fp['capture_settings_digest'] == follow_fp['capture_settings_digest'],
    }


# ---------------------------------------------------------------- helpers

def _loads(value, fallback=None):
    if value is None or value == '':
        return fallback
    if isinstance(value, (list, dict)):
        return value
    return json.loads(value)


def _row_to_unit(row) -> dict:
    unit = dict(row)
    for column in ('scope_json', 'success_criteria_json', 'metric_targets_json',
                   'acceptance_policy_json', 'baseline_snapshot_json'):
        unit[column] = _loads(unit.get(column))
    unit['is_mock'] = bool(unit['is_mock'])
    return unit


UNIT_COLUMNS = ('id', 'brand_id', 'code', 'name', 'objective', 'business_context',
                'scope_json', 'success_criteria_json', 'metric_targets_json',
                'acceptance_policy_json', 'priority', 'status', 'cycle_no',
                'cycle_started_at', 'owner_label', 'baseline_snapshot_json',
                'last_reviewed_at', 'is_mock', 'created_at', 'updated_at',
                'archived_at', 'row_version', 'last_transition_event_id',
                'last_transition_from_status')

_EVENTS_TABLE = 'optimization_unit_events'


class OptimizationService:
    def __init__(self, store, runtime_mode: str | None = None):
        """``runtime_mode`` is the mode of the Runtime that owns this service.

        Environment identity is never taken from the request body. It is read
        from the database marker (``runtime_state.workspace_mode``) inside the
        transaction, and cross-checked against the runtime context when the API
        passes one. A missing, unreadable or contradictory identity fails closed.
        """
        self.store = store
        self.runtime_mode = runtime_mode

    # -------------------------------------------------- environment identity

    def workspace_mode(self, conn) -> str:
        """Trusted workspace mode for this database connection (V9 §7.2)."""
        row = conn.execute(
            "SELECT value FROM runtime_state WHERE key='workspace_mode'"
        ).fetchone()
        if row is None:
            raise OptimizationError('数据库缺少 workspace_mode，无法确定环境身份',
                                    'environment_unknown')
        try:
            recorded = json.loads(row['value'])
        except (TypeError, ValueError) as exc:
            raise OptimizationError('workspace_mode 不是有效 JSON，环境身份不可信',
                                    'environment_unknown') from exc
        if recorded not in ('real', 'demo'):
            raise OptimizationError(f'workspace_mode 取值非法：{recorded!r}',
                                    'environment_unknown')
        if self.runtime_mode is not None and self.runtime_mode != recorded:
            raise OptimizationError('数据库环境与运行时环境不一致，拒绝跨环境操作',
                                    'environment_mismatch')
        return recorded

    def workspace_is_mock(self, conn) -> int:
        return 1 if self.workspace_mode(conn) == 'demo' else 0

    def _assert_unit_environment(self, conn, unit_row) -> None:
        """A unit must belong to the environment this service is bound to."""
        expected = self.workspace_is_mock(conn)
        if int(unit_row['is_mock']) != expected:
            raise OptimizationError('Unit 的 is_mock 与当前工作空间环境不一致',
                                    'environment_mismatch')

    # -------------------------------------------------- reading

    def get_unit_row(self, conn, unit_id: str, brand_id: str | None = None):
        row = conn.execute('SELECT * FROM optimization_units WHERE id=?', (unit_id,)).fetchone()
        if row is None or (brand_id and row['brand_id'] != brand_id):
            raise UnitNotFound(unit_id)
        self._assert_unit_environment(conn, row)
        return row

    def _event(self, conn, event_id: str, unit_row, event_type: str, actor_label: str,
               reason: str | None, before: dict, after: dict,
               baseline_snapshot: str | None = None, from_status: str | None = None):
        from_status = from_status if from_status is not None else unit_row['status']
        conn.execute(
            f'INSERT INTO {_EVENTS_TABLE} (id, brand_id, optimization_unit_id, cycle_no, event_type,'
            ' from_status, to_status, actor_label, reason, before_snapshot_json,'
            ' after_snapshot_json, baseline_snapshot_json, created_at)'
            ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (event_id, unit_row['brand_id'], unit_row['id'], unit_row['cycle_no'], event_type,
             None if event_type == 'created' else from_status, unit_row['status'], actor_label,
             reason, canonical(before), canonical(after), baseline_snapshot, _now()))

    def _snapshot_twelve(self, unit_row) -> dict:
        return {
            'id': unit_row['id'], 'brand_id': unit_row['brand_id'], 'code': unit_row['code'],
            'name': unit_row['name'], 'objective': unit_row['objective'],
            'business_context': unit_row['business_context'], 'scope': unit_row['scope_json'],
            'success_criteria': unit_row['success_criteria_json'],
            'metric_targets': unit_row['metric_targets_json'],
            'acceptance_policy': unit_row['acceptance_policy_json'],
            'priority': unit_row['priority'], 'owner_label': unit_row['owner_label'],
        }

    # -------------------------------------------------- create

    def create_unit(self, payload: OptimizationUnitCreate) -> dict:
        self.store.validate_brand(payload.brand_id)
        if payload.priority < 1 or payload.priority > 5:
            raise OptimizationError('priority 必须是 1 到 5 的整数', 'field_invalid')
        if not payload.actor_label.strip():
            raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
        validate_criteria(payload.success_criteria)
        validate_metric_targets(payload.metric_targets)
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            is_mock = self.workspace_is_mock(conn)
            duplicate = conn.execute(
                'SELECT 1 FROM optimization_units WHERE brand_id=? AND code=?',
                (payload.brand_id, payload.code.strip())).fetchone()
            if duplicate:
                raise OptimizationError('同一品牌下 code 已存在', 'code_conflict')
            event_id = new_id('evt_')
            unit_id = new_id('unit_')
            timestamp = _now()
            scope = canonical(payload.scope.model_dump()) if payload.scope else None
            targets = canonical([t.model_dump() for t in payload.metric_targets]) if payload.metric_targets else None
            policy = canonical(payload.acceptance_policy.model_dump())
            criteria = canonical([c.model_dump() for c in payload.success_criteria])
            conn.execute(
                'INSERT INTO optimization_units (id, brand_id, code, name, objective,'
                ' business_context, scope_json, success_criteria_json, metric_targets_json,'
                ' acceptance_policy_json, priority, status, cycle_no, owner_label, is_mock,'
                ' created_at, updated_at, row_version, last_transition_event_id,'
                ' last_transition_from_status)'
                ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,NULL)',
                (unit_id, payload.brand_id, payload.code.strip(), payload.title.strip(),
                 payload.objective.strip(), payload.business_context, scope, criteria, targets,
                 policy, payload.priority, 'draft', 1, payload.owner_label,
                 is_mock, timestamp, timestamp, event_id))
            unit = _row_to_unit(self.get_unit_row(conn, unit_id))
            after = self._snapshot_twelve(unit)
            after['intent_ids'] = list(payload.intent_ids)
            after['question_scope'] = [q.model_dump() for q in payload.question_scope]
            self._event(conn, event_id, unit, 'created', payload.actor_label, None,
                        {}, after)
            # draft-stage associations (may be empty for an incomplete Draft)
            self._sync_intents(conn, unit, payload.intent_ids)
            self._sync_question_scope(conn, unit, payload.question_scope)
            return self.detail(conn, unit_id, payload.brand_id)

    # -------------------------------------------------- associations

    def _sync_intents(self, conn, unit_row, intent_ids, event_id=None):
        current = [r['intent_id'] for r in conn.execute(
            'SELECT intent_id FROM optimization_unit_intents WHERE optimization_unit_id=?',
            (unit_row['id'],)).fetchall()]
        wanted = list(dict.fromkeys(intent_ids))
        for intent_id in wanted:
            if intent_id in current:
                continue
            parent = conn.execute('SELECT brand_id,status FROM user_intents WHERE id=?',
                                  (intent_id,)).fetchone()
            if not parent or parent['brand_id'] != unit_row['brand_id']:
                raise OptimizationError('Intent 不存在或跨品牌', 'identity_mismatch')
            if parent['status'] != 'active':
                raise OptimizationError('Intent 不处于 active 状态，不能关联', 'intent_not_linkable')
            conn.execute('INSERT INTO optimization_unit_intents (brand_id, optimization_unit_id,'
                         ' intent_id, relation_type, created_at) VALUES (?,?,?,?,?)',
                         (unit_row['brand_id'], unit_row['id'], intent_id, 'primary', _now()))
        for intent_id in current:
            if intent_id not in wanted:
                conn.execute('DELETE FROM optimization_unit_intents WHERE optimization_unit_id=?'
                             ' AND intent_id=?', (unit_row['id'], intent_id))

    def _sync_question_scope(self, conn, unit_row, items: list[QuestionScopeItem]):
        conn.execute('DELETE FROM optimization_unit_questions WHERE optimization_unit_id=?',
                     (unit_row['id'],))
        for item in items:
            if item.scope_role not in SCOPE_ROLES:
                raise OptimizationError('scope_role 不合法', 'field_invalid')
            question = conn.execute('SELECT brand_id,is_mock,version FROM questions WHERE id=?',
                                    (item.question_id,)).fetchone()
            if not question or question['brand_id'] != unit_row['brand_id']:
                raise OptimizationError('Question 不存在或跨品牌', 'identity_mismatch')
            if question['version'] != item.question_version:
                raise OptimizationError('Question 版本不是当前最新版本', 'question_version_stale')
            if bool(question['is_mock']) != bool(unit_row['is_mock']):
                raise OptimizationError('Question 与 Unit 的 is_mock 不一致', 'identity_mismatch')
            conn.execute('INSERT INTO optimization_unit_questions (brand_id, optimization_unit_id,'
                         ' question_id, question_version, scope_role, is_required, mapping_status,'
                         ' created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)',
                         (unit_row['brand_id'], unit_row['id'], item.question_id,
                          item.question_version, item.scope_role, int(item.is_required),
                          'active', _now(), _now()))

    # -------------------------------------------------- patch

    PATCH_KEYS = frozenset({'title', 'objective', 'business_context', 'scope', 'success_criteria',
                  'metric_targets', 'acceptance_policy', 'priority', 'owner_label',
                  'intent_ids', 'question_scope'})

    def patch_unit(self, unit_id: str, payload: OptimizationUnitUpdate) -> dict:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != payload.expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if not payload.actor_label.strip():
                raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
            # P2-1: "field omitted" (keep the stored value) and "explicit null"
            # (a contract violation) must never be conflated. model_fields_set
            # is the precise record of what the client sent. owner_label is the
            # only nullable write field (its null clears the owner, per the
            # 06 contract); MetricTarget.channel keeps its approved null
            # exception inside nested payloads and is unaffected here.
            present_keys = payload.model_fields_set - {'expected_version', 'actor_label'}
            explicit_nulls = sorted(
                key for key in present_keys
                if getattr(payload, key) is None and key != 'owner_label')
            if explicit_nulls:
                raise OptimizationError(
                    '以下字段不允许显式 null（省略字段表示保持原值）：'
                    + '、'.join(explicit_nulls), 'field_invalid')
            status = row['status']
            if status in ('completed', 'archived'):
                raise OptimizationError('终态 Unit 不可编辑', 'state_transition_invalid')
            if status == 'draft':
                return self._patch_draft(conn, row, payload)
            # active/paused: only priority / owner_label (V9 §18.4)
            present = payload.model_dump(exclude_unset=True, exclude={'expected_version', 'actor_label'})
            if not present:
                raise OptimizationError('PATCH 未包含任何可修改字段', 'field_invalid')
            attempted = set(present) - {'priority', 'owner_label'}
            if attempted:
                raise OptimizationError('active/paused 状态仅允许修改 priority 与 owner_label',
                                        'frozen_field_immutable')
            before = self._snapshot_twelve(row)
            new_priority = payload.priority if payload.priority is not None else row['priority']
            new_owner = row['owner_label'] if 'owner_label' not in present else payload.owner_label
            conn.execute('UPDATE optimization_units SET priority=?, owner_label=?,'
                         ' row_version=row_version+1, updated_at=? WHERE id=?',
                         [new_priority, new_owner, _now(), unit_id])
            fresh = _row_to_unit(self.get_unit_row(conn, unit_id))
            after = self._snapshot_twelve(fresh)
            self._event(conn, new_id('evt_'), fresh, 'attributes_updated',
                        payload.actor_label, None, before, after)
            return self.detail(conn, unit_id)

    @staticmethod
    def _intent_ids(conn, unit_id: str) -> list[str]:
        return [r['intent_id'] for r in conn.execute(
            'SELECT intent_id FROM optimization_unit_intents WHERE optimization_unit_id=?'
            ' ORDER BY intent_id', (unit_id,)).fetchall()]

    @staticmethod
    def _question_scope_snapshot(conn, unit_id: str) -> list[dict]:
        return [dict(r) for r in conn.execute(
            'SELECT question_id, question_version, scope_role, is_required, mapping_status'
            ' FROM optimization_unit_questions WHERE optimization_unit_id=?'
            ' ORDER BY question_id, scope_role', (unit_id,)).fetchall()]

    def _patch_draft(self, conn, row, payload: OptimizationUnitUpdate) -> dict:
        before = self._snapshot_twelve(row)
        fields = {}
        present = payload.model_dump(exclude_unset=True)
        for key in ('title', 'objective', 'business_context'):
            if key not in present:
                continue
            value = present[key]
            if value is None:
                # explicit null is reserved for the documented nullable fields
                raise OptimizationError(f'{key} 不允许为 null', 'field_invalid')
            fields['name' if key == 'title' else key] = value.strip()
        if 'scope' in present:
            if payload.scope is None:
                raise OptimizationError('scope 不允许为 null；如需清空请提交空对象或省略字段', 'field_invalid')
            fields['scope_json'] = canonical(payload.scope.model_dump())
        if 'metric_targets' in present:
            if payload.metric_targets is None:
                raise OptimizationError('metric_targets 不允许为 null', 'field_invalid')
            validate_metric_targets(payload.metric_targets)
            fields['metric_targets_json'] = canonical([t.model_dump() for t in payload.metric_targets])
        if 'success_criteria' in present:
            # V9 §18.4 lists success_criteria as a draft-editable field; the
            # completion guard reads the stored array, so it must stay valid.
            if payload.success_criteria is None:
                raise OptimizationError('success_criteria 不允许为 null', 'field_invalid')
            if not payload.success_criteria:
                raise OptimizationError('success_criteria 不能为空数组', 'field_invalid')
            validate_criteria(payload.success_criteria)
            fields['success_criteria_json'] = canonical(
                [c.model_dump() for c in payload.success_criteria])
        if 'acceptance_policy' in present:
            if payload.acceptance_policy is None:
                raise OptimizationError('acceptance_policy 不允许为 null', 'field_invalid')
            fields['acceptance_policy_json'] = canonical(payload.acceptance_policy.model_dump())
        if 'priority' in present and payload.priority is not None:
            fields['priority'] = payload.priority
        if 'owner_label' in present:
            fields['owner_label'] = payload.owner_label
        associations = {k for k in ('intent_ids', 'question_scope') if k in present}
        if associations:
            # Association-only PATCHes carry no scalar column change, so the
            # event diff has to include the link sets or it would be empty.
            before['intent_ids'] = self._intent_ids(conn, row['id'])
            before['question_scope'] = self._question_scope_snapshot(conn, row['id'])
        if not fields and not associations:
            # An empty PATCH must not mint an empty attributes_updated event or
            # bump row_version; it is a client bug, not a no-op success.
            raise OptimizationError('PATCH 未包含任何可修改字段', 'field_invalid')
        # Every accepted PATCH bumps row_version, including association-only
        # PATCHes: an intent/question_scope change is a real state change that
        # mints an event, so a stale expected_version must not stay reusable.
        assignments = ', '.join([f'{k}=?' for k in fields] +
                                ['row_version=row_version+1', 'updated_at=?'])
        conn.execute('UPDATE optimization_units SET ' + assignments + ' WHERE id=?',
                     [*fields.values(), _now(), row['id']])
        fresh = self.get_unit_row(conn, row['id'])
        if 'intent_ids' in present and payload.intent_ids is not None:
            self._sync_intents(conn, fresh, payload.intent_ids)
        if 'question_scope' in present and payload.question_scope is not None:
            self._sync_question_scope(conn, fresh, payload.question_scope)
        fresh = self.get_unit_row(conn, row['id'])
        after = self._snapshot_twelve(fresh)
        if associations:
            after['intent_ids'] = self._intent_ids(conn, row['id'])
            after['question_scope'] = self._question_scope_snapshot(conn, row['id'])
        self._event(conn, new_id('evt_'), fresh, 'attributes_updated',
                    payload.actor_label, None, before, after)
        return self.detail(conn, row['id'])

    # -------------------------------------------------- baseline freeze

    def _validate_activation_readiness(self, conn, unit_row) -> None:
        """07 §8.3 / 05 §6.5 Activation guard: 目标 · 意图 · 范围 · 标准.

        Runs before every freeze path (draft->active and completed->active) so a
        baseline can never be frozen for a Unit that is not activation-ready.
        """
        if unit_row['scope_json'] is None:
            raise OptimizationError('scope 尚未配置，无法激活', 'baseline_incomplete')
        if unit_row['metric_targets_json'] is None:
            raise OptimizationError('metric_targets 尚未配置，无法激活', 'baseline_incomplete')
        try:
            validate_metric_targets([MetricTarget(**t) for t in unit_row['metric_targets_json']])
            validate_criteria([SuccessCriterion(**c) for c in unit_row['success_criteria_json'] or []])
        except TypeError as exc:
            raise OptimizationError('存储的成功标准或指标目标结构非法', 'field_invalid') from exc
        # V9 §18.10: the targets must sit inside the scope of the SAME state
        # being validated. Both call sites pass the final target state (the
        # current Draft row, or the provisional new-cycle row after applying
        # the request's objective/scope/metric_targets), so a new cycle can
        # never be activated with targets that only fit the old scope. This
        # runs before the baseline freeze and before any write.
        validate_targets_against_scope(unit_row['scope_json'], unit_row['metric_targets_json'])
        if not (unit_row['success_criteria_json'] or []):
            raise OptimizationError('success_criteria 为空，无法激活', 'baseline_incomplete')
        if not (unit_row['objective'] or '').strip():
            raise OptimizationError('objective 为空，无法激活', 'baseline_incomplete')
        # 07 §8.3: "关联至少一个有效 UserIntent". Validity is re-read at guard
        # time, so an intent archived after linking no longer counts.
        intents = conn.execute(
            'SELECT i.id, i.status, i.brand_id FROM optimization_unit_intents l'
            ' JOIN user_intents i ON i.id = l.intent_id'
            ' WHERE l.optimization_unit_id=?', (unit_row['id'],)).fetchall()
        if not any(r['status'] == 'active' and r['brand_id'] == unit_row['brand_id']
                   for r in intents):
            raise OptimizationError('激活前必须关联至少一个有效（active）UserIntent',
                                    'intent_missing')

    def _freeze_baseline(self, conn, unit_row, baseline_batch_id: str, actor_label: str) -> dict:
        """V9 §12: server-side freeze from a real batch; fail-closed."""
        scope = unit_row['scope_json']
        policy = unit_row['acceptance_policy_json']
        batch = conn.execute('SELECT * FROM batches WHERE id=?', (baseline_batch_id,)).fetchone()
        if batch is None:
            raise OptimizationError('基线批次不存在', 'baseline_incomplete')
        brand_ids = _loads(batch['brand_ids'], [])
        if unit_row['brand_id'] not in brand_ids:
            raise OptimizationError('基线批次与 Unit 品牌不一致', 'identity_mismatch')
        if bool(batch['is_mock']) != bool(unit_row['is_mock']):
            raise OptimizationError('基线批次与 Unit 的 is_mock 不一致', 'identity_mismatch')
        if batch['status'] != 'completed':
            raise OptimizationError('基线批次未完成', 'baseline_incomplete')
        if not batch['planned'] or batch['planned'] <= 0:
            raise OptimizationError('基线批次 planned 非法', 'baseline_incomplete')
        jobs = conn.execute('SELECT * FROM jobs WHERE batch_id=? ORDER BY id', (baseline_batch_id,)).fetchall()
        if len(jobs) != batch['planned']:
            raise OptimizationError('批次实际 Job 数与 planned 不一致', 'baseline_incomplete')
        bad_jobs = [j for j in jobs if j['status'] != 'completed']
        if bad_jobs:
            raise OptimizationError('批次内存在未完成 Job', 'baseline_incomplete')
        if not jobs:
            raise OptimizationError('批次内没有 Job', 'baseline_incomplete')
        finished = parse_ts(batch['finished_at'] or '')
        window = policy.get('baseline_window_days') if isinstance(policy, dict) else None
        if finished is None or window is None:
            raise OptimizationError('批次完成时间或 baseline_window_days 未知', 'baseline_stale')
        now_ts = parse_ts(_now())
        if (now_ts - finished).days > window:
            raise OptimizationError('基线批次超出 baseline window', 'baseline_stale')

        # Unit scope coverage set: acceptance questions × platforms × coverage
        scope_rows = conn.execute(
            'SELECT * FROM optimization_unit_questions WHERE optimization_unit_id=?',
            (unit_row['id'],)).fetchall()
        if not scope_rows:
            raise OptimizationError('Unit 没有题目范围，无法冻结', 'baseline_incomplete')
        stale = [r for r in scope_rows if r['mapping_status'] != 'active']
        if stale:
            raise OptimizationError('存在 needs_review 的题目映射，先完成复核', 'question_version_stale')
        expected_keys = {(r['question_id'], r['question_version']) for r in scope_rows}
        platform_set = set(scope.get('platforms') or [])
        coverage_set = set(scope.get('coverage') or [])

        by_question: dict[tuple, list] = {}
        used_job_ids: set[str] = set()
        for job in jobs:
            if job['brand_id'] != unit_row['brand_id']:
                raise OptimizationError('Job 品牌与 Unit 不一致', 'baseline_incomplete')
            if platform_set and job['platform'] not in platform_set:
                raise OptimizationError('批次包含 Unit scope 之外的 Job', 'baseline_out_of_scope')
            if coverage_set and (job['channel'] or '') not in coverage_set:
                raise OptimizationError('批次包含 Unit scope 之外的 Job', 'baseline_out_of_scope')
            if job['id'] in used_job_ids:
                raise OptimizationError('Job 重复', 'baseline_incomplete')
            used_job_ids.add(job['id'])
            obs_row = conn.execute('SELECT * FROM observations WHERE job_id=?', (job['id'],)).fetchall()
            if len(obs_row) != 1:
                raise OptimizationError('Job 与 Observation 不是一一对应', 'baseline_incomplete')
            obs = self.store.decode(obs_row[0])
            # V9 §12.3 双向血缘 13 项
            if obs.get('id') != job['observation_id']:
                raise OptimizationError('Job/Observation 血缘不一致', 'baseline_incomplete')
            if obs.get('job_id') != job['id'] or obs.get('batch_id') != job['batch_id']:
                raise OptimizationError('Observation 的 job/batch 血缘不一致', 'baseline_incomplete')
            if obs.get('brand_id') != unit_row['brand_id'] or job['brand_id'] != unit_row['brand_id']:
                raise OptimizationError('Observation 品牌不一致', 'baseline_incomplete')
            if obs.get('question_id') != job['question_id']:
                raise OptimizationError('Observation 的 question 与 Job 不一致', 'baseline_incomplete')
            if int(obs.get('question_version') or 0) != int(job['question_version'] or 0):
                raise OptimizationError('Observation 的 question_version 与 Job 不一致', 'baseline_incomplete')
            if obs.get('platform') != job['platform'] or obs.get('channel') != job['channel']:
                raise OptimizationError('Observation 的平台/通道与 Job 不一致', 'baseline_incomplete')
            if obs.get('status') not in ('completed', 'success'):
                raise OptimizationError('Observation 状态不合格', 'baseline_incomplete')
            if not obs.get('answer'):
                raise OptimizationError('Observation 缺少原始回答', 'baseline_incomplete')
            if bool(obs.get('is_mock')) != bool(unit_row['is_mock']):
                raise OptimizationError('Observation 的 is_mock 不一致', 'baseline_incomplete')
            if (obs.get('question_id'), obs.get('question_version')) not in expected_keys:
                raise OptimizationError('批次包含 Unit 题目范围之外的观测', 'baseline_out_of_scope')
            fp = evidence_fingerprint(obs)
            item = {
                'platform': job['platform'], 'channel': job['channel'],
                'job_id': job['id'], 'observation_id': obs['id'],
                'observation_status': obs['status'], 'score': obs.get('score'),
                'exposure': obs.get('exposure'),
                'mentioned': self._mentioned(unit_row['brand_id'], obs.get('answer')),
                'collected_at': obs.get('collected_at'),
                'is_mock': int(bool(obs.get('is_mock'))),
                'capture_settings': fp['capture_settings'],
                'capture_settings_digest': fp['capture_settings_digest'],
                'evidence_schema_version': fp['schema_version'],
                'evidence_digest': fp['evidence_digest'],
            }
            by_question.setdefault((obs['question_id'], int(obs['question_version'])), []).append(item)

        missing = sorted(f'{qid}@v{ver}' for qid, ver in expected_keys if (qid, ver) not in by_question)
        if missing:
            raise OptimizationError('基线快照缺少以下题目覆盖：' + '、'.join(missing), 'baseline_incomplete')

        # 05 §7.2 第 6—7 步：计划组合 = 题目 × 平台 × 通道。逐字段"属于允许集合"
        # 不等于覆盖——2×2 的计划不能只凭一个单元格的样本通过完整性判定。
        required_rows = [r for r in scope_rows if r['is_required']]
        expected_combos = {
            (r['question_id'], r['question_version'], platform, channel)
            for r in required_rows for platform in platform_set for channel in coverage_set}
        actual_combos = {
            (qid, ver, item['platform'], item['channel'])
            for (qid, ver), items in by_question.items() for item in items}
        missing_combos = sorted(expected_combos - actual_combos)
        if missing_combos:
            rendered = '、'.join(f'{qid}@v{ver}/{platform}/{channel}'
                                 for qid, ver, platform, channel in missing_combos)
            raise OptimizationError(
                f'基线快照缺少以下 题目×平台×通道 组合覆盖：{rendered}',
                'baseline_coverage_incomplete')

        questions_section = []
        for (qid, ver), items in sorted(by_question.items()):
            role = next(r['scope_role'] for r in scope_rows if r['question_id'] == qid)
            required = next(bool(r['is_required']) for r in scope_rows if r['question_id'] == qid)
            scores = [i['score'] for i in items if isinstance(i['score'], (int, float))]
            counts: dict[str, int] = {}
            for i in items:
                counts[i['exposure']] = counts.get(i['exposure'], 0) + 1
            questions_section.append({
                'question_id': qid, 'question_version': ver, 'scope_role': role,
                'is_required': int(required), 'items': items,
                'sample_count': len(items),
                'score_avg': (sum(scores) / len(scores)) if scores else None,
                'score_sample_count': len(scores),
                'exposure_label_counts': counts,
            })
        snapshot = {
            'snapshot_version': 1, 'source': 'baseline_batch', 'batch_id': baseline_batch_id,
            'batch_finished_at': batch['finished_at'], 'brand_id': unit_row['brand_id'],
            'is_mock': int(bool(unit_row['is_mock'])), 'cycle_no': unit_row['cycle_no'],
            'platforms': sorted(platform_set), 'coverage': sorted(coverage_set),
            'declared_sample_types': list(scope.get('sample_types') or []),
            'sample_type_provenance': 'unit_scope_declaration',
            'batch_sample_type_available': False,
            'frozen_at': _now(), 'frozen_by_label': actor_label,
            'scope_digest': sha256_hex(scope),
            'questions': questions_section,
            'totals': {'planned': batch['planned'], 'jobs': len(jobs),
                       'observations': sum(q['sample_count'] for q in questions_section)},
        }
        snapshot['snapshot_digest'] = sha256_hex(
            {k: v for k, v in snapshot.items() if k != 'snapshot_digest'})
        return snapshot

    @staticmethod
    def _mentioned(brand_id: str, answer: str | None) -> bool:
        from workbench.store import ALIASES
        if not answer:
            return False
        lowered = answer.lower()
        return any(alias in lowered for alias in ALIASES[brand_id])

    # -------------------------------------------------- transitions

    def transition(self, unit_id: str, payload: UnitTransition) -> dict:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != payload.expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if not payload.actor_label.strip():
                raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
            old_status, target = row['status'], payload.target_status
            key = (old_status, target)
            if key not in LEGAL_TRANSITIONS:
                raise OptimizationError('非法状态转换', 'state_transition_invalid')
            # 05 §6.5: 暂停 / 恢复 / 重启 / 归档都必须记录原因。
            if key in REASON_REQUIRED_TRANSITIONS and not (payload.reason or '').strip():
                raise OptimizationError('该状态转换必须填写原因（reason）', 'reason_required')
            # P2-1 (related path): an explicit null on a new-cycle goal field is
            # a client bug, not "keep the previous value"; omit the field to
            # carry the old goal into the new cycle.
            goal_nulls = sorted(
                key for key in ({'objective', 'scope', 'metric_targets'}
                                & payload.model_fields_set)
                if getattr(payload, key) is None)
            if goal_nulls:
                raise OptimizationError(
                    '新周期目标字段不允许显式 null（省略字段表示沿用原值）：'
                    + '、'.join(goal_nulls), 'field_invalid')
            before = self._snapshot_twelve(row)
            event_type = EVENT_FOR_TRANSITION[f'{old_status}->{target}']
            event_id = new_id('evt_')
            timestamp = _now()
            snapshot_json = None
            extra_sql = ''
            params_tail: list = []
            acceptance_summary = None

            if target == 'completed' and old_status == 'active':
                acceptance_summary = self.evaluate_acceptance(conn, row, payload.acceptance)
                if acceptance_summary['overall'] != 'passed':
                    raise OptimizationError(
                        '验收未通过：' + '、'.join(acceptance_summary['reason_codes']),
                        acceptance_summary['reason_codes'][0] if acceptance_summary['reason_codes']
                        else 'acceptance_incomplete')
            elif target == 'active' and old_status == 'draft':
                self._validate_activation_readiness(conn, row)
                if not payload.baseline_batch_id:
                    raise OptimizationError('激活需要 baseline_batch_id', 'baseline_incomplete')
                snapshot = self._freeze_baseline(conn, row, payload.baseline_batch_id, payload.actor_label)
                snapshot_json = canonical(snapshot)
                extra_sql = ', cycle_started_at=? , baseline_snapshot_json=?'
                params_tail = [timestamp, snapshot_json]
            elif target == 'active' and old_status == 'paused':
                if self._paused_requires_refreeze(conn, row):
                    if not payload.baseline_batch_id:
                        raise OptimizationError('版本漂移后恢复必须携带新的 baseline_batch_id 重冻结',
                                                'baseline_incomplete')
                    snapshot = self._freeze_baseline(conn, row, payload.baseline_batch_id, payload.actor_label)
                    snapshot_json = canonical(snapshot)
                    extra_sql = ', baseline_snapshot_json=?'
                    params_tail = [snapshot_json]
            elif target == 'active' and old_status == 'completed':
                if not payload.baseline_batch_id:
                    raise OptimizationError('新周期需要新的 baseline_batch_id', 'baseline_incomplete')
                previous_batch = (row['baseline_snapshot_json'] or {}).get('batch_id')
                if previous_batch == payload.baseline_batch_id:
                    # N82 (API path): a new cycle requires NEW evidence; re-freezing
                    # the same batch would mint a byte-different but semantically
                    # identical snapshot, which T-U2 cannot catch (digest includes
                    # frozen_at). Enforce batch identity change here.
                    raise OptimizationError('新周期必须使用与上一周期不同的基线批次',
                                            'baseline_incomplete')
                goal_sql = ''
                goal_params: list = []
                if payload.objective is not None:
                    goal_sql += ', objective=?'
                    goal_params.append(payload.objective.strip())
                if payload.scope is not None:
                    goal_sql += ', scope_json=?'
                    goal_params.append(canonical(payload.scope.model_dump()))
                if payload.metric_targets is not None:
                    goal_sql += ', metric_targets_json=?'
                    goal_params.append(canonical([t.model_dump() for t in payload.metric_targets]))
                # P1-6: the new-cycle goal state (objective / scope /
                # metric_targets / cycle_no) is applied to the provisional row
                # BEFORE readiness validation and baseline freeze, so the guard
                # and the frozen snapshot judge — and digest — exactly what
                # this transition will persist, never the previous cycle's
                # scope or metric_targets.
                provisional = dict(row)
                provisional['cycle_no'] = row['cycle_no'] + 1
                if payload.objective is not None:
                    provisional['objective'] = payload.objective.strip()
                if payload.scope is not None:
                    provisional['scope_json'] = payload.scope.model_dump()
                if payload.metric_targets is not None:
                    provisional['metric_targets_json'] = [t.model_dump()
                                                          for t in payload.metric_targets]
                self._validate_activation_readiness(conn, provisional)
                # Freeze with the NEW cycle state so the snapshot is stamped
                # (cycle_no, scope_digest, platform/coverage sets) correctly;
                # T-U2 then enforces cycle+1 + new snapshot + new start.
                snapshot = self._freeze_baseline(conn, provisional, payload.baseline_batch_id,
                                                 payload.actor_label)
                if (parse_ts(timestamp) or datetime.now(UTC)) <= (parse_ts(row['cycle_started_at'] or '')
                                                                  or datetime.min.replace(tzinfo=UTC)):
                    raise OptimizationError('新周期起点必须严格晚于上一周期', 'state_transition_invalid')
                snapshot_json = canonical(snapshot)
                extra_sql = goal_sql + ', cycle_no=?, cycle_started_at=?, baseline_snapshot_json=?'
                params_tail = [*goal_params, row['cycle_no'] + 1, timestamp, snapshot_json]
            else:  # -> paused or -> archived
                if target == 'archived':
                    extra_sql = ', archived_at=?'
                    params_tail = [timestamp]

            sets = ('status=?, last_transition_event_id=?, last_transition_from_status=?,'
                    ' row_version=row_version+1, updated_at=?')
            base_params = [target, event_id, old_status, timestamp]
            after_row = dict(row)
            after_row['status'] = target
            if target == 'active' and old_status == 'completed':
                after_row['cycle_no'] = row['cycle_no'] + 1
                after_row['cycle_started_at'] = timestamp
                after_row['baseline_snapshot_json'] = _loads(snapshot_json)
                if payload.objective is not None:
                    after_row['objective'] = payload.objective.strip()
                if payload.scope is not None:
                    after_row['scope_json'] = payload.scope.model_dump()
                if payload.metric_targets is not None:
                    after_row['metric_targets_json'] = [t.model_dump() for t in payload.metric_targets]
            elif snapshot_json is not None and old_status == 'draft':
                after_row['cycle_started_at'] = timestamp
                after_row['baseline_snapshot_json'] = _loads(snapshot_json)
            elif snapshot_json is not None:
                after_row['baseline_snapshot_json'] = _loads(snapshot_json)
            after = self._snapshot_twelve(after_row)
            if target == 'completed':
                after['acceptance_summary'] = acceptance_summary
            after['baseline_snapshot_digest'] = (_loads(snapshot_json) or {}).get('snapshot_digest') \
                if snapshot_json else (row['baseline_snapshot_json'] or {}).get('snapshot_digest')

            conn.execute('UPDATE optimization_units SET ' + sets + extra_sql + ' WHERE id=?',
                         [*base_params, *params_tail, unit_id])
            fresh_row = self.get_unit_row(conn, unit_id)
            self._event(conn, event_id, fresh_row, event_type, payload.actor_label,
                        payload.reason, before, after,
                        baseline_snapshot=snapshot_json, from_status=old_status)
            return self.detail(conn, unit_id)

    def _paused_requires_refreeze(self, conn, row) -> bool:
        if not row['baseline_snapshot_json']:
            return False
        snapshot = row['baseline_snapshot_json']
        frozen_versions = {q['question_id']: q['question_version'] for q in snapshot.get('questions', [])}
        rows = conn.execute('SELECT question_id, question_version FROM optimization_unit_questions'
                            ' WHERE optimization_unit_id=? AND mapping_status=\'active\'', (row['id'],)).fetchall()
        return any(frozen_versions.get(r['question_id']) not in (None, r['question_version']) for r in rows)

    # -------------------------------------------------- acceptance

    # Completion (active->completed) runs inside transition(): the acceptance
    # material travels on UnitTransition.acceptance and the completed event's
    # after-snapshot carries the acceptance_summary (V9 §17.4/§26).

    # -------------------------------------------------- eligibility (U1-U20)

    def _qualifying_retests(self, conn, unit_row) -> tuple[list[dict], list[str]]:
        """Compute qualifying retest pairs for the unit's current cycle."""
        reasons: list[str] = []
        snapshot = unit_row['baseline_snapshot_json']
        if not snapshot:
            return [], ['baseline_incomplete']
        items_by_obs = {}
        for q in snapshot.get('questions', []):
            for item in q.get('items', []):
                items_by_obs[item['observation_id']] = {**item, 'question_id': q['question_id'],
                                                        'question_version': q['question_version']}
        linked_tasks = [r['task_id'] for r in conn.execute(
            'SELECT task_id FROM task_optimization_unit_links WHERE optimization_unit_id=?',
            (unit_row['id'],)).fetchall()]
        if not linked_tasks:
            return [], []
        placeholders = ','.join('?' for _ in linked_tasks)
        retest_rows = conn.execute(
            f'SELECT * FROM retests WHERE task_id IN ({placeholders}) ORDER BY created_at, id',
            linked_tasks).fetchall()
        qualifying: list[dict] = []
        seen_pairs: set[tuple] = set()
        cycle_start = parse_ts(unit_row['cycle_started_at'] or '')
        for r in retest_rows:
            retest = self.store.decode(r)
            result = retest.get('result') or {}
            freeze = result.get('evidence_freeze')
            baseline_obs = conn.execute('SELECT * FROM observations WHERE id=?',
                                        (retest['baseline_observation_id'],)).fetchone()
            followup_obs = conn.execute('SELECT * FROM observations WHERE id=?',
                                        (retest['followup_observation_id'],)).fetchone()
            if baseline_obs is None or followup_obs is None:
                reasons.append('evidence_freeze_missing')
                continue
            baseline = self.store.decode(baseline_obs)
            followup = self.store.decode(followup_obs)
            # U11-U14: baseline must be a snapshot item; identity must match
            item = items_by_obs.get(retest['baseline_observation_id'])
            if item is None:
                reasons.append('baseline_out_of_scope')
                continue
            # U16: the followup must belong to the same environment, brand and
            # question as the frozen baseline item. Without this a followup from
            # another brand (or the other environment) could satisfy a unit.
            if followup.get('brand_id') != unit_row['brand_id'] \
                    or bool(followup.get('is_mock')) != bool(unit_row['is_mock']):
                reasons.append('identity_mismatch')
                continue
            if followup.get('question_id') != item['question_id'] \
                    or int(followup.get('question_version') or 0) != int(item['question_version'] or 0):
                reasons.append('question_version_stale')
                continue
            # U15: cycle boundary — followup collected after cycle start
            follow_ts = parse_ts(followup.get('collected_at'))
            base_ts = parse_ts(baseline.get('collected_at'))
            if follow_ts is None or base_ts is None or (cycle_start and follow_ts < cycle_start) \
                    or follow_ts <= base_ts:
                reasons.append('timestamp_unparseable')
                continue
            # U17: snapshot item evidence must still match current baseline observation
            try:
                current_base_fp = evidence_fingerprint(baseline)
            except OptimizationError:
                reasons.append('evidence_freeze_missing')
                continue
            if current_base_fp['evidence_digest'] != item.get('evidence_digest') or \
                    current_base_fp['capture_settings_digest'] != item.get('capture_settings_digest'):
                reasons.append('evidence_changed')
                continue
            # U18: freeze structure present and baseline side matches the snapshot
            if not isinstance(freeze, dict) or freeze.get('schema_version') != EVIDENCE_SCHEMA_VERSION:
                reasons.append('evidence_freeze_missing')
                continue
            base_frozen = freeze.get('baseline') or {}
            if base_frozen.get('evidence_digest') != item.get('evidence_digest'):
                reasons.append('evidence_changed')
                continue
            # U19: followup current digest equals frozen followup digest
            follow_frozen = freeze.get('followup') or {}
            try:
                current_follow_fp = evidence_fingerprint(followup)
            except OptimizationError:
                reasons.append('evidence_freeze_missing')
                continue
            if current_follow_fp['evidence_digest'] != follow_frozen.get('evidence_digest'):
                reasons.append('evidence_changed')
                continue
            # U20: capture settings digests equal on both sides, now and at freeze
            if base_frozen.get('capture_settings_digest') != follow_frozen.get('capture_settings_digest') \
                    or current_base_fp['capture_settings_digest'] != current_follow_fp['capture_settings_digest']:
                reasons.append('evidence_changed')
                continue
            pair_key = (retest['baseline_observation_id'], retest['followup_observation_id'])
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            qualifying.append({'retest_id': retest['id'], 'task_id': retest['task_id'],
                               'baseline_observation_id': pair_key[0],
                               'followup_observation_id': pair_key[1],
                               'question_id': item['question_id'],
                               'question_version': item['question_version'],
                               'platform': followup.get('platform'), 'channel': followup.get('channel'),
                               'score': followup.get('score'), 'exposure': followup.get('exposure'),
                               'mentioned': self._mentioned(unit_row['brand_id'], followup.get('answer'))})
        return qualifying, sorted(set(reasons))

    def retest_eligibility(self, conn, row) -> dict:
        if not isinstance(row, dict):
            row = _row_to_unit(row)
        qualifying, reasons = self._qualifying_retests(conn, row)
        policy = row['acceptance_policy_json'] or {}
        snapshot = row['baseline_snapshot_json'] or {}
        snapshot_ok = True
        if snapshot:
            digest = snapshot.get('snapshot_digest')
            payload = {k: v for k, v in snapshot.items() if k != 'snapshot_digest'}
            snapshot_ok = bool(digest) and sha256_hex(payload) == digest
            if not snapshot_ok:
                reasons.append('snapshot_digest_mismatch')
        return {
            'unit_id': row['id'], 'cycle_no': row['cycle_no'],
            'required_retests': policy.get('required_retests'),
            'qualifying_pairs': len(qualifying), 'unique_pairs': len(qualifying),
            'candidates': qualifying, 'evidence_integrity_ok': not any(
                r.startswith('evidence_') for r in reasons),
            'snapshot_digest_ok': snapshot_ok, 'reason_codes': reasons,
        }

    # -------------------------------------------------- acceptance evaluation

    def evaluate_acceptance(self, conn, row, acceptance) -> dict:
        """Hard guards for active->completed (V9 §26). D-01=B alternative branch
        and D-02=A guard are NOT implemented (decisions pending)."""
        from workbench.optimization_models import AcceptanceResultIn
        if not isinstance(acceptance, AcceptanceResultIn):
            raise OptimizationError('验收材料类型错误', 'api_contract')
        policy = row['acceptance_policy_json'] or {}
        criteria = row['success_criteria_json'] or []
        targets = row['metric_targets_json'] or []
        reasons: list[str] = []
        eligibility = self.retest_eligibility(conn, row)
        reasons.extend(eligibility['reason_codes'])
        qualifying = eligibility['candidates']

        # Guard 7 (part): retest count
        if len(qualifying) < (policy.get('required_retests') or 1):
            reasons.append('retest_insufficient')

        # metric computation context
        baseline_by_question = {}
        for q in (row['baseline_snapshot_json'] or {}).get('questions', []):
            baseline_by_question[(q['question_id'], q['question_version'])] = q

        def metric_items(target: dict):
            matched = []
            for candidate in qualifying:
                if target.get('platform') and candidate['platform'] != target['platform']:
                    continue
                if target.get('channel') and candidate['channel'] != target['channel']:
                    continue
                matched.append(candidate)
            return matched

        def baseline_value(target: dict):
            if target.get('metric') == 'exposure_label':
                return None
            values, mentioned = [], []
            for q in baseline_by_question.values():
                for item in q.get('items', []):
                    if target.get('platform') and item['platform'] != target['platform']:
                        continue
                    if target.get('channel') and item['channel'] != target['channel']:
                        continue
                    if target['metric'] == 'score':
                        if not isinstance(item.get('score'), (int, float)):
                            raise OptimizationError('基线 score 缺失，无法计算', 'evidence_missing')
                        values.append(item['score'])
                    else:
                        mentioned.append(bool(item.get('mentioned')))
            if target['metric'] == 'score':
                if not values:
                    raise OptimizationError('基线无命中样本', 'evidence_missing')
                return sum(values) / len(values)
            if not mentioned:
                raise OptimizationError('基线无命中样本', 'evidence_missing')
            return sum(mentioned) / len(mentioned)

        outcomes: list[dict] = []
        waiver_count = 0
        reviews_by_criterion = {r.criterion_id: r for r in acceptance.criterion_reviews}

        def target_matches(target: dict, criterion: dict) -> bool:
            if target.get('metric') != criterion.get('metric'):
                return False
            if criterion.get('platform') and target.get('platform') != criterion['platform']:
                return False
            return not (
                criterion.get('channel')
                and (target.get('channel') or None) != criterion['channel']
            )

        for criterion in criteria:
            cid = criterion.get('criterion_id')
            kind = criterion.get('kind')
            review = reviews_by_criterion.get(cid)
            if kind == 'qualitative':
                if not criterion.get('required'):
                    outcome = 'passed' if review and review.outcome == 'approved' else 'not_applicable'
                elif review is None:
                    outcome = 'not_applicable'
                    reasons.append('review_required')
                elif review.outcome == 'approved':
                    outcome = 'passed'
                else:
                    outcome = 'failed'
                    reasons.append('review_rejected')
                outcomes.append({'criterion_id': cid, 'kind': kind, 'required': bool(criterion.get('required', True)),
                                 'outcome': outcome, 'observed_value': None, 'evidence_ref': None,
                                 'review': review.model_dump() if review else None})
                continue
            # metric criterion: find matching MetricTarget by metric; a criterion
            # without platform/channel matches any target of the same metric,
            # preferring the most specific target.
            candidates = [t for t in targets if target_matches(t, criterion)]
            target = (next((t for t in candidates if t.get('platform') and t.get('channel')), None)
                      or next((t for t in candidates if t.get('platform')), None)
                      or (candidates[0] if candidates else None))
            if target is None:
                outcome = 'not_applicable'
                observed = None
                reasons.append('criterion_target_missing')
            else:
                items = metric_items(target)
                minimum = (policy.get('required_retests') or 1)
                if len(items) < minimum and target.get('metric') != 'exposure_label':
                    reasons.append('sample_size_insufficient')
                    outcome, observed = 'failed', None
                elif target['metric'] == 'exposure_label':
                    denominator = len(items)
                    if denominator < minimum:
                        reasons.append('sample_size_insufficient')
                        outcome, observed = 'failed', None
                    else:
                        labels = set(target.get('target_labels') or [])
                        hits = sum(1 for i in items if i['exposure'] in labels)
                        observed = hits / denominator
                        ok = target.get('comparison') == 'share_gte' and \
                            0 < (target.get('target_value') or 0) <= 1 and observed >= target['target_value']
                        outcome = 'passed' if ok else 'failed'
                        if not ok:
                            reasons.append('metric_not_met')
                else:
                    if any(i.get('score') is None for i in items):
                        reasons.append('evidence_missing')
                        outcome, observed = 'failed', None
                    else:
                        if target['metric'] == 'score':
                            observed = sum(i['score'] for i in items) / len(items)
                        else:
                            observed = sum(1 for i in items if i['mentioned']) / len(items)
                        base = baseline_value(target)
                        comparison = target.get('comparison')
                        if comparison == 'gte':
                            ok = observed >= target['target_value']
                        elif comparison == 'lte':
                            ok = observed <= target['target_value']
                        elif comparison == 'change_gte':
                            ok = (observed - base) >= target['target_value']
                        elif comparison == 'change_lte':
                            ok = (observed - base) <= target['target_value']
                        else:
                            reasons.append('metric_value_invalid')
                            ok = False
                        outcome = 'passed' if ok else 'failed'
                        if not ok:
                            reasons.append('metric_not_met')
            outcomes.append({'criterion_id': cid, 'kind': kind,
                             'required': bool(criterion.get('required', True)),
                             'outcome': outcome, 'observed_value': observed,
                             'evidence_ref': None,
                             'review': review.model_dump() if review else None})

        # waiver + manual review guards. A waiver is an *approved review on a
        # criterion that actually failed*; approving a criterion that passed, or
        # a review on an optional qualitative criterion, is not a waiver.
        waived = [o for o in outcomes if o['review'] and o['review'].get('outcome') == 'approved'
                  and o['outcome'] == 'failed']
        waiver_count = len(waived)
        if waiver_count > (policy.get('max_waivers') or 0):
            reasons.append('waiver_limit_exceeded')
        for w in waived:
            if not w['review'] or not w['review'].get('reviewer_label') or not w['review'].get('reviewed_at'):
                reasons.append('waiver_review_required')
        if any(o['review'] and o['review'].get('outcome') == 'rejected' for o in outcomes):
            reasons.append('review_rejected')
        required_failed = [o for o in outcomes if o['required'] and o['outcome'] == 'failed'
                           and o['criterion_id'] not in {w['criterion_id'] for w in waived}]
        if required_failed:
            reasons.append('criterion_failed')
        required_unreviewed = [o for o in outcomes if o['required'] and o['kind'] == 'qualitative'
                               and o['outcome'] == 'not_applicable']
        if required_unreviewed:
            reasons.append('review_required')
        if policy.get('manual_review_required'):
            mr = acceptance.manual_review
            if mr is None or mr.outcome != 'approved':
                reasons.append('review_required')
        if policy.get('require_quality_statement') and not (acceptance.data_quality_statement or '').strip():
            reasons.append('acceptance_incomplete')
        if not (acceptance.reason or '').strip():
            reasons.append('acceptance_incomplete')

        # execution artifact guard (V9 §26 guard 8)
        execution = conn.execute(
            'SELECT COUNT(*) AS n FROM executions e JOIN task_optimization_unit_links l'
            ' ON l.task_id = e.task_id WHERE l.optimization_unit_id=?'
            ' AND (e.artifact_path IS NOT NULL OR e.published_url IS NOT NULL)',
            (row['id'],)).fetchone()
        if not execution['n']:
            reasons.append('acceptance_incomplete')

        overall = 'passed' if not [r for r in reasons if r not in ('open_high_priority_tasks',)] else 'failed'
        return {
            'evaluated_at': _now(), 'evaluated_by_label': acceptance.actor_label,
            'required_retests': policy.get('required_retests'),
            'total_unique_pairs': len(qualifying), 'waived_count': waiver_count,
            'criteria': outcomes, 'overall': overall,
            'reason_codes': sorted(set(reasons)),
            'manual_review': acceptance.manual_review.model_dump() if acceptance.manual_review else None,
            'data_quality_statement': acceptance.data_quality_statement,
            'close_reason': acceptance.reason,
        }

    # -------------------------------------------------- question review

    def review_question(self, unit_id: str, question_id: str, payload) -> dict:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != payload.expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if row['status'] in TERMINAL_LINK_STATUSES:
                raise OptimizationError('终态 Unit 的题目映射只读', 'state_transition_invalid')
            mapping = conn.execute('SELECT * FROM optimization_unit_questions WHERE'
                                   ' optimization_unit_id=? AND question_id=?',
                                   (unit_id, question_id)).fetchone()
            if mapping is None:
                raise UnitNotFound(question_id)
            if mapping['mapping_status'] != 'needs_review':
                raise OptimizationError('映射不处于 needs_review 状态', 'field_invalid')
            current = conn.execute('SELECT version FROM questions WHERE id=?', (question_id,)).fetchone()
            if current is None or current['version'] != payload.question_version:
                raise OptimizationError('复核版本不是当前最新版本', 'question_version_stale')
            exists = conn.execute('SELECT 1 FROM question_versions WHERE question_id=? AND version=?',
                                  (question_id, payload.question_version)).fetchone()
            if not exists:
                raise OptimizationError('复核版本不存在', 'question_version_stale')
            if payload.question_version < mapping['question_version']:
                raise OptimizationError('复核版本不能回退', 'question_version_stale')
            before = self._snapshot_twelve(row)
            conn.execute('UPDATE optimization_unit_questions SET question_version=?,'
                         ' mapping_status=\'active\', review_required_at=NULL, updated_at=?'
                         ' WHERE optimization_unit_id=? AND question_id=?',
                         (payload.question_version, _now(), unit_id, question_id))
            conn.execute('UPDATE optimization_units SET row_version=row_version+1, updated_at=?'
                         ' WHERE id=?', (_now(), unit_id))
            fresh = self.get_unit_row(conn, unit_id)
            after = self._snapshot_twelve(fresh)
            after['reviewed_question'] = {'question_id': question_id,
                                          'question_version': payload.question_version}
            self._event(conn, new_id('evt_'), fresh, 'questions_changed', payload.actor_label,
                        None, before, after)
            return self.detail(conn, unit_id)

    # -------------------------------------------------- intent / task links

    def link_intent(self, unit_id: str, payload) -> dict:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != payload.expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if row['status'] in TERMINAL_LINK_STATUSES:
                raise OptimizationError('终态 Unit 不能新增关联', 'state_transition_invalid')
            if payload.relation_type not in RELATION_TYPES:
                raise OptimizationError('relation_type 不合法', 'field_invalid')
            if not payload.actor_label.strip():
                raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
            parent = conn.execute('SELECT brand_id,status FROM user_intents WHERE id=?',
                                  (payload.intent_id,)).fetchone()
            if not parent or parent['brand_id'] != row['brand_id']:
                raise OptimizationError('Intent 不存在或跨品牌', 'identity_mismatch')
            if parent['status'] != 'active':
                raise OptimizationError('Intent 不处于 active 状态，不能关联', 'intent_not_linkable')
            exists = conn.execute('SELECT 1 FROM optimization_unit_intents WHERE'
                                  ' optimization_unit_id=? AND intent_id=?',
                                  (unit_id, payload.intent_id)).fetchone()
            if exists:
                raise ConflictError('关联已存在')
            before = self._snapshot_twelve(row)
            conn.execute('INSERT INTO optimization_unit_intents (brand_id, optimization_unit_id,'
                         ' intent_id, relation_type, created_at) VALUES (?,?,?,?,?)',
                         (row['brand_id'], unit_id, payload.intent_id, payload.relation_type, _now()))
            conn.execute('UPDATE optimization_units SET row_version=row_version+1, updated_at=?'
                         ' WHERE id=?', (_now(), unit_id))
            fresh = self.get_unit_row(conn, unit_id)
            after = self._snapshot_twelve(fresh)
            after['intent_ids'] = [r['intent_id'] for r in conn.execute(
                'SELECT intent_id FROM optimization_unit_intents WHERE optimization_unit_id=?',
                (unit_id,)).fetchall()]
            self._event(conn, new_id('evt_'), fresh, 'intents_changed', payload.actor_label,
                        None, before, after)
            return self.detail(conn, unit_id)

    def unlink_intent(self, unit_id: str, intent_id: str, expected_version: int, actor_label: str) -> None:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if row['status'] in TERMINAL_LINK_STATUSES:
                raise OptimizationError('终态 Unit 的关联不可解除', 'state_transition_invalid')
            if not actor_label.strip():
                raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
            exists = conn.execute('SELECT 1 FROM optimization_unit_intents WHERE'
                                  ' optimization_unit_id=? AND intent_id=?', (unit_id, intent_id)).fetchone()
            if not exists:
                raise UnitNotFound(intent_id)
            before = self._snapshot_twelve(row)
            conn.execute('DELETE FROM optimization_unit_intents WHERE optimization_unit_id=? AND intent_id=?',
                         (unit_id, intent_id))
            conn.execute('UPDATE optimization_units SET row_version=row_version+1, updated_at=?'
                         ' WHERE id=?', (_now(), unit_id))
            fresh = self.get_unit_row(conn, unit_id)
            after = self._snapshot_twelve(fresh)
            after['intent_ids'] = [r['intent_id'] for r in conn.execute(
                'SELECT intent_id FROM optimization_unit_intents WHERE optimization_unit_id=?',
                (unit_id,)).fetchall()]
            self._event(conn, new_id('evt_'), fresh, 'intents_changed', actor_label, None, before, after)

    def link_task_in_transaction(
        self, conn, unit_id: str, task_id: str, relation_type: str,
        actor_label: str, expected_version: int | None = None,
    ) -> dict:
        """Link a task using the caller's transaction and connection.

        Opportunity adoption uses this to commit the Task, its source snapshot,
        and the Unit association as one SQLite write. The normal Stage D route
        uses the same validation and event-writing path in its own transaction.
        """
        row = _row_to_unit(self.get_unit_row(conn, unit_id))
        if expected_version is not None and row['row_version'] != expected_version:
            raise ConflictError('版本冲突，请刷新后重试')
        if row['status'] in TERMINAL_LINK_STATUSES:
            raise OptimizationError('终态 Unit 不能新增关联', 'state_transition_invalid')
        if relation_type not in RELATION_TYPES:
            raise OptimizationError('relation_type 不合法', 'field_invalid')
        if not actor_label.strip():
            raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
        task = conn.execute('SELECT brand_id,is_mock FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not task or task['brand_id'] != row['brand_id']:
            raise OptimizationError('Task 不存在或跨品牌', 'identity_mismatch')
        if bool(task['is_mock']) != bool(row['is_mock']):
            raise OptimizationError('Task 与 Unit 的 is_mock 不一致', 'identity_mismatch')
        exists = conn.execute('SELECT 1 FROM task_optimization_unit_links WHERE task_id=?'
                              ' AND optimization_unit_id=?', (task_id, unit_id)).fetchone()
        if exists:
            raise ConflictError('关联已存在')
        before = self._snapshot_twelve(row)
        conn.execute('INSERT INTO task_optimization_unit_links (brand_id, task_id,'
                     ' optimization_unit_id, relation_type, created_at) VALUES (?,?,?,?,?)',
                     (row['brand_id'], task_id, unit_id, relation_type, _now()))
        conn.execute('UPDATE optimization_units SET row_version=row_version+1, updated_at=?'
                     ' WHERE id=?', (_now(), unit_id))
        fresh = self.get_unit_row(conn, unit_id)
        after = self._snapshot_twelve(fresh)
        after['linked_task_ids'] = [r['task_id'] for r in conn.execute(
            'SELECT task_id FROM task_optimization_unit_links WHERE optimization_unit_id=?',
            (unit_id,)).fetchall()]
        self._event(conn, new_id('evt_'), fresh, 'tasks_linked', actor_label, None, before, after)
        return self.detail(conn, unit_id)

    def link_task(self, unit_id: str, payload) -> dict:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            return self.link_task_in_transaction(
                conn, unit_id, payload.task_id, payload.relation_type,
                payload.actor_label, payload.expected_version,
            )

    def unlink_task(self, unit_id: str, task_id: str, expected_version: int, actor_label: str) -> None:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = _row_to_unit(self.get_unit_row(conn, unit_id))
            if row['row_version'] != expected_version:
                raise ConflictError('版本冲突，请刷新后重试')
            if row['status'] in TERMINAL_LINK_STATUSES:
                raise OptimizationError('终态 Unit 的关联不可解除', 'state_transition_invalid')
            if not actor_label.strip():
                raise OptimizationError('actor_label 不能为空', 'actor_label_missing')
            exists = conn.execute('SELECT 1 FROM task_optimization_unit_links WHERE task_id=?'
                                  ' AND optimization_unit_id=?', (task_id, unit_id)).fetchone()
            if not exists:
                raise UnitNotFound(task_id)
            before = self._snapshot_twelve(row)
            conn.execute('DELETE FROM task_optimization_unit_links WHERE task_id=? AND optimization_unit_id=?',
                         (task_id, unit_id))
            conn.execute('UPDATE optimization_units SET row_version=row_version+1, updated_at=?'
                         ' WHERE id=?', (_now(), unit_id))
            fresh = self.get_unit_row(conn, unit_id)
            after = self._snapshot_twelve(fresh)
            after['linked_task_ids'] = [r['task_id'] for r in conn.execute(
                'SELECT task_id FROM task_optimization_unit_links WHERE optimization_unit_id=?',
                (unit_id,)).fetchall()]
            self._event(conn, new_id('evt_'), fresh, 'tasks_unlinked', actor_label, None, before, after)

    # -------------------------------------------------- timeline & detail

    def timeline(self, unit_id: str, brand_id: str | None = None, limit: int = 100,
                 before_seq: int | None = None) -> dict:
        with self.store.read_connection() as conn:
            self.get_unit_row(conn, unit_id, brand_id)
            sql = 'SELECT * FROM optimization_unit_events WHERE optimization_unit_id=?'
            params: list = [unit_id]
            if before_seq is not None:
                sql += ' AND seq<?'
                params.append(before_seq)
            sql += ' ORDER BY seq DESC LIMIT ?'
            params.append(limit)
            events = []
            for r in conn.execute(sql, params):
                events.append({
                    'id': r['id'], 'seq': r['seq'], 'event_type': r['event_type'],
                    'from_status': r['from_status'], 'to_status': r['to_status'],
                    'actor_label': r['actor_label'], 'reason': r['reason'],
                    'before_snapshot': json.loads(r['before_snapshot_json']),
                    'after_snapshot': json.loads(r['after_snapshot_json']),
                    'baseline_snapshot': json.loads(r['baseline_snapshot_json'])
                    if r['baseline_snapshot_json'] else None,
                    'cycle_no': r['cycle_no'], 'created_at': r['created_at'],
                })
            return {'unit_id': unit_id, 'events': events}

    def detail(self, conn, unit_id: str, brand_id: str | None = None) -> dict:
        row = self.get_unit_row(conn, unit_id, brand_id)
        unit = _row_to_unit(row)
        intents = [r['intent_id'] for r in conn.execute(
            'SELECT intent_id FROM optimization_unit_intents WHERE optimization_unit_id=? ORDER BY intent_id',
            (unit_id,)).fetchall()]
        questions = [dict(r) for r in conn.execute(
            'SELECT question_id, question_version, scope_role, is_required, mapping_status,'
            ' review_required_at FROM optimization_unit_questions WHERE optimization_unit_id=?'
            ' ORDER BY question_id, scope_role', (unit_id,)).fetchall()]
        for q in questions:
            q['is_required'] = bool(q['is_required'])
        tasks = [r['task_id'] for r in conn.execute(
            'SELECT task_id FROM task_optimization_unit_links WHERE optimization_unit_id=?'
            ' ORDER BY task_id', (unit_id,)).fetchall()]
        status = unit['status']
        if status == 'draft':
            eligibility = None
        else:
            eligibility = self.retest_eligibility(conn, row)
        coverage = {
            'total_questions': len(questions),
            'needs_review_count': sum(1 for q in questions if q['mapping_status'] == 'needs_review'),
            'stale_question_ids': [q['question_id'] for q in questions if q['mapping_status'] == 'needs_review'],
        }
        snapshot = unit.get('baseline_snapshot_json')
        return {
            'id': unit['id'], 'brand_id': unit['brand_id'], 'code': unit['code'],
            'title': unit['name'], 'objective': unit['objective'],
            'business_context': unit['business_context'], 'status': status,
            'priority': unit['priority'], 'cycle_no': unit['cycle_no'],
            'cycle_started_at': unit['cycle_started_at'], 'owner_label': unit['owner_label'],
            'last_reviewed_at': unit['last_reviewed_at'], 'is_mock': unit['is_mock'],
            'scope': unit['scope_json'], 'success_criteria': unit['success_criteria_json'] or [],
            'metric_targets': unit['metric_targets_json'],
            'acceptance_policy': unit['acceptance_policy_json'],
            'baseline_snapshot': snapshot,
            'baseline_batch_id': (snapshot or {}).get('batch_id'),
            'intent_ids': intents, 'question_scope': questions, 'linked_task_ids': tasks,
            'coverage': coverage, 'eligibility': eligibility,
            'row_version': unit['row_version'], 'created_at': unit['created_at'],
            'updated_at': unit['updated_at'], 'archived_at': unit['archived_at'],
        }

    def list_units(self, brand_id: str | None = None, status: str | None = None,
                   limit: int = 50, offset: int = 0) -> dict:
        with self.store.read_connection() as conn:
            clauses, params = [], []
            # Environment isolation: a service bound to this database only ever
            # lists rows that carry the database's own identity.
            clauses.append('is_mock=?')
            params.append(self.workspace_is_mock(conn))
            if brand_id:
                self.store.validate_brand(brand_id)
                clauses.append('brand_id=?')
                params.append(brand_id)
            if status:
                if status not in UNIT_STATUSES:
                    raise OptimizationError('未知状态筛选', 'field_invalid')
                clauses.append('status=?')
                params.append(status)
            where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
            total = conn.execute('SELECT COUNT(*) AS n FROM optimization_units' + where, params).fetchone()['n']
            rows = conn.execute('SELECT * FROM optimization_units' + where +
                                ' ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?',
                                [*params, limit, offset]).fetchall()
            items = [{
                'id': r['id'], 'brand_id': r['brand_id'], 'code': r['code'], 'title': r['name'],
                'status': r['status'], 'priority': r['priority'], 'cycle_no': r['cycle_no'],
                'is_mock': bool(r['is_mock']), 'row_version': r['row_version'],
                'created_at': r['created_at'], 'updated_at': r['updated_at'],
            } for r in rows]
            return {'items': items, 'total': total, 'limit': limit, 'offset': offset}
