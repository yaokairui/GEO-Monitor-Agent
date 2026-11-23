"""Environment identity (real / demo) validation shared by every entry point.

One implementation is used by ``preflight``, ``baseline`` and the restore path so
the three can never disagree:

* the database must carry a ``runtime_state.workspace_mode`` marker;
* the marker must equal the requested mode;
* every ``is_mock`` value in every business table that carries the column must be
  exactly ``0`` or ``1`` - anything else is corruption and fails closed;
* a demo database must not contain ``is_mock = 0`` rows, and a real database must
  not contain ``is_mock = 1`` rows.

A matching marker never short-circuits the data checks: the marker says what the
database *claims* to be, the records say what it *is*.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from core.cellvalue import cell_bool_strict

MODE_KEY = 'workspace_mode'
VALID_MODES = ('real', 'demo')
MODE_LABEL = {'real': '正式', 'demo': '演示'}
# Every table with an is_mock column. Keep in sync with the migration baseline.
ENVIRONMENT_TABLES = ('batches', 'questions', 'observations', 'diagnoses', 'tasks')
# The only column a registered historical profile is allowed to be missing.
V2_MISSING = frozenset({('questions', 'is_mock')})


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def read_marker(conn: sqlite3.Connection) -> tuple[str | None, list[dict[str, Any]]]:
    """Return the recorded mode and any problem reading it."""
    if not table_exists(conn, 'runtime_state'):
        return None, [
            {
                'stage': 'mode',
                'detail': 'runtime_state is missing; the database has no environment identity',
            }
        ]
    row = conn.execute(
        'SELECT value FROM runtime_state WHERE key=?', (MODE_KEY,)
    ).fetchone()
    if row is None:
        return None, [
            {
                'stage': 'mode',
                'detail': (
                    'database has no workspace_mode marker; run "baseline" or "init" '
                    'before starting the application'
                ),
            }
        ]
    try:
        value = json.loads(row['value'])
    except (TypeError, ValueError):
        return None, [
            {'stage': 'mode', 'detail': 'workspace_mode marker is not valid JSON'}
        ]
    if value not in VALID_MODES:
        return None, [
            {
                'stage': 'mode',
                'detail': f'workspace_mode marker has an unknown value: {value!r}',
            }
        ]
    return value, []


def marker_problems(conn: sqlite3.Connection, mode: str) -> list[dict[str, Any]]:
    recorded, problems = read_marker(conn)
    if problems:
        return problems
    if recorded != mode:
        return [
            {
                'stage': 'mode',
                'detail': (
                    f'此数据库属于{MODE_LABEL.get(recorded, recorded)}工作空间，'
                    f'不能以{MODE_LABEL.get(mode, mode)}模式打开'
                ),
                'recorded': recorded,
                'requested': mode,
            }
        ]
    return []


def _extra_is_mock_problems(
    conn: sqlite3.Connection, mode: str
) -> list[dict[str, Any]]:
    """Judge a v2 database whose ``questions.is_mock`` column does not exist yet.

    ``0003`` backfills the new column from ``questions.extra.is_mock``, so the
    JSON payload is real environment evidence *before* the column exists. It must
    therefore be evaluated here: skipping it lets a demo question slip into a
    ``real`` baseline, which only fails later (after versions are committed and
    the data has been rewritten).
    """
    problems: list[dict[str, Any]] = []
    invalid_json = conn.execute(
        'SELECT COUNT(*) FROM questions WHERE extra IS NULL OR NOT json_valid(extra)'
    ).fetchone()[0]
    if invalid_json:
        problems.append(
            {
                'stage': 'mode',
                'detail': (
                    f'questions has {invalid_json} record(s) with unreadable extra '
                    'JSON; environment cannot be proven, refusing to adopt'
                ),
            }
        )
        return problems
    values = []
    for row in conn.execute(
        "SELECT DISTINCT COALESCE(json_extract(extra,'$.is_mock'), 0) FROM questions"
    ):
        value = row[0]
        if isinstance(value, bool):
            value = int(value)
        values.append(value)
    invalid = [value for value in values if value not in (0, 1)]
    if invalid:
        problems.append(
            {
                'stage': 'mode',
                'detail': (
                    'questions.extra.is_mock contains values outside 0/1: '
                    + ', '.join(repr(value) for value in invalid)
                ),
            }
        )
        return problems
    if mode == 'demo' and 0 in values:
        problems.append(
            {
                'stage': 'mode',
                'detail': (
                    '演示模式数据库的 questions.extra 中存在正式记录（is_mock=0）'
                ),
            }
        )
    if mode == 'real' and 1 in values:
        problems.append(
            {
                'stage': 'mode',
                'detail': (
                    '正式模式数据库的 questions.extra 中存在演示记录（is_mock=1）'
                ),
            }
        )
    return problems


def data_problems(
    conn: sqlite3.Connection,
    mode: str,
    *,
    allowed_missing: frozenset[tuple[str, str]] = frozenset(),
) -> list[dict[str, Any]]:
    """Validate the ``is_mock`` reality against the requested mode.

    ``allowed_missing`` lists the exact ``(table, column)`` pairs that may be
    absent because the database matches a registered historical profile - only
    ``("questions", "is_mock")`` (the v2 shape) is ever allowed, and only by the
    adoption path. A missing ``is_mock`` anywhere else is corruption and fails
    closed. For the v2 ``questions`` case the legacy ``extra.is_mock`` payload is
    evaluated instead of being ignored.
    """
    problems: list[dict[str, Any]] = []
    for table in ENVIRONMENT_TABLES:
        if not table_exists(conn, table):
            continue
        columns = {
            row['name'] for row in conn.execute(f'PRAGMA table_info("{table}")')
        }
        if 'is_mock' not in columns:
            if (table, 'is_mock') not in allowed_missing:
                problems.append(
                    {
                        'stage': 'mode',
                        'detail': (
                            f'{table} has no is_mock column; cannot prove environment'
                        ),
                    }
                )
                continue
            if table == 'questions':
                problems.extend(_extra_is_mock_problems(conn, mode))
            continue
        values = [
            row[0] for row in conn.execute(f'SELECT DISTINCT is_mock FROM "{table}"')
        ]
        invalid = [value for value in values if value not in (0, 1)]
        if invalid:
            problems.append(
                {
                    'stage': 'mode',
                    'detail': (
                        f'{table} contains is_mock values outside 0/1: '
                        + ', '.join(repr(value) for value in invalid)
                    ),
                }
            )
            continue
        if mode == 'demo' and 0 in values:
            problems.append(
                {
                    'stage': 'mode',
                    'detail': f'演示模式数据库的 {table} 中存在正式记录（is_mock=0）',
                }
            )
        if mode == 'real' and 1 in values:
            problems.append(
                {
                    'stage': 'mode',
                    'detail': f'正式模式数据库的 {table} 中存在演示记录（is_mock=1）',
                }
            )
    return problems


# Record types an import payload may contain. All of them are checked, not only
# the two tables that carry an is_mock column: a stray flag anywhere in the
# payload is evidence that the file belongs to another environment.
IMPORT_RECORD_TYPES = (
    'questions', 'observations', 'sources', 'assets', 'publications',
)


def import_is_mock(fields: dict[str, Any]) -> bool:
    """Resolve one import row's environment flag using the product semantics.

    The two cases are different and must never be conflated:

    * **key missing** - the historical export carries no environment marker;
      treat it as formal data (``0``), preserving the legacy import behaviour;
    * **key present** - its value must be provably ``0`` or ``1``. Explicit
      ``null``, ``""``, ``[]``, ``{}`` or unrecognised values raise
      ``ValueError``; they are never silently converted to ``False``.

    Both the pre-write identity check and the actual row construction go through
    this function, so the value that was judged is exactly the value written.
    """
    if 'is_mock' not in fields:
        return False
    return cell_bool_strict(fields['is_mock'])


def import_identity_problems(
    records: dict[str, Any], mode: str
) -> list[dict[str, Any]]:
    """Judge an import *payload* against the target environment identity.

    ``preflight`` only proves that the rows already in the database are clean;
    it cannot prove anything about rows about to be inserted. This check must
    therefore run before the first import write:

    * a demo database never accepts a historical (formal) import;
    * a real database refuses any explicit ``is_mock = 1`` row, and refuses any
      ``is_mock`` value that cannot be proven to be exactly 0 or 1;
    * a **missing** ``is_mock`` is treated as formal data (0), while an
      **explicitly present but unprovable** value (``null``, ``""``, ``[]``,
      ``{}``, an empty CellValue wrapper, or an unknown string) is rejected
      rather than silently relabelled as formal data.

    The whole payload is judged up front, so a rejected import cannot leave a
    partially imported batch or even a quarantine row behind.
    """
    problems: list[dict[str, Any]] = []
    if mode not in VALID_MODES:
        return [{'stage': 'mode', 'detail': f'unknown mode: {mode!r}'}]
    if mode == 'demo':
        return [
            {
                'stage': 'mode',
                'detail': '演示模式不允许导入正式历史；请在正式工作台导入真实导出文件',
            }
        ]
    if not isinstance(records, dict):
        # import_records raises its own TypeError for this shape.
        return problems
    for record_type in IMPORT_RECORD_TYPES:
        rows = records.get(record_type, [])
        if not isinstance(rows, list):
            continue
        for index, raw in enumerate(rows):
            if not isinstance(raw, dict):
                continue
            fields = raw.get('fields', raw.get('values', raw))
            if not isinstance(fields, dict) or 'is_mock' not in fields:
                # Absent = formal data; only explicitly supplied values must be
                # proven. An explicit null/empty value reaches import_is_mock
                # and fails closed instead of becoming False.
                continue
            try:
                flag = import_is_mock(fields)
            except ValueError as exc:
                problems.append(
                    {'stage': 'mode', 'detail': f'{record_type}[{index}] {exc}'}
                )
                continue
            if flag:
                problems.append(
                    {
                        'stage': 'mode',
                        'detail': (
                            f'{record_type}[{index}] 显式 is_mock=1；'
                            '正式库不允许导入模拟记录'
                        ),
                    }
                )
    return problems


def validate_environment(
    conn: sqlite3.Connection, mode: str
) -> list[dict[str, Any]]:
    """Full identity check: marker plus record-level consistency."""
    if mode not in VALID_MODES:
        return [{'stage': 'mode', 'detail': f'unknown mode: {mode!r}'}]
    return [*marker_problems(conn, mode), *data_problems(conn, mode)]


def adoption_problems(
    conn: sqlite3.Connection, mode: str
) -> list[dict[str, Any]]:
    """Identity check for a database that is being adopted by ``baseline``.

    A legacy database legitimately has no marker yet, so a missing marker is not
    a failure - only the records are judged. A marker that exists but is
    unreadable, unknown or different is still a hard failure, because writing
    over it would silently relabel the database.
    """
    if mode not in VALID_MODES:
        return [{'stage': 'mode', 'detail': f'unknown mode: {mode!r}'}]
    if table_exists(conn, 'runtime_state'):
        row = conn.execute(
            'SELECT value FROM runtime_state WHERE key=?', (MODE_KEY,)
        ).fetchone()
        if row is not None:
            return [
                *marker_problems(conn, mode),
                *data_problems(conn, mode, allowed_missing=V2_MISSING),
            ]
    return data_problems(conn, mode, allowed_missing=V2_MISSING)
