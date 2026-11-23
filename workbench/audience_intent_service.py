"""Stage C business guards and API<->DB field mapping.

Transaction ownership sits here: every mutation runs inside one
``BEGIN IMMEDIATE`` transaction so optimistic locking, brand-scope checks and
mapping writes are atomic. The repository only maps SQL; all rules live here.

Field names follow the 06 API contract (``definition``, ``scenarios``,
``role``, ``version``). Database columns follow the 04 model (``description``,
``scenarios_json``, ``relation_type``, ``row_version``). The translation is
explicit and happens only at this boundary, so no existing API changes.

PATCH is a *partial* update: only keys explicitly present in the payload may be
written. Create-DTO defaults must never leak into an update, and unknown keys
(including the immutable ``code``) are rejected rather than silently ignored.
"""
from __future__ import annotations

import json
import sqlite3

from workbench import audience_intent_repository as repo
from workbench.store import ConflictError, dumps, new_id, now

AUDIENCE_SOURCE_KINDS = frozenset({'interview', 'analytics', 'business_hypothesis', 'other'})
VERIFIED_SOURCES = frozenset({'interview', 'analytics'})
AUDIENCE_STATUSES = frozenset({'draft', 'active', 'archived'})
INTENT_STATUSES = frozenset({'draft', 'active', 'paused', 'archived'})
MAPPING_ROLES = frozenset({'primary', 'supporting', 'exploratory'})

# Explicit PATCH whitelists. ``code`` is deliberately absent: it is immutable.
# Anything outside these sets is an error, so an accepted field is never ignored.
AUDIENCE_PATCH_KEYS = frozenset({
    'brand_id', 'name', 'definition', 'scenarios', 'needs', 'pain_points',
    'decision_factors', 'evidence_summary', 'source_kind', 'source_note',
    'evidence_status', 'status', 'expected_version',
})
INTENT_PATCH_KEYS = frozenset({
    'brand_id', 'name', 'user_job', 'situation', 'desired_outcome',
    'audience_ids', 'category', 'description', 'context', 'success_criteria',
    'priority', 'source_type', 'source_snapshot', 'status', 'expected_version',
})

_AUDIENCE_COLUMNS = {
    'name': 'name', 'definition': 'description',
    'scenarios': 'scenarios_json', 'needs': 'needs_json',
    'pain_points': 'pain_points_json', 'decision_factors': 'decision_factors_json',
    'evidence_summary': 'evidence_summary_json',
    'source_kind': 'source_kind', 'source_note': 'source_note',
    'evidence_status': 'evidence_status', 'status': 'status',
}
_INTENT_COLUMNS = {
    'name': 'name', 'user_job': 'user_job', 'situation': 'situation',
    'desired_outcome': 'desired_outcome', 'category': 'category',
    'description': 'description', 'context': 'context_json',
    'success_criteria': 'success_criteria_json', 'priority': 'priority',
    'source_type': 'source_type', 'source_snapshot': 'source_snapshot_json',
    'status': 'status',
}
_AUDIENCE_JSON_LISTS = frozenset({'scenarios', 'needs', 'pain_points', 'decision_factors'})
_AUDIENCE_JSON_OBJECTS = frozenset({'evidence_summary'})
_INTENT_JSON_OBJECTS = frozenset({'context', 'success_criteria', 'source_snapshot'})
_AUDIENCE_COLLECTION_KEYS = frozenset({
    'scenarios', 'needs', 'pain_points', 'decision_factors', 'evidence_summary',
})
_INTENT_COLLECTION_KEYS = frozenset({
    'audience_ids', 'context', 'success_criteria', 'source_snapshot',
})
_EVIDENCE_KEYS = frozenset({'source_kind', 'evidence_status', 'source_note'})


class RecordNotFound(Exception):
    """Raised for a missing Stage C entity; the API maps it to HTTP 404."""


def _loads(value, fallback):
    if value is None or value == '':
        return fallback
    if isinstance(value, (list, dict)):
        return value
    return json.loads(value)


def _require_text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key} 不能为空')
    return value.strip()


def _optional_text(payload: dict, key: str, default: str = '') -> str:
    value = payload.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f'{key} 必须是字符串')  # noqa: TRY004 - ValueError maps to HTTP 422
    return value.strip() or default


def _priority(value) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 5:
        raise ValueError('priority 必须是 1 到 5 的整数')
    return value


def _reject_unknown_keys(payload: dict, allowed: frozenset[str]) -> None:
    unknown = set(payload) - allowed
    if not unknown:
        return
    if 'code' in unknown:
        raise ValueError('code 为不可变字段，不允许修改')
    raise ValueError('不支持的更新字段：' + '、'.join(sorted(unknown)))


def _reject_null_collections(payload: dict, keys: frozenset[str]) -> None:
    """Defence in depth for callers that bypass the PATCH DTO.

    ``None`` for a collection is never a legitimate "clear": the contract uses
    an explicit empty array/object for that. Reject it before any ``or []``
    coercion could silently turn it into a data-erasing empty value.
    """
    invalid = sorted(key for key in keys if key in payload and payload[key] is None)
    if invalid:
        raise ValueError(
            '以下字段不接受显式 null（省略表示保留原值，传空数组/对象表示清空）：'
            + '、'.join(invalid)
        )


def _check_evidence(payload: dict) -> tuple[str, str]:
    """Return (source_kind, evidence_status); never let a hypothesis look verified."""
    source_kind = payload.get('source_kind')
    if source_kind not in AUDIENCE_SOURCE_KINDS:
        raise ValueError('source_kind 必须是 interview / analytics / business_hypothesis / other')
    requested = payload.get('evidence_status', 'hypothesis')
    if requested not in ('hypothesis', 'verified'):
        raise ValueError('evidence_status 必须是 hypothesis 或 verified')
    note = payload.get('source_note')
    if requested == 'verified':
        if source_kind not in VERIFIED_SOURCES:
            raise ValueError('业务假设或 other 来源不能标记为已验证用户事实')
        if not isinstance(note, str) or not note.strip():
            raise ValueError('标记为已验证时必须提供 source_note 证据说明')
    return source_kind, requested


class AudienceIntentService:
    def __init__(self, store):
        self.store = store

    # ---------------------------------------------------------------- helpers
    def _brand(self, brand_id: str) -> str:
        self.store.validate_brand(brand_id)
        return brand_id

    @staticmethod
    def _offset(cursor: str | None) -> int:
        if cursor in (None, ''):
            return 0
        try:
            value = int(cursor)
        except (TypeError, ValueError) as exc:
            raise ValueError('cursor 必须是非负整数字符串') from exc
        if value < 0:
            raise ValueError('cursor 必须是非负整数字符串')
        return value

    @staticmethod
    def _limit(limit: int) -> int:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError('limit 必须是 1 到 200 之间的整数')
        return limit

    @staticmethod
    def _now() -> str:
        return now()

    @staticmethod
    def _audience_state(row: dict) -> dict:
        """API-shaped view of a stored row, used to validate a merged PATCH."""
        return {
            'name': row['name'], 'definition': row['description'],
            'scenarios': _loads(row['scenarios_json'], []),
            'needs': _loads(row['needs_json'], []),
            'pain_points': _loads(row['pain_points_json'], []),
            'decision_factors': _loads(row['decision_factors_json'], []),
            'evidence_summary': _loads(row['evidence_summary_json'], {}),
            'source_kind': row['source_kind'], 'source_note': row['source_note'],
            'evidence_status': row['evidence_status'], 'status': row['status'],
        }

    @staticmethod
    def _intent_state(row: dict) -> dict:
        return {
            'name': row['name'], 'user_job': row['user_job'],
            'situation': row['situation'], 'desired_outcome': row['desired_outcome'],
            'category': row['category'], 'description': row['description'],
            'context': _loads(row['context_json'], {}),
            'success_criteria': _loads(row['success_criteria_json'], {}),
            'priority': row['priority'], 'source_type': row['source_type'],
            'source_snapshot': _loads(row['source_snapshot_json'], {}),
            'status': row['status'],
        }

    def _scoped_brand(self, payload: dict, current: dict) -> str:
        """brand_id is an optional scope assertion; it can never be transferred."""
        if 'brand_id' not in payload:
            return current['brand_id']
        brand_id = payload['brand_id']
        # An explicitly submitted null is not silently treated as "omitted".
        if brand_id is None:
            raise ValueError('brand_id 不能为空；省略该字段表示保持原品牌')
        self._brand(brand_id)
        if brand_id != current['brand_id']:
            raise ValueError('不能更换所属品牌')
        return brand_id

    # --------------------------------------------------------------- audience
    @staticmethod
    def _audience_dto(row: dict) -> dict:
        return {
            'id': row['id'],
            'brand_id': row['brand_id'],
            'code': row['code'],
            'name': row['name'],
            'definition': row['description'],
            'scenarios': _loads(row['scenarios_json'], []),
            'needs': _loads(row['needs_json'], []),
            'pain_points': _loads(row['pain_points_json'], []),
            'decision_factors': _loads(row['decision_factors_json'], []),
            'evidence_summary': _loads(row['evidence_summary_json'], {}),
            'source_kind': row['source_kind'],
            'source_note': row['source_note'],
            'evidence_status': row['evidence_status'],
            'is_verified': row['evidence_status'] == 'verified',
            'status': row['status'],
            'version': row['row_version'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'archived_at': row['archived_at'],
        }

    def create_audience(self, payload: dict) -> dict:
        _reject_null_collections(payload, _AUDIENCE_COLLECTION_KEYS)
        brand_id = self._brand(payload['brand_id'])
        source_kind, evidence_status = _check_evidence(payload)
        name = _require_text(payload, 'name')
        definition = _require_text(payload, 'definition')
        status = payload.get('status', 'draft')
        if status not in AUDIENCE_STATUSES or status == 'archived':
            raise ValueError('创建时 status 只能是 draft 或 active')
        code = _optional_text(payload, 'code', new_id('aud_'))
        timestamp = self._now()
        obj = {
            'id': new_id('aud_'),
            'brand_id': brand_id,
            'code': code,
            'name': name,
            'description': definition,
            'scenarios_json': dumps(payload.get('scenarios') or []),
            'needs_json': dumps(payload.get('needs') or []),
            'pain_points_json': dumps(payload.get('pain_points') or []),
            'decision_factors_json': dumps(payload.get('decision_factors') or []),
            'evidence_summary_json': dumps(payload.get('evidence_summary') or {}),
            'source_kind': source_kind,
            'source_note': payload.get('source_note'),
            'evidence_status': evidence_status,
            'status': status,
            'created_at': timestamp,
            'updated_at': timestamp,
            'archived_at': None,
            'row_version': 1,
        }
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                row = repo.insert_audience(conn, obj)
        except sqlite3.IntegrityError as exc:
            raise ConflictError('客群编码已存在或来源/证据状态违反约束') from exc
        return self._audience_dto(row)

    def get_audience(self, audience_id: str) -> dict:
        with self.store.connect() as conn:
            row = repo.fetch_one(conn, repo.AUDIENCE_TABLE, audience_id)
        if row is None:
            raise RecordNotFound('未找到目标客群')
        return self._audience_dto(row)

    def list_audiences(self, *, brand_id=None, limit=50, cursor=None, include_archived=False) -> dict:
        offset = self._offset(cursor)
        limit = self._limit(limit)
        if brand_id is not None:
            self._brand(brand_id)
        with self.store.connect() as conn:
            rows = repo.list_rows(conn, repo.AUDIENCE_TABLE, brand_id=brand_id,
                                  include_archived=include_archived, limit=limit, offset=offset)
            total = repo.count_rows(conn, repo.AUDIENCE_TABLE, brand_id=brand_id,
                                    include_archived=include_archived)
        items = [self._audience_dto(row) for row in rows]
        next_cursor = str(offset + limit) if len(rows) == limit and offset + limit < total else None
        return {'items': items, 'next_cursor': next_cursor, 'total': total}

    def update_audience(self, audience_id: str, payload: dict) -> dict:
        """Partial PATCH: only explicitly submitted keys are written."""
        _reject_unknown_keys(payload, AUDIENCE_PATCH_KEYS)
        _reject_null_collections(payload, _AUDIENCE_COLLECTION_KEYS)
        expected = payload['expected_version']
        timestamp = self._now()
        submitted = {key: value for key, value in payload.items() if key in _AUDIENCE_COLUMNS}
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                current = repo.fetch_one(conn, repo.AUDIENCE_TABLE, audience_id)
                if current is None:
                    raise RecordNotFound('未找到目标客群')
                if current['status'] == 'archived':
                    raise ValueError('已归档客群不可再编辑')
                self._scoped_brand(payload, current)
                if not submitted:
                    # Only expected_version / brand_id was sent. Refuse instead
                    # of consuming an optimistic-lock version for a no-op.
                    raise ValueError('PATCH 未提交任何待更新字段')

                # Validate the merged state, but only write submitted columns.
                merged = self._audience_state(current)
                merged.update(submitted)
                source_kind, evidence_status = _check_evidence(merged)
                _require_text(merged, 'name')
                _require_text(merged, 'definition')
                status = merged['status']
                if status not in AUDIENCE_STATUSES:
                    raise ValueError('status 只能是 draft / active / archived')

                fields = {}
                for key, value in submitted.items():
                    column = _AUDIENCE_COLUMNS[key]
                    if key in _AUDIENCE_JSON_LISTS:
                        fields[column] = dumps(value or [])
                    elif key in _AUDIENCE_JSON_OBJECTS:
                        fields[column] = dumps(value or {})
                    else:
                        fields[column] = value
                # The three evidence columns form one invariant; if any of them
                # is touched, persist the validated triple together.
                if _EVIDENCE_KEYS & set(submitted):
                    fields['source_kind'] = source_kind
                    fields['evidence_status'] = evidence_status
                    fields['source_note'] = merged['source_note']
                if 'status' in submitted:
                    fields['status'] = status
                    fields['archived_at'] = timestamp if status == 'archived' else None

                result = repo.update_with_version(conn, repo.AUDIENCE_TABLE, audience_id,
                                                 fields, expected, repo.AUDIENCE_COLUMNS)
                if not result['matched']:
                    raise ConflictError('客群版本冲突，请刷新后重试')
                row = result['row']
        except sqlite3.IntegrityError as exc:
            raise ConflictError('来源/证据状态违反约束') from exc
        return self._audience_dto(row)

    # ----------------------------------------------------------------- intent
    @staticmethod
    def _intent_dto(row: dict, audience_ids: list[str], coverage: dict) -> dict:
        return {
            'id': row['id'],
            'brand_id': row['brand_id'],
            'code': row['code'],
            'name': row['name'],
            'category': row['category'],
            'user_job': row['user_job'],
            'situation': row['situation'],
            'desired_outcome': row['desired_outcome'],
            'description': row['description'],
            'context': _loads(row['context_json'], {}),
            'success_criteria': _loads(row['success_criteria_json'], {}),
            'priority': row['priority'],
            'source_type': row['source_type'],
            'source_snapshot': _loads(row['source_snapshot_json'], {}),
            'audience_ids': audience_ids,
            'status': row['status'],
            'version': row['row_version'],
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'archived_at': row['archived_at'],
            'question_coverage': coverage,
        }

    def _coverage(self, conn, intent_id: str) -> dict:
        rows = repo.mappings_for_intent(conn, intent_id)
        items = []
        for row in rows:
            current_version = row.get('current_version')
            behind = current_version is not None and row['question_version'] < current_version
            # One single predicate keeps `stale`, `mapping_status` and the
            # aggregate counters in agreement, including historical versions
            # linked directly at creation time.
            stale = bool(behind or row['mapping_status'] == 'needs_review')
            items.append({
                'question_id': row['question_id'],
                'question_version': row['question_version'],
                'role': row['relation_type'],
                'coverage_note': row['coverage_note'],
                'mapping_status': row['mapping_status'],
                'review_required_at': row['review_required_at'],
                'current_version': current_version,
                'stale': stale,
            })
        return {
            'items': items,
            'total': len(items),
            'needs_review': sum(1 for item in items if item['stale']),
            'stale_count': sum(1 for item in items if item['stale']),
        }

    def _intent_view(self, conn, intent_id: str) -> dict:
        row = repo.fetch_one(conn, repo.INTENT_TABLE, intent_id)
        if row is None:
            raise RecordNotFound('未找到用户意图')
        return self._intent_dto(
            row,
            repo.audience_ids_for_intent(conn, intent_id),
            self._coverage(conn, intent_id),
        )

    def _validate_new_audiences(self, conn, audience_ids: list[str], brand_id: str) -> None:
        for audience_id in audience_ids:
            audience = repo.fetch_one(conn, repo.AUDIENCE_TABLE, audience_id)
            if audience is None:
                raise RecordNotFound(f'未找到目标客群 {audience_id}')
            if audience['brand_id'] != brand_id:
                raise ValueError('意图与目标客群必须属于同一品牌')
            if audience['status'] == 'archived':
                raise ValueError('已归档客群不能作为新关联目标')

    def _sync_links(self, conn, intent_id: str, brand_id: str,
                    desired_ids: list[str]) -> None:
        """Diff-based reconciliation: existing link rows are never rebuilt."""
        desired = list(dict.fromkeys(desired_ids))
        existing = repo.audience_links_for_intent(conn, intent_id)
        existing_ids = {row['audience_id'] for row in existing}
        to_add = [item for item in desired if item not in existing_ids]
        self._validate_new_audiences(conn, to_add, brand_id)
        # Links to archived audiences are historical evidence: keep them even
        # when absent from the requested list. Only explicitly released links
        # to still-live audiences are removed.
        archived_ids = {
            row['audience_id'] for row in existing
            if row['audience_status'] == 'archived'
        }
        to_remove = [
            item for item in existing_ids - set(desired)
            if item not in archived_ids
        ]
        repo.sync_audience_links(conn, intent_id, brand_id, to_add, to_remove)

    def create_intent(self, payload: dict) -> dict:
        _reject_null_collections(payload, _INTENT_COLLECTION_KEYS)
        brand_id = self._brand(payload['brand_id'])
        name = _require_text(payload, 'name')
        user_job = _require_text(payload, 'user_job')
        desired_outcome = _require_text(payload, 'desired_outcome')
        status = payload.get('status', 'draft')
        if status not in INTENT_STATUSES or status == 'archived':
            raise ValueError('创建时 status 只能是 draft / active / paused')
        audience_ids = list(dict.fromkeys(payload.get('audience_ids') or []))
        timestamp = self._now()
        obj = {
            'id': new_id('intent_'),
            'brand_id': brand_id,
            'code': _optional_text(payload, 'code', new_id('intent_')),
            'name': name,
            'category': _optional_text(payload, 'category', 'uncategorized'),
            'description': payload.get('description') or '',
            'user_job': user_job,
            'situation': payload.get('situation'),
            'desired_outcome': desired_outcome,
            'context_json': dumps(payload.get('context') or {}),
            'success_criteria_json': dumps(payload.get('success_criteria') or {}),
            'priority': _priority(payload.get('priority', 3)),
            'status': status,
            'source_type': payload.get('source_type') or 'operator',
            'source_snapshot_json': dumps(payload.get('source_snapshot') or {}),
            'created_at': timestamp,
            'updated_at': timestamp,
            'archived_at': None,
            'row_version': 1,
        }
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                self._validate_new_audiences(conn, audience_ids, brand_id)
                repo.insert_intent(conn, obj)
                repo.sync_audience_links(conn, obj['id'], brand_id, audience_ids, [])
                view = self._intent_view(conn, obj['id'])
        except sqlite3.IntegrityError as exc:
            raise ConflictError('意图编码已存在或关联违反同品牌约束') from exc
        return view

    def get_intent(self, intent_id: str) -> dict:
        with self.store.connect() as conn:
            return self._intent_view(conn, intent_id)

    def list_intents(self, *, brand_id=None, limit=50, cursor=None, include_archived=False) -> dict:
        offset = self._offset(cursor)
        limit = self._limit(limit)
        if brand_id is not None:
            self._brand(brand_id)
        with self.store.connect() as conn:
            rows = repo.list_rows(conn, repo.INTENT_TABLE, brand_id=brand_id,
                                  include_archived=include_archived, limit=limit, offset=offset)
            total = repo.count_rows(conn, repo.INTENT_TABLE, brand_id=brand_id,
                                    include_archived=include_archived)
            items = [self._intent_view(conn, row['id']) for row in rows]
        next_cursor = str(offset + limit) if len(rows) == limit and offset + limit < total else None
        return {'items': items, 'next_cursor': next_cursor, 'total': total}

    def update_intent(self, intent_id: str, payload: dict) -> dict:
        """Partial PATCH: only explicitly submitted keys are written."""
        _reject_unknown_keys(payload, INTENT_PATCH_KEYS)
        _reject_null_collections(payload, _INTENT_COLLECTION_KEYS)
        expected = payload['expected_version']
        timestamp = self._now()
        submitted = {key: value for key, value in payload.items() if key in _INTENT_COLUMNS}
        link_requested = 'audience_ids' in payload
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                current = repo.fetch_one(conn, repo.INTENT_TABLE, intent_id)
                if current is None:
                    raise RecordNotFound('未找到用户意图')
                if current['status'] == 'archived':
                    raise ValueError('已归档意图不可再编辑')
                brand_id = self._scoped_brand(payload, current)
                if not submitted and not link_requested:
                    # Only expected_version / brand_id was sent. Refuse instead
                    # of consuming an optimistic-lock version for a no-op.
                    raise ValueError('PATCH 未提交任何待更新字段')

                merged = self._intent_state(current)
                merged.update(submitted)
                _require_text(merged, 'name')
                _require_text(merged, 'user_job')
                _require_text(merged, 'desired_outcome')
                _priority(merged['priority'])
                status = merged['status']
                if status not in INTENT_STATUSES:
                    raise ValueError('status 只能是 draft / active / paused / archived')
                # Archiving freezes every historical Audience link and Question
                # mapping. A submitted audience_ids is still honoured explicitly:
                # an unchanged list is a no-op, a changed one is rejected (never
                # silently dropped, never allowed to delete history).
                sync_links = link_requested
                if status == 'archived' and link_requested:
                    desired = set(payload['audience_ids'] or [])
                    existing = {
                        row['audience_id']
                        for row in repo.audience_links_for_intent(conn, intent_id)
                    }
                    if desired != existing:
                        raise ValueError('归档操作不能变更 Audience 关联；归档会冻结全部历史关联')
                    sync_links = False

                fields = {}
                for key, value in submitted.items():
                    column = _INTENT_COLUMNS[key]
                    if key in _INTENT_JSON_OBJECTS:
                        fields[column] = dumps(value or {})
                    elif key == 'category':
                        fields[column] = _optional_text(payload, key, 'uncategorized')
                    elif key == 'description':
                        fields[column] = _optional_text(payload, key, '')
                    elif key == 'source_type':
                        fields[column] = _optional_text(payload, key, 'operator')
                    elif key == 'priority':
                        fields[column] = _priority(value)
                    else:
                        fields[column] = value
                if 'status' in submitted:
                    fields['status'] = status
                    fields['archived_at'] = timestamp if status == 'archived' else None

                result = repo.update_with_version(conn, repo.INTENT_TABLE, intent_id,
                                                 fields, expected, repo.INTENT_COLUMNS)
                if not result['matched']:
                    raise ConflictError('意图版本冲突，请刷新后重试')
                if sync_links:
                    self._sync_links(
                        conn, intent_id, brand_id,
                        payload['audience_ids'] or [],
                    )
                view = self._intent_view(conn, intent_id)
        except sqlite3.IntegrityError as exc:
            raise ConflictError('关联违反同品牌约束') from exc
        return view

    # --------------------------------------------------------------- mappings
    def link_question(self, intent_id: str, payload: dict) -> dict:
        question_id = _require_text(payload, 'question_id')
        version = payload['question_version']
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError('question_version 必须是正整数')
        role = payload.get('role')
        if role not in MAPPING_ROLES:
            raise ValueError('role 必须是 primary / supporting / exploratory')
        note = _require_text(payload, 'coverage_note')
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                intent = repo.fetch_one(conn, repo.INTENT_TABLE, intent_id)
                if intent is None:
                    raise RecordNotFound('未找到用户意图')
                if intent['status'] == 'archived':
                    raise ValueError('已归档意图不能新增问题映射')
                if not repo.question_exists_in_brand(conn, question_id, intent['brand_id']):
                    raise ValueError('问题不存在或不属于该意图的品牌')
                if not repo.question_version_exists(conn, question_id, version):
                    raise ValueError('指定的 Question Version 不存在')
                current = repo.current_question_version(conn, question_id)
                stale = current is not None and version < current
                timestamp = self._now()
                obj = {
                    'brand_id': intent['brand_id'],
                    'intent_id': intent_id,
                    'question_id': question_id,
                    'question_version': version,
                    'relation_type': role,
                    'coverage_note': note,
                    # A mapping explicitly bound to a historical version is
                    # born stale; do not wait for another version bump.
                    'mapping_status': 'needs_review' if stale else 'active',
                    'created_at': timestamp,
                    'updated_at': timestamp,
                    'review_required_at': timestamp if stale else None,
                }
                row = repo.insert_mapping(conn, obj)
        except sqlite3.IntegrityError as exc:
            raise ConflictError('该问题已映射到此意图，或违反品牌/版本约束') from exc
        return {
            'intent_id': intent_id,
            'question_id': row['question_id'],
            'question_version': row['question_version'],
            'role': row['relation_type'],
            'coverage_note': row['coverage_note'],
            'mapping_status': row['mapping_status'],
            'review_required_at': row['review_required_at'],
            'stale': stale,
            'current_version': current,
            'created_at': row['created_at'],
        }

    def unlink_question(self, intent_id: str, question_id: str) -> None:
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            intent = repo.fetch_one(conn, repo.INTENT_TABLE, intent_id)
            if intent is None:
                raise RecordNotFound('未找到用户意图')
            if intent['status'] == 'archived':
                raise ValueError('已归档意图不能解除历史问题映射')
            if not repo.delete_mapping(conn, intent_id, question_id):
                raise RecordNotFound('未找到该问题映射')
