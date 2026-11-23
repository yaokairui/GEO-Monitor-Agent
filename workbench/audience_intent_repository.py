"""Stage C SQL mapping layer.

Every function takes an **open connection**: transaction boundaries, optimistic
locking and business guards belong to :mod:`audience_intent_service`. Nothing in
this module opens a database, creates a schema, or starts a transaction.

The four Stage C tables are intentionally absent from ``Store.TABLES``. Going
through this repository (rather than the generic ``store.insert`` /
``store.list`` API) keeps the brand-scope, evidence-status and version guards
from being bypassed.
"""
from __future__ import annotations

import sqlite3

from workbench.store import dumps, now

AUDIENCE_TABLE = 'target_audiences'
INTENT_TABLE = 'user_intents'
LINK_TABLE = 'intent_audience_links'
MAPPING_TABLE = 'user_intent_questions'

_TABLES = {AUDIENCE_TABLE, INTENT_TABLE, LINK_TABLE, MAPPING_TABLE}

# Columns the service is allowed to write. Derived from the 0007 DDL; never
# built from untrusted request keys.
AUDIENCE_COLUMNS = frozenset({
    'id', 'brand_id', 'code', 'name', 'description', 'scenarios_json',
    'needs_json', 'pain_points_json', 'decision_factors_json',
    'evidence_summary_json', 'source_kind', 'source_note', 'evidence_status',
    'status', 'created_at', 'updated_at', 'archived_at', 'row_version',
})
INTENT_COLUMNS = frozenset({
    'id', 'brand_id', 'code', 'name', 'category', 'description', 'user_job',
    'situation', 'desired_outcome', 'context_json', 'success_criteria_json',
    'priority', 'status', 'source_type', 'source_snapshot_json',
    'created_at', 'updated_at', 'archived_at', 'row_version',
})
MAPPING_COLUMNS = frozenset({
    'brand_id', 'intent_id', 'question_id', 'question_version',
    'relation_type', 'coverage_note', 'mapping_status', 'created_at',
    'updated_at', 'review_required_at',
})


def _check(table: str, columns, allowed) -> None:
    if table not in _TABLES:
        raise ValueError(f'unknown Stage C table: {table}')
    unexpected = set(columns) - set(allowed)
    if unexpected:
        raise ValueError(f'unexpected columns for {table}: {sorted(unexpected)}')


def fetch_one(conn: sqlite3.Connection, table: str, record_id: str):
    _check(table, (), ())
    row = conn.execute(f'SELECT * FROM {table} WHERE id=?', (record_id,)).fetchone()
    return dict(row) if row is not None else None


def insert_row(conn: sqlite3.Connection, table: str, obj: dict, allowed) -> dict:
    _check(table, obj.keys(), allowed)
    keys = list(obj)
    conn.execute(
        f'INSERT INTO {table} ({",".join(keys)}) VALUES ({",".join("?" for _ in keys)})',
        [obj[key] for key in keys],
    )
    return dict(conn.execute(f'SELECT * FROM {table} WHERE id=?', (obj['id'],)).fetchone())


def insert_audience(conn: sqlite3.Connection, obj: dict) -> dict:
    return insert_row(conn, AUDIENCE_TABLE, obj, AUDIENCE_COLUMNS)


def insert_intent(conn: sqlite3.Connection, obj: dict) -> dict:
    return insert_row(conn, INTENT_TABLE, obj, INTENT_COLUMNS)


def update_with_version(
    conn: sqlite3.Connection, table: str, record_id: str,
    fields: dict, expected_version: int, allowed,
) -> dict:
    """Conditional optimistic-lock update. Returns the new row.

    ``rowcount == 0`` is disambiguated into 'missing', 'archived' or 'version
    conflict' by the caller (service), so this function only reports the fact.
    """
    _check(table, fields.keys(), allowed)
    payload = {**fields, 'updated_at': now(), 'row_version': expected_version + 1}
    keys = list(payload)
    cursor = conn.execute(
        f'UPDATE {table} SET {",".join(f"{key}=?" for key in keys)} '
        'WHERE id=? AND row_version=? AND status!=?',
        [*[payload[key] for key in keys], record_id, expected_version, 'archived'],
    )
    return {'matched': cursor.rowcount, 'row': fetch_one(conn, table, record_id)}


def list_rows(
    conn: sqlite3.Connection, table: str, *, brand_id: str | None = None,
    include_archived: bool = False, limit: int = 50, offset: int = 0,
) -> list[dict]:
    _check(table, (), ())
    clauses, params = [], []
    if brand_id is not None:
        clauses.append('brand_id=?')
        params.append(brand_id)
    if not include_archived:
        clauses.append("status!='archived'")
    sql = f'SELECT * FROM {table}'
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?'
    params.extend((limit, offset))
    return [dict(row) for row in conn.execute(sql, params)]


def count_rows(
    conn: sqlite3.Connection, table: str, *, brand_id: str | None = None,
    include_archived: bool = False,
) -> int:
    _check(table, (), ())
    clauses, params = [], []
    if brand_id is not None:
        clauses.append('brand_id=?')
        params.append(brand_id)
    if not include_archived:
        clauses.append("status!='archived'")
    sql = f'SELECT COUNT(*) FROM {table}'
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    return conn.execute(sql, params).fetchone()[0]


def sync_audience_links(
    conn: sqlite3.Connection, intent_id: str, brand_id: str,
    add_ids: list[str], remove_ids: list[str], relevance: str = 'secondary',
) -> None:
    """Reconcile links as a diff; existing rows are never deleted and reinserted.

    ``created_at``, ``relevance`` and ``rationale`` of a kept link therefore
    survive every unrelated Intent update. Only newly requested audiences are
    inserted and only explicitly released ones are removed. The service decides
    which ids belong in each list and freezes archived history.
    """
    timestamp = now()
    for audience_id in add_ids:
        conn.execute(
            f'INSERT INTO {LINK_TABLE} '
            '(brand_id,intent_id,audience_id,relevance,rationale,created_at) '
            'VALUES (?,?,?,?,?,?)',
            (brand_id, intent_id, audience_id, relevance, None, timestamp),
        )
    for audience_id in remove_ids:
        conn.execute(
            f'DELETE FROM {LINK_TABLE} WHERE intent_id=? AND audience_id=?',
            (intent_id, audience_id),
        )


def audience_links_for_intent(conn: sqlite3.Connection, intent_id: str) -> list[dict]:
    """Existing link rows plus the linked audience's lifecycle status."""
    rows = conn.execute(
        f'SELECT l.audience_id, l.relevance, l.rationale, l.created_at, '
        f'       a.status AS audience_status '
        f'FROM {LINK_TABLE} l '
        f'LEFT JOIN {AUDIENCE_TABLE} a ON a.id=l.audience_id '
        'WHERE l.intent_id=? ORDER BY l.audience_id',
        (intent_id,),
    )
    return [dict(row) for row in rows]


def audience_ids_for_intent(conn: sqlite3.Connection, intent_id: str) -> list[str]:
    return [row['audience_id'] for row in audience_links_for_intent(conn, intent_id)]


def question_exists_in_brand(
    conn: sqlite3.Connection, question_id: str, brand_id: str,
) -> bool:
    return conn.execute(
        'SELECT 1 FROM questions WHERE id=? AND brand_id=?', (question_id, brand_id)
    ).fetchone() is not None


def question_version_exists(
    conn: sqlite3.Connection, question_id: str, version: int,
) -> bool:
    return conn.execute(
        'SELECT 1 FROM question_versions WHERE question_id=? AND version=?',
        (question_id, version),
    ).fetchone() is not None


def current_question_version(conn: sqlite3.Connection, question_id: str) -> int | None:
    row = conn.execute(
        'SELECT version FROM questions WHERE id=?', (question_id,)
    ).fetchone()
    return row[0] if row else None


def insert_mapping(conn: sqlite3.Connection, obj: dict) -> dict:
    _check(MAPPING_TABLE, obj.keys(), MAPPING_COLUMNS)
    keys = list(obj)
    conn.execute(
        f'INSERT INTO {MAPPING_TABLE} ({",".join(keys)}) '
        f'VALUES ({",".join("?" for _ in keys)})',
        [obj[key] for key in keys],
    )
    return mapping_for(conn, obj['intent_id'], obj['question_id'])


def mapping_for(conn: sqlite3.Connection, intent_id: str, question_id: str):
    row = conn.execute(
        f'SELECT * FROM {MAPPING_TABLE} WHERE intent_id=? AND question_id=?',
        (intent_id, question_id),
    ).fetchone()
    return dict(row) if row is not None else None


def mappings_for_intent(conn: sqlite3.Connection, intent_id: str) -> list[dict]:
    rows = conn.execute(
        f'SELECT m.*, q.version AS current_version, q.prompt AS question_prompt '
        f'FROM {MAPPING_TABLE} m LEFT JOIN questions q ON q.id=m.question_id '
        'WHERE m.intent_id=? ORDER BY m.question_id',
        (intent_id,),
    )
    return [dict(row) for row in rows]


def delete_mapping(conn: sqlite3.Connection, intent_id: str, question_id: str) -> int:
    cursor = conn.execute(
        f'DELETE FROM {MAPPING_TABLE} WHERE intent_id=? AND question_id=?',
        (intent_id, question_id),
    )
    return cursor.rowcount


def dumps_json(value) -> str:
    return dumps(value)
