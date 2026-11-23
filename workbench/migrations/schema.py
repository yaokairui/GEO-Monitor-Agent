"""Full structural description of a SQLite workbench database.

The expected schema is never maintained as a second hand-written definition: it
is produced by replaying the migration files into an in-memory database and
describing the result. ``describe_schema`` is therefore the single comparator
used by ``verify``, by ``preflight`` and by legacy-profile matching.

Column *order* is deliberately not part of the fingerprint. ``ALTER TABLE ADD
COLUMN`` appends the column and rewrites the stored ``CREATE TABLE`` text, so an
adopted legacy database and a freshly initialised one legitimately differ in
column order while being structurally equivalent. Everything else is compared:

* column name, declared type, NOT NULL, default, primary-key position, hidden
  flag and column-level ``COLLATE``;
* table-level constraints (``PRIMARY KEY``, ``UNIQUE``, ``CHECK``,
  ``FOREIGN KEY``, named ``CONSTRAINT``) as normalized clauses;
* index uniqueness, origin, partial flag, key columns **in seqno order**, their
  sort direction and collation, plus the index SQL for partial/expression
  indexes;
* foreign keys grouped per constraint, with column pairs in ``seq`` order and
  the ON UPDATE / ON DELETE / MATCH actions;
* trigger and view SQL.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Sequence

from .errors import MigrationError
from .sqlfile import Migration

SYSTEM_PREFIX = 'sqlite_'
_CHECK_PATTERN = re.compile(r'\bCHECK\s*\(', re.IGNORECASE)
_CONSTRAINT_STARTS = ('CONSTRAINT', 'PRIMARY', 'UNIQUE', 'CHECK', 'FOREIGN')
_COLLATE_PATTERN = re.compile(r'\bCOLLATE\s+("[^"]+"|\[[^\]]+\]|`[^`]+`|\w+)', re.IGNORECASE)


def normalize_sql(sql: str | None) -> str | None:
    if sql is None:
        return None
    return re.sub(r'\s+', ' ', sql).strip()


def _table_body(sql: str | None) -> str:
    """Return the parenthesised body of a CREATE TABLE statement."""
    if not sql:
        return ''
    start = sql.find('(')
    if start < 0:
        return ''
    depth = 0
    for position in range(start, len(sql)):
        character = sql[position]
        if character == '(':
            depth += 1
        elif character == ')':
            depth -= 1
            if depth == 0:
                return sql[start + 1 : position]
    return ''


def _split_top_level(body: str) -> list[str]:
    """Split a table body on top-level commas, honouring parens and quotes."""
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote = ''
    for character in body:
        if quote:
            buffer.append(character)
            if character == quote:
                quote = ''
            continue
        if character in ('"', "'", '`'):
            quote = character
            buffer.append(character)
            continue
        if character == '(':
            depth += 1
        elif character == ')':
            depth -= 1
        if character == ',' and depth == 0:
            parts.append(''.join(buffer))
            buffer = []
            continue
        buffer.append(character)
    if buffer:
        parts.append(''.join(buffer))
    return [re.sub(r'\s+', ' ', part).strip() for part in parts if part.strip()]


def _unquote(identifier: str) -> str:
    identifier = identifier.strip()
    if len(identifier) >= 2 and identifier[0] == identifier[-1] and identifier[0] in '"`':
        return identifier[1:-1]
    if len(identifier) >= 2 and identifier[0] == '[' and identifier[-1] == ']':
        return identifier[1:-1]
    return identifier


def _column_definitions(sql: str | None) -> dict[str, str]:
    """Map column name to its normalized definition text.

    The whole definition is kept, so column-level modifiers that SQLite does not
    expose through PRAGMA - ``COLLATE``, ``AUTOINCREMENT``, ``GENERATED``,
    ``ON CONFLICT``, ``DEFERRABLE`` - are compared too. ``ALTER TABLE ADD
    COLUMN`` appends a new definition and leaves the existing ones byte
    identical, so the text is stable across adoption.
    """
    definitions: dict[str, str] = {}
    for part in _split_top_level(_table_body(sql)):
        if part.split(None, 1)[0].upper() in _CONSTRAINT_STARTS:
            continue
        match = re.match(r'("[^"]+"|`[^`]+`|\[[^\]]+\]|\w+)\s*(.*)$', part, re.DOTALL)
        if match is None:
            continue
        definitions[_unquote(match.group(1))] = part
    return definitions


def _column_collations(sql: str | None) -> dict[str, str]:
    """Map column name to its COLLATE clause (BINARY when unspecified)."""
    collations: dict[str, str] = {}
    for name, definition in _column_definitions(sql).items():
        found = _COLLATE_PATTERN.search(definition)
        collations[name] = (
            found.group(1).strip('"`[]').upper() if found else 'BINARY'
        )
    return collations


def _table_options(sql: str | None) -> list[object]:
    """Table-level options that change storage or lookup semantics."""
    if not sql:
        return [False, False, False]
    text = re.sub(r'\s+', ' ', sql).strip().rstrip(';')
    closing = text.rfind(')')
    tail = text[closing + 1 :].upper() if closing >= 0 else ''
    upper = text.upper()
    # Word-boundary matching: the options may be comma separated, so the first
    # token can be ``STRICT,`` rather than ``STRICT``.
    return [
        re.search(r'(?<![A-Z0-9_])STRICT(?![A-Z0-9_])', tail) is not None,
        re.search(r'WITHOUT\s+ROWID', tail) is not None,
        re.search(r'(?<![A-Z0-9_])AUTOINCREMENT(?![A-Z0-9_])', upper) is not None,
    ]


def _table_constraints(sql: str | None) -> list[str]:
    """Table-level constraint clauses, normalized and sorted."""
    clauses = []
    for part in _split_top_level(_table_body(sql)):
        if part.split(None, 1)[0].upper() in _CONSTRAINT_STARTS:
            clauses.append(part)
    return sorted(clauses)


def _check_expressions(sql: str | None) -> list[str]:
    """Return every ``CHECK(...)`` expression in a CREATE TABLE statement."""
    if not sql:
        return []
    text = re.sub(r'\s+', ' ', sql)
    found: list[str] = []
    for match in _CHECK_PATTERN.finditer(text):
        index = match.end() - 1
        depth = 0
        for position in range(index, len(text)):
            character = text[position]
            if character == '(':
                depth += 1
            elif character == ')':
                depth -= 1
                if depth == 0:
                    found.append(text[index : position + 1])
                    break
    return sorted(found)


def _columns(
    conn: sqlite3.Connection, table: str, sql: str | None
) -> list[list[object]]:
    rows = conn.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
    collations = _column_collations(sql)
    definitions = _column_definitions(sql)
    described = [
        [
            row['name'],
            (row['type'] or '').upper(),
            bool(row['notnull']),
            row['dflt_value'],
            int(row['pk']),
            int(row['hidden']),
            collations.get(row['name'], 'BINARY'),
            definitions.get(row['name']),
        ]
        for row in rows
    ]
    return sorted(described, key=lambda item: item[0])


def _indexes(conn: sqlite3.Connection, table: str) -> list[list[object]]:
    described: list[list[object]] = []
    for row in conn.execute(f'PRAGMA index_list("{table}")').fetchall():
        name = row['name']
        info = conn.execute(f'PRAGMA index_xinfo("{name}")').fetchall()
        # seqno is the position inside the index; cid is the table column id and
        # is -2 for expressions, so it must not be used for ordering.
        key_rows = sorted(
            (item for item in info if item['key'] == 1),
            key=lambda item: item['seqno'],
        )
        columns = [
            [item['name'], item['cid'], int(item['desc']), item['coll']]
            for item in key_rows
        ]
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
        ).fetchone()
        described.append(
            [
                name,
                int(row['unique']),
                row['origin'],
                int(row['partial']),
                columns,
                normalize_sql(sql['sql'] if sql else None),
            ]
        )
    return sorted(described, key=lambda item: item[0])


def _foreign_keys(conn: sqlite3.Connection, table: str) -> list[list[object]]:
    grouped: dict[int, list[sqlite3.Row]] = {}
    for row in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
        grouped.setdefault(row['id'], []).append(row)
    described: list[list[object]] = []
    for identifier in sorted(grouped):
        rows = sorted(grouped[identifier], key=lambda row: row['seq'])
        described.append(
            [
                rows[0]['table'],
                [[row['from'], row['to']] for row in rows],
                rows[0]['on_update'],
                rows[0]['on_delete'],
                rows[0]['match'],
            ]
        )
    return sorted(described, key=lambda item: (str(item[0]), json.dumps(item[1])))


def _triggers(conn: sqlite3.Connection, table: str) -> list[list[object]]:
    rows = [
        [row['name'], normalize_sql(row['sql'])]
        for row in conn.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
            (table,),
        ).fetchall()
    ]
    return sorted(rows, key=lambda item: item[0])


def user_tables(conn: sqlite3.Connection) -> list[str]:
    return [
        row['name']
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]


def describe_schema(conn: sqlite3.Connection) -> dict[str, object]:
    """Describe every user table, view, index, foreign key and trigger."""
    tables: dict[str, object] = {}
    for table in sorted(user_tables(conn)):
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        sql = sql_row['sql'] if sql_row else None
        tables[table] = {
            'options': _table_options(sql),
            'columns': _columns(conn, table, sql),
            'checks': _check_expressions(sql),
            'constraints': _table_constraints(sql),
            'indexes': _indexes(conn, table),
            'foreign_keys': _foreign_keys(conn, table),
            'triggers': _triggers(conn, table),
        }
    views = {
        row['name']: normalize_sql(row['sql'])
        for row in conn.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='view'"
        ).fetchall()
    }
    return {'tables': tables, 'views': views}


def fingerprint(description: dict[str, object]) -> str:
    payload = json.dumps(description, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _key(entry: Sequence[object]) -> str:
    return json.dumps(entry, ensure_ascii=False, sort_keys=True)


def diff_schema(actual: dict[str, object], expected: dict[str, object]) -> list[str]:
    """Human readable structural differences, empty when equivalent."""
    problems: list[str] = []
    actual_tables = actual.get('tables', {})
    expected_tables = expected.get('tables', {})
    for table in sorted(set(expected_tables) - set(actual_tables)):
        problems.append(f'missing table {table}')
    for table in sorted(set(actual_tables) - set(expected_tables)):
        problems.append(f'unexpected table {table}')
    for table in sorted(set(actual_tables) & set(expected_tables)):
        have, want = actual_tables[table], expected_tables[table]
        want_columns = {_key(column): column for column in want['columns']}
        have_columns = {_key(column): column for column in have['columns']}
        for signature, column in want_columns.items():
            if signature not in have_columns:
                problems.append(
                    f'table {table} column {column[0]} is missing or defined differently'
                )
        for signature, column in have_columns.items():
            if signature not in want_columns:
                problems.append(f'table {table} has unexpected column {column[0]}')
        if have['options'] != want['options']:
            problems.append(
                f'table {table} table options differ: {have["options"]} != {want["options"]}'
            )
        for label in ('checks', 'constraints'):
            have_items = list(have[label])
            want_items = list(want[label])
            for item in want_items:
                if item not in have_items:
                    problems.append(f'table {table} {label} differ: {item}')
            for item in have_items:
                if item not in want_items:
                    problems.append(f'table {table} has unexpected {label}: {item}')
        for label in ('indexes', 'foreign_keys', 'triggers'):
            have_items = [_key(item) for item in have[label]]
            want_items = [_key(item) for item in want[label]]
            for item in want_items:
                if item not in have_items:
                    problems.append(f'table {table} {label} differs: {item}')
            for item in have_items:
                if item not in want_items:
                    problems.append(f'table {table} has unexpected {label}: {item}')
    actual_views = actual.get('views', {})
    expected_views = expected.get('views', {})
    for name in sorted(set(expected_views) - set(actual_views)):
        problems.append(f'missing view {name}')
    for name in sorted(set(actual_views) - set(expected_views)):
        problems.append(f'unexpected view {name}')
    for name in sorted(set(actual_views) & set(expected_views)):
        if actual_views[name] != expected_views[name]:
            problems.append(f'view {name} is defined differently')
    return problems


def manifest_for(
    migrations: Iterable[Migration], up_to: int | None = None
) -> dict[str, object]:
    """Replay migrations into an in-memory database and describe the result."""
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        for migration in migrations:
            if up_to is not None and migration.version > up_to:
                continue
            for statement in migration.statements:
                try:
                    conn.execute(statement)
                except sqlite3.Error as exc:
                    raise MigrationError(
                        f'{migration.path.name} cannot be replayed: {exc}'
                    ) from exc
        return describe_schema(conn)
    finally:
        conn.close()
