"""Full-record data protection for migrations.

Default rule: a migration must not change any existing business record. Every
managed table is snapshotted before the migration transaction and compared
before the commit. Snapshots cover the complete row content, not just primary
keys, so a migration that keeps ids but rewrites ``answer``, ``claim`` or
``extra`` is rejected and rolled back.

Three details matter for correctness:

* The after-state digest is computed over the **same column set as the
  before-state**. Adding a column is a schema change, not a data change, so a
  migration such as ``0003`` (``ALTER TABLE questions ADD COLUMN is_mock``) does
  not make every existing row look rewritten. A *removed* column is still a
  violation.
* A newly created table may be empty, but populating it requires a declaration
  that names every inserted primary key *and* its expected column values; an
  undeclared row, an undeclared key or a wrong value all roll the version back.
* A migration that genuinely has to change data declares the exact scope: table,
  columns, a SQL predicate selecting the affected rows (evaluated against the
  *before* state), optional expected post-values, optional expected inserted
  rows, and an optional upper bound on the number of changed rows.

Anything outside the declaration is a failure. Reports only carry counts and
digests, never business content.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ChangeRule:
    """Declared data change for one table inside one migration version."""

    table: str
    columns: tuple[str, ...] = ()
    predicate: str | None = None
    insert_ids: tuple[str, ...] = ()
    # SQL boolean that must hold for every row selected by ``predicate`` after
    # the migration, e.g. ``status='superseded'``.
    expect_after: str | None = None
    # (primary key, ((column, expected value), ...)) for rows this version inserts.
    expect_inserted: tuple[tuple[Any, tuple[tuple[str, Any], ...]], ...] = ()
    max_changed: int | None = None


@dataclass
class TableSnapshot:
    table: str
    columns: tuple[str, ...]
    key_columns: tuple[str, ...]
    count: int
    digest: str
    rows: dict[Any, str] = field(default_factory=dict)
    predicate_keys: frozenset = frozenset()
    masked: dict[Any, str] = field(default_factory=dict)
    missing_columns: tuple[str, ...] = ()

    def report(self) -> dict[str, object]:
        return {
            'count': self.count,
            'content_sha256': self.digest,
            'key_columns': list(self.key_columns),
        }


def _value_token(value: object) -> list[str]:
    if value is None:
        return ['null', '']
    if isinstance(value, bytes):
        return ['blob', value.hex()]
    if isinstance(value, bool):
        return ['int', '1' if value else '0']
    if isinstance(value, int):
        return ['int', str(value)]
    if isinstance(value, float):
        return ['real', repr(value)]
    return ['text', str(value)]


def _row_digest(
    row: Mapping[str, object],
    columns: Sequence[str],
    *,
    exclude: Iterable[str] = (),
) -> str:
    skip = set(exclude)
    payload = [
        [name, *_value_token(row[name])] for name in columns if name not in skip
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False).encode('utf-8')
    ).hexdigest()


def key_columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    columns = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    ordered = sorted(
        (column for column in columns if column['pk']),
        key=lambda column: column['pk'],
    )
    return tuple(column['name'] for column in ordered)


def table_columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(
        row['name'] for row in conn.execute(f'PRAGMA table_info("{table}")')
    )


def _predicate_keys(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[str, ...],
    predicate: str,
) -> frozenset:
    if not columns:
        return frozenset()
    select = ','.join(f'"{column}"' for column in columns)
    try:
        rows = conn.execute(
            f'SELECT {select} FROM "{table}" WHERE {predicate}'
        ).fetchall()
    except sqlite3.Error:
        return frozenset()
    return frozenset(tuple(row) for row in rows)


def snapshot_tables(
    conn: sqlite3.Connection,
    tables: Sequence[str],
    rules: Iterable[ChangeRule] = (),
    masked_keys: Mapping[str, frozenset] | None = None,
    columns_override: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, TableSnapshot]:
    """Snapshot whole-row content for every table.

    ``masked_keys`` lets the caller reuse the *before* predicate key set when
    snapshotting the after state: a migration usually changes the column the
    predicate filters on, so re-evaluating the predicate afterwards would select
    nothing and hide undeclared edits.

    ``columns_override`` pins the column set to the before-state one, so an added
    column cannot make untouched rows look modified.
    """
    by_table: dict[str, list[ChangeRule]] = {}
    for rule in rules:
        by_table.setdefault(rule.table, []).append(rule)
    snapshots: dict[str, TableSnapshot] = {}
    for table in tables:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            continue
        actual_columns = table_columns(conn, table)
        missing: tuple[str, ...] = ()
        if columns_override is not None and table in columns_override:
            wanted = tuple(columns_override[table])
            columns = tuple(column for column in wanted if column in actual_columns)
            missing = tuple(column for column in wanted if column not in actual_columns)
        else:
            columns = actual_columns
        keys = key_columns(conn, table)
        table_rules = by_table.get(table, [])
        selected: frozenset = frozenset()
        mask: tuple[str, ...] = ()
        if masked_keys is not None and table in masked_keys:
            selected = masked_keys[table]
        else:
            for rule in table_rules:
                if rule.predicate:
                    selected = selected | _predicate_keys(
                        conn, table, keys, rule.predicate
                    )
        for rule in table_rules:
            mask = mask + tuple(rule.columns)
        rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
        keyed: dict[Any, str] = {}
        masked: dict[Any, str] = {}
        if keys:
            for row in rows:
                record = dict(row)
                key = tuple(record[column] for column in keys)
                keyed[key] = _row_digest(record, columns)
                if key in selected and mask:
                    masked[key] = _row_digest(record, columns, exclude=mask)
            digest = hashlib.sha256(
                json.dumps(
                    sorted((repr(key), value) for key, value in keyed.items()),
                    ensure_ascii=False,
                ).encode('utf-8')
            ).hexdigest()
        else:
            digests = sorted(_row_digest(dict(row), columns) for row in rows)
            for index, value in enumerate(digests):
                keyed[index] = value
            digest = hashlib.sha256(
                json.dumps(digests, ensure_ascii=False).encode('utf-8')
            ).hexdigest()
        snapshots[table] = TableSnapshot(
            table=table,
            columns=columns,
            key_columns=keys,
            count=len(rows),
            digest=digest,
            rows=keyed,
            predicate_keys=selected,
            masked=masked,
            missing_columns=missing,
        )
    return snapshots


def report_of(snapshots: Mapping[str, TableSnapshot]) -> dict[str, object]:
    return {name: snapshot.report() for name, snapshot in snapshots.items()}


def _describe_key(key: object) -> str:
    return repr(key)


def _key_text(key: object) -> str:
    if isinstance(key, tuple):
        return str(key[0]) if len(key) == 1 else repr(key)
    return str(key)


def _key_predicate(
    key_columns: Sequence[str], keys: Sequence[Any]
) -> tuple[str, list]:
    if len(key_columns) == 1:
        placeholders = ','.join('?' for _ in keys)
        return f'"{key_columns[0]}" IN ({placeholders})', [key[0] for key in keys]
    column_sql = '(' + ','.join(f'"{column}"' for column in key_columns) + ')'
    row_sql = '(' + ','.join('?' for _ in key_columns) + ')'
    placeholders = ','.join(row_sql for _ in keys)
    parameters: list = []
    for key in keys:
        parameters.extend(key)
    return f'{column_sql} IN ({placeholders})', parameters


def _expectation_problems(
    conn: sqlite3.Connection,
    rules: Iterable[ChangeRule],
    before: Mapping[str, TableSnapshot],
    after: Mapping[str, TableSnapshot],
) -> list[str]:
    problems: list[str] = []
    for rule in rules:
        snapshot = before.get(rule.table)
        current = after.get(rule.table)
        if snapshot is None or current is None:
            continue
        if rule.expect_after and snapshot.predicate_keys:
            keys = sorted(snapshot.predicate_keys, key=repr)
            where, parameters = _key_predicate(snapshot.key_columns, keys)
            count = conn.execute(
                f'SELECT COUNT(*) FROM "{rule.table}" WHERE {where} '
                f'AND NOT ({rule.expect_after})',
                parameters,
            ).fetchone()[0]
            if count:
                problems.append(
                    f'{rule.table}: {count} declared row(s) do not satisfy '
                    f'"{rule.expect_after}" after the migration'
                )
        if rule.insert_ids:
            # A declared insert is a promise: every key that did not exist before
            # must exist afterwards. This is what makes a seed migration such as
            # 0006 verifiable - a missing brand is otherwise invisible (no
            # unexpected row, no wrong value, nothing to compare).
            for key in sorted(_declared_keys(rule, snapshot.key_columns), key=repr):
                if key in snapshot.rows:
                    continue  # already present: ON CONFLICT DO NOTHING keeps it
                if key not in current.rows:
                    problems.append(
                        f'{rule.table} declared insert {_describe_key(key)} was not '
                        'created'
                    )
        if rule.expect_inserted:
            added = set(current.rows) - set(snapshot.rows)
            for key, expected in rule.expect_inserted:
                key_tuple = key if isinstance(key, tuple) else (key,)
                if key_tuple not in added:
                    continue
                where, parameters = _key_predicate(snapshot.key_columns, [key_tuple])
                row = conn.execute(
                    f'SELECT * FROM "{rule.table}" WHERE {where}', parameters
                ).fetchone()
                if row is None:  # pragma: no cover - guarded by `added`
                    continue
                record = dict(row)
                for column, value in expected:
                    if record.get(column) != value:
                        problems.append(
                            f'{rule.table} record {_describe_key(key_tuple)} has '
                            f'{column}={record.get(column)!r}, expected {value!r}'
                        )
        if rule.max_changed is not None:
            changed = {
                key
                for key in set(snapshot.rows) & set(current.rows)
                if snapshot.rows[key] != current.rows[key]
            }
            if len(changed) > rule.max_changed:
                problems.append(
                    f'{rule.table} changed {len(changed)} record(s), '
                    f'at most {rule.max_changed} declared'
                )
    return problems


def _declared_keys(rule: ChangeRule, key_columns: Sequence[str]) -> set:
    """Translate ``insert_ids`` into the snapshot's primary-key tuples."""
    if len(key_columns) != 1:
        # Composite keys are not expressible as plain strings; require an
        # explicit tuple so the declaration cannot be ambiguous.
        return {
            key if isinstance(key, tuple) else (key,)
            for key in rule.insert_ids
            if isinstance(key, tuple)
        }
    return {(key,) for key in rule.insert_ids}


def _new_table_problems(
    conn: sqlite3.Connection,
    table: str,
    current: TableSnapshot,
    rules: Sequence[ChangeRule],
) -> list[str]:
    """A new table may only contain rows that this version declares completely.

    The declaration is checked in both directions: every declared key must
    actually be inserted, nothing may be inserted without a declaration, and each
    declared row must spell out **every non-key column** (``None`` for NULL). A
    partially declared row is rejected, because an undeclared column would
    otherwise carry arbitrary unreviewed content.
    """
    problems: list[str] = []
    allowed: set = set()
    expected: dict = {}
    for rule in rules:
        allowed |= _declared_keys(rule, current.key_columns)
        for key, columns in rule.expect_inserted:
            key_tuple = key if isinstance(key, tuple) else (key,)
            if key_tuple in expected:
                problems.append(
                    f'new table {table} record {_describe_key(key_tuple)} has a '
                    'duplicate expectation declaration'
                )
                continue
            expected[key_tuple] = dict(columns)
    if not allowed:
        return [
            (
                f'new table {table} was created with {current.count} record(s) '
                'without a declared data change'
            )
        ]
    present = set(current.rows)
    unexpected = present - allowed
    if unexpected:
        problems.append(
            f'new table {table} gained undeclared record(s): '
            + ', '.join(_describe_key(key) for key in sorted(unexpected, key=repr))
        )
    absent = allowed - present
    if absent:
        problems.append(
            f'new table {table} did not insert declared record(s): '
            + ', '.join(_describe_key(key) for key in sorted(absent, key=repr))
        )
    undeclared_expectation = set(expected) - allowed
    if undeclared_expectation:
        problems.append(
            f'new table {table} has expected values for record(s) that are not '
            'declared inserts: '
            + ', '.join(
                _describe_key(key) for key in sorted(undeclared_expectation, key=repr)
            )
        )
    non_key = tuple(
        column for column in current.columns if column not in current.key_columns
    )
    for key in sorted(allowed & present, key=repr):
        declared = expected.get(key)
        if declared is None:
            problems.append(
                f'new table {table} record {_describe_key(key)} is declared without '
                'expected values'
            )
            continue
        missing_columns = [column for column in non_key if column not in declared]
        extra_columns = [column for column in declared if column not in non_key]
        if missing_columns or extra_columns:
            problems.append(
                f'new table {table} record {_describe_key(key)} must declare every '
                'non-key column exactly once'
                + (f'; missing {missing_columns}' if missing_columns else '')
                + (f'; unknown {extra_columns}' if extra_columns else '')
            )
            continue
        where, parameters = _key_predicate(current.key_columns, [key])
        row = conn.execute(
            f'SELECT * FROM "{table}" WHERE {where}', parameters
        ).fetchone()
        if row is None:  # pragma: no cover - present came from the same snapshot
            problems.append(
                f'new table {table} record {_describe_key(key)} disappeared during '
                'validation'
            )
            continue
        record = dict(row)
        mismatches = [
            f'{column}={record.get(column)!r}, expected {declared[column]!r}'
            for column in non_key
            if record.get(column) != declared[column]
        ]
        mismatches += [
            f'{column}={record.get(column)!r}, expected {want!r}'
            for column, want in zip(current.key_columns, key, strict=True)
            if record.get(column) != want
        ]
        if mismatches:
            problems.append(
                f'new table {table} record {_describe_key(key)} differs: '
                + '; '.join(mismatches)
            )
    return problems


def validate(
    before: Mapping[str, TableSnapshot],
    after: Mapping[str, TableSnapshot],
    rules: Iterable[ChangeRule] = (),
    *,
    conn: sqlite3.Connection | None = None,
) -> list[str]:
    """Return violations of the declared change scope (empty means safe)."""
    rules = tuple(rules)
    by_table: dict[str, list[ChangeRule]] = {}
    for rule in rules:
        by_table.setdefault(rule.table, []).append(rule)
    problems: list[str] = []
    for table, snapshot in before.items():
        current = after.get(table)
        if current is None:
            problems.append(
                f'{table} was removed by the migration; protected tables must survive'
            )
            continue
        if current.missing_columns:
            problems.append(
                f'{table} lost column(s): {", ".join(current.missing_columns)}'
            )
        table_rules = by_table.get(table, [])
        if not snapshot.key_columns:
            if current.digest != snapshot.digest or current.count != snapshot.count:
                problems.append(
                    f'{table} has no primary key and its row multiset changed; '
                    'such tables must stay byte-identical'
                )
            continue
        allowed_columns: set[str] = set()
        insert_ids: set[str] = set()
        for rule in table_rules:
            allowed_columns.update(rule.columns)
            insert_ids.update(rule.insert_ids)
        removed = set(snapshot.rows) - set(current.rows)
        added = set(current.rows) - set(snapshot.rows)
        changed = {
            key
            for key in set(snapshot.rows) & set(current.rows)
            if snapshot.rows[key] != current.rows[key]
        }
        if removed:
            problems.append(
                f'{table} lost {len(removed)} record(s): '
                + ', '.join(_describe_key(key) for key in sorted(removed, key=repr))
            )
        unexpected_added = [key for key in added if _key_text(key) not in insert_ids]
        if unexpected_added:
            problems.append(
                f'{table} gained {len(unexpected_added)} undeclared record(s): '
                + ', '.join(
                    _describe_key(key) for key in sorted(unexpected_added, key=repr)
                )
            )
        for key in sorted(changed, key=repr):
            if key not in snapshot.predicate_keys:
                problems.append(
                    f'{table} record {_describe_key(key)} changed outside the '
                    'declared predicate'
                )
                continue
            if not allowed_columns:
                problems.append(
                    f'{table} record {_describe_key(key)} changed but the '
                    'migration declares no writable columns'
                )
                continue
            if snapshot.masked.get(key) != current.masked.get(key):
                problems.append(
                    f'{table} record {_describe_key(key)} changed a column that '
                    'the migration does not declare'
                )
    for table, current in after.items():
        if table in before:
            continue
        if current.count == 0 and not any(
            rule.insert_ids for rule in by_table.get(table, ())
        ):
            # An empty new table is a pure schema change, unless the version also
            # declared rows for it - then the rows are missing.
            continue
        if conn is None:
            problems.append(
                f'new table {table} was created with {current.count} record(s); '
                'row content cannot be verified without a connection'
            )
            continue
        problems.extend(
            _new_table_problems(conn, table, current, by_table.get(table, ()))
        )
    if conn is not None:
        problems.extend(_expectation_problems(conn, rules, before, after))
    return problems


def scalar_diff(before: TableSnapshot, after: TableSnapshot) -> dict[str, int]:
    """Counts used in the migration report; never exposes record content."""
    if not before.key_columns:
        return {'deleted': 0, 'inserted': 0, 'updated': 0}
    return {
        'deleted': len(set(before.rows) - set(after.rows)),
        'inserted': len(set(after.rows) - set(before.rows)),
        'updated': len(
            {
                key
                for key in set(before.rows) & set(after.rows)
                if before.rows[key] != after.rows[key]
            }
        ),
    }
