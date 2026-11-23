"""Forward-only SQLite migration infrastructure for the local workbench database.

This module is the *only* place that may create or upgrade the workbench schema.
Design rules:

- Migrations are ordered SQL files named ``<version>_<name>.sql`` and are the
  single authoritative schema definition. ``Store`` and ``Runtime`` never touch
  DDL.
- ``schema_migrations`` records version, name, SHA-256 checksum and timing.
- A database without a version table is **not** assumed to be new. ``inspect``
  classifies it as ``missing``, ``empty``, ``versioned``, ``recognized_legacy``
  or ``unknown_or_drifted`` and only the first two may be initialised, only the
  third may be adopted.
- ``apply`` refuses uninitialised or drifted databases; it never bootstraps a
  version table to paper over an unknown history.
- Every apply run takes a unique SQLite backup first, verifies the backup, then
  applies each migration in its own transaction and validates integrity,
  foreign keys, full-record data protection and the resulting schema *before*
  committing.
- ``verify`` proves the database reached the current target schema; a readable
  version table alone is not success.
- Production databases under ``data/`` are refused unless the caller passes
  ``allow_protected=True`` explicitly.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

from .dataprotect import (
    ChangeRule,
    report_of,
    scalar_diff,
    snapshot_tables,
)
from .dataprotect import (
    validate as validate_data,
)
from .environment import (
    MODE_KEY,
    VALID_MODES,
    adoption_problems,
    data_problems,
    marker_problems,
    read_marker,
    table_exists,
)
from .errors import MigrationError, MigrationStageError
from .gate import RUNTIME_LOCKS, startup_gate
from .schema import describe_schema, diff_schema, fingerprint, manifest_for, user_tables
from .sqlfile import (
    DEFAULT_VERSIONS_DIR,
    REPO_ROOT,
    Migration,
    load_migrations,
)

__all__ = [
    'REPO_ROOT',
    'VALID_MODES',
    'ChangeRule',
    'Migration',
    'MigrationError',
    'MigrationRunner',
    'MigrationStageError',
    'main',
]

PROTECTED_DIRS = (REPO_ROOT / 'data',)
MIGRATION_TABLE = 'schema_migrations'

# Declared data changes, one entry per migration version that intentionally
# touches existing rows. Everything not listed here must stay byte-identical.
MUTATIONS: dict[int, tuple[ChangeRule, ...]] = {
    3: (
        ChangeRule(
            table='questions',
            columns=('is_mock',),
            predicate="json_valid(extra) AND json_extract(extra,'$.is_mock')=1",
            expect_after='is_mock=1',
        ),
    ),
    5: (
        ChangeRule(
            table='diagnoses',
            columns=('status',),
            predicate="kind='insufficient_evidence' AND status='open'",
            expect_after="status='superseded'",
        ),
    ),
    6: (
        ChangeRule(
            table='brands',
            insert_ids=('hongdetang', 'hepu', 'mediste'),
            expect_inserted=(
                ('hongdetang', (('name', '弘德堂'), ('color', '#3976e8'))),
                ('hepu', (('name', '赫璞 HEPU'), ('color', '#49a58b'))),
                ('mediste', (('name', '美华康辰'), ('color', '#926bd3'))),
            ),
        ),
    ),
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _stamp() -> str:
    return datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')


def _connect(path: Path) -> sqlite3.Connection:
    """Open an existing database for writing, never creating one.

    ``mode=rw`` makes SQLite fail instead of silently creating a file, so there
    is no window between an existence check and the open. ``init`` creates the
    file explicitly with ``os.O_CREAT | os.O_EXCL`` before reaching here.
    """
    uri = Path(path).resolve().as_uri() + '?mode=rw'
    conn = sqlite3.connect(uri, uri=True, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=15000')
    return conn


def _connect_readonly(path: Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    conn.execute('PRAGMA busy_timeout=15000')
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _integrity(path: Path) -> dict[str, object]:
    conn = _connect_readonly(path)
    try:
        return _integrity_on(conn)
    finally:
        conn.close()


def _integrity_on(conn: sqlite3.Connection) -> dict[str, object]:
    """Run integrity and foreign-key checks on an existing connection.

    The caller keeps the connection, so this works inside an open migration
    transaction and observes uncommitted statements.
    """
    integrity = conn.execute('PRAGMA integrity_check').fetchone()[0]
    violations = [dict(row) for row in conn.execute('PRAGMA foreign_key_check')]
    return {'integrity_check': integrity, 'foreign_key_violations': violations}


def _create_version_table(conn: sqlite3.Connection) -> None:
    """Create the version table for migration chains that do not define it.

    The published ``0001_add_schema_migrations.sql`` creates it for the real
    chain; this only runs for an alternate chain used by tests.
    """
    conn.execute(
        'CREATE TABLE IF NOT EXISTS schema_migrations ('
        'version INTEGER PRIMARY KEY,name TEXT NOT NULL,checksum TEXT NOT NULL,'
        'applied_at TEXT NOT NULL,duration_ms INTEGER NOT NULL)'
    )


def _version_table_manifest() -> dict[str, object]:
    """Exact structural manifest of ``schema_migrations``, built from its DDL.

    The business-schema comparison deliberately excludes the version table, so
    this is a separate, stricter proof: columns, PK shape, table constraints and
    indexes are all compared against the only DDL the runner is allowed to use.
    """
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        _create_version_table(conn)
        described = describe_schema(conn)
    finally:
        conn.close()
    return {
        'tables': {MIGRATION_TABLE: described['tables'][MIGRATION_TABLE]},
        'views': {},
    }


def _isolated_version_table(conn: sqlite3.Connection) -> dict[str, object]:
    described = describe_schema(conn)
    return {
        'tables': {MIGRATION_TABLE: described['tables'][MIGRATION_TABLE]},
        'views': {},
    }


def _verify_schema_migrations(conn: sqlite3.Connection) -> None:
    expected = {
        'version': 'INTEGER',
        'name': 'TEXT',
        'checksum': 'TEXT',
        'applied_at': 'TEXT',
        'duration_ms': 'INTEGER',
    }
    columns = {
        row['name']: row for row in conn.execute('PRAGMA table_info(schema_migrations)')
    }
    if set(columns) != set(expected):
        raise MigrationError(
            f'schema_migrations columns are {sorted(columns)}, expected {sorted(expected)}'
        )
    if columns['version']['pk'] != 1:
        raise MigrationError('schema_migrations.version must be the primary key')
    for name, column_type in expected.items():
        if columns[name]['type'].upper() != column_type:
            raise MigrationError(
                f'schema_migrations.{name} is {columns[name]["type"]}, expected {column_type}'
            )
        if name != 'version' and not columns[name]['notnull']:
            # ``version INTEGER PRIMARY KEY`` is a rowid alias, so SQLite reports
            # notnull=0 for it even though the primary key can never be NULL.
            raise MigrationError(
                f'schema_migrations.{name} must be NOT NULL'
            )
        if columns[name]['dflt_value'] is not None:
            raise MigrationError(
                f'schema_migrations.{name} must not have a default value'
            )
    primary = [name for name, row in columns.items() if row['pk']]
    if primary != ['version']:
        raise MigrationError(
            'schema_migrations.version must be the sole INTEGER PRIMARY KEY; '
            f'primary key columns are {primary}'
        )
    # Column attributes alone cannot prove uniqueness: a composite
    # PRIMARY KEY(version, name) still reports version.pk == 1 and passes every
    # check above, yet it is no longer the rowid alias the design requires.
    # A dedicated exact manifest catches that (and any extra index/constraint).
    differences = diff_schema(
        _isolated_version_table(conn), _version_table_manifest()
    )
    if differences:
        raise MigrationError(
            'schema_migrations structure does not match its exact manifest: '
            + '; '.join(differences[:5])
        )


VERIFIERS = {1: _verify_schema_migrations}


class _MaintenanceLock:
    """Exclusive OS lock for one normalised database path.

    Built on :class:`core.execution_lock.ExecutionLock` so the same code path
    works on POSIX (``flock``) and Windows (``msvcrt.locking``); no module in this
    package imports ``fcntl`` directly.
    """

    def __init__(self, db_path: Path) -> None:
        resolved = Path(db_path).resolve()
        self.path = resolved.parent / f'.{resolved.name}.migration.lock'
        self._lock = None

    def __enter__(self) -> Self:
        from core.execution_lock import ExecutionBusy, ExecutionLock

        lock = ExecutionLock(self.path)
        try:
            lock.__enter__()
        except ExecutionBusy as exc:
            raise MigrationError(
                'another migration holds the maintenance lock for this database'
            ) from exc
        self._lock = lock
        return self

    def __exit__(self, *args) -> None:
        if self._lock is None:
            return
        try:
            self._lock.__exit__(*args)
        finally:
            self._lock = None


class MigrationRunner:
    def __init__(
        self,
        db_path: Path | str,
        *,
        versions_dir: Path | str | None = None,
        backup_dir: Path | str | None = None,
        report_dir: Path | str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.versions_dir = (
            Path(versions_dir) if versions_dir else DEFAULT_VERSIONS_DIR
        )
        self.backup_dir = (
            Path(backup_dir) if backup_dir else self.db_path.parent / 'migration_backups'
        )
        self.report_dir = (
            Path(report_dir) if report_dir else self.db_path.parent / 'migration_reports'
        )
        self._migrations: tuple[tuple, list[Migration]] | None = None
        self._manifests: dict[tuple, dict[str, object]] = {}

    # ------------------------------------------------------------------ planning

    def _signature(self) -> tuple:
        """Identify the migration directory so caches cannot go stale."""
        try:
            files = [
                (path.name, path.stat().st_size, path.stat().st_mtime_ns)
                for path in self.versions_dir.iterdir()
                if path.is_file()
            ]
        except OSError:
            return ()
        return tuple(sorted(files))

    def load_migrations(self) -> list[Migration]:
        signature = self._signature()
        if self._migrations is None or self._migrations[0] != signature:
            self._migrations = (signature, load_migrations(self.versions_dir))
        return self._migrations[1]

    @property
    def target_version(self) -> int:
        migrations = self.load_migrations()
        return migrations[-1].version if migrations else 0

    def manifest(self, up_to: int | None = None) -> dict[str, object]:
        migrations = self.load_migrations()
        version = migrations[-1].version if up_to is None else up_to
        key = (self._signature(), version)
        if key not in self._manifests:
            self._manifests[key] = manifest_for(migrations, up_to=version)
        return self._manifests[key]

    @staticmethod
    def _without_version_table(
        description: dict[str, object]
    ) -> dict[str, object]:
        tables = dict(description.get('tables', {}))
        tables.pop(MIGRATION_TABLE, None)
        return {'tables': tables, 'views': description.get('views', {})}

    def _profiles(self) -> list[tuple[int, dict[str, object]]]:
        """Schema of every historical version, used for legacy adoption.

        A migration that cannot even be replayed in memory cannot describe a
        historical state, so it is skipped instead of breaking classification for
        an unrelated (valid) database. ``check`` reports the broken file.
        """
        profiles: list[tuple[int, dict[str, object]]] = []
        for migration in self.load_migrations():
            try:
                profiles.append((migration.version, self.manifest(migration.version)))
            except (MigrationError, sqlite3.Error):
                continue
        return profiles

    def _protected_tables(self, conn: sqlite3.Connection) -> tuple[str, ...]:
        """Every managed table, derived from the schema manifest plus reality.

        The manifest for the applied versions is authoritative; the tables that
        actually exist are added so a database with an unknown extra table is
        still protected. A pending migration that cannot even be replayed in
        memory must not stop protection from running.
        """
        managed = set(user_tables(conn))
        applied = sorted(self._applied(conn))
        try:
            managed.update(
                self.manifest(max(applied) if applied else None)['tables']  # type: ignore[index]
            )
        except (MigrationError, sqlite3.Error):
            pass
        managed.discard(MIGRATION_TABLE)
        return tuple(sorted(managed))

    def _applied(self, conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
        if not _table_exists(conn, MIGRATION_TABLE):
            return {}
        return {
            row['version']: row
            for row in conn.execute(
                'SELECT version,name,checksum,applied_at,duration_ms '
                'FROM schema_migrations ORDER BY version'
            )
        }

    def plan(self) -> dict[str, object]:
        """Return applied, pending and drift without writing anything."""
        migrations = self.load_migrations()
        by_version = {migration.version: migration for migration in migrations}
        applied: dict[int, sqlite3.Row] = {}
        if self.db_path.exists():
            conn = _connect_readonly(self.db_path)
            try:
                applied = self._applied(conn)
            finally:
                conn.close()
        drift: list[dict[str, object]] = []
        for version, row in sorted(applied.items()):
            migration = by_version.get(version)
            if migration is None:
                drift.append(
                    {'version': version, 'issue': 'migration_file_missing', 'name': row['name']}
                )
            elif migration.checksum != row['checksum']:
                drift.append(
                    {
                        'version': version,
                        'issue': 'checksum_mismatch',
                        'name': row['name'],
                        'recorded': row['checksum'],
                        'current': migration.checksum,
                    }
                )
        pending = [
            migration for migration in migrations if migration.version not in applied
        ]
        return {
            'db_path': str(self.db_path),
            'exists': self.db_path.exists(),
            'applied': [
                {
                    'version': version,
                    'name': row['name'],
                    'checksum': row['checksum'],
                    'applied_at': row['applied_at'],
                }
                for version, row in sorted(applied.items())
            ],
            'pending': [
                {'version': migration.version, 'name': migration.name}
                for migration in pending
            ],
            'drift': drift,
            '_pending': pending,
        }

    # ---------------------------------------------------------------- inspecting

    def inspect(self) -> dict[str, object]:
        """Classify the database without writing to it."""
        result: dict[str, object] = {
            'db_path': str(self.db_path),
            'exists': self.db_path.exists(),
            'classification': 'missing',
            'detail': 'database file does not exist',
            'matched_version': None,
            'differences': [],
            'applied': [],
            'pending': [],
            'drift': [],
            'schema_fingerprint': None,
            'expected_fingerprint': None,
        }
        if not self.db_path.exists():
            return result
        try:
            conn = _connect_readonly(self.db_path)
        except sqlite3.Error as exc:
            result['classification'] = 'unknown_or_drifted'
            result['detail'] = f'cannot open database read-only: {exc}'
            return result
        try:
            objects = [
                row['type']
                for row in conn.execute(
                    "SELECT type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                )
            ]
            tables = user_tables(conn)
            if not objects:
                result['classification'] = 'empty'
                result['detail'] = 'database file contains no user objects'
                return result
            if not tables:
                result['classification'] = 'unknown_or_drifted'
                result['detail'] = (
                    'database contains no tables but has other objects: '
                    + ', '.join(sorted(objects))
                )
                return result
            description = describe_schema(conn)
            result['schema_fingerprint'] = fingerprint(description)
            if MIGRATION_TABLE in tables:
                plan = self.plan()
                result['applied'] = plan['applied']
                result['pending'] = plan['pending']
                result['drift'] = plan['drift']
                if plan['drift']:
                    result['classification'] = 'unknown_or_drifted'
                    result['detail'] = 'applied migration checksum or file drift'
                    return result
                applied_versions = [item['version'] for item in plan['applied']]
                if not applied_versions:
                    result['classification'] = 'unknown_or_drifted'
                    result['detail'] = (
                        'schema_migrations is present but records no applied version'
                    )
                    return result
                expected = self.manifest(max(applied_versions))
                differences = diff_schema(
                    self._without_version_table(description),
                    self._without_version_table(expected),
                )
                result['differences'] = differences
                result['expected_fingerprint'] = fingerprint(expected)
                if differences:
                    result['classification'] = 'unknown_or_drifted'
                    result['detail'] = 'schema does not match the recorded version'
                    return result
                result['classification'] = 'versioned'
                result['detail'] = f'schema matches version {max(applied_versions)}'
                result['matched_version'] = max(applied_versions)
                return result
            closest: tuple[int, list[str]] | None = None
            # A legacy database has no version table by definition, so it is
            # excluded from the structural comparison on both sides.
            comparable = self._without_version_table(description)
            # Ascending order: adopt the earliest state the database is
            # structurally compatible with, so declared data migrations that
            # followed it still run. They are written to be idempotent, so a
            # database that is already past them is unaffected.
            for version, profile in self._profiles():
                differences = diff_schema(
                    comparable, self._without_version_table(profile)
                )
                if not differences:
                    result['classification'] = 'recognized_legacy'
                    result['matched_version'] = version
                    result['detail'] = (
                        f'schema exactly matches version {version} but the database '
                        'has no version records'
                    )
                    result['expected_fingerprint'] = fingerprint(profile)
                    return result
                if closest is None or len(differences) < len(closest[1]):
                    closest = (version, differences)
            result['classification'] = 'unknown_or_drifted'
            if closest is not None:
                result['differences'] = closest[1]
                result['detail'] = (
                    'no registered schema profile matches; closest is version '
                    f'{closest[0]} with {len(closest[1])} difference(s)'
                )
            else:
                result['detail'] = 'no registered schema profile matches'
            return result
        finally:
            conn.close()

    # ------------------------------------------------------------------- applying

    def apply(
        self,
        *,
        allow_protected: bool = False,
        dry_run: bool = False,
    ) -> dict[str, object]:
        self._guard_protected(allow_protected)
        inspection = self.inspect()
        classification = inspection['classification']
        if classification == 'missing':
            raise MigrationError(
                f'database not found: {self.db_path}; run "init" for a new database'
            )
        if classification == 'empty':
            raise MigrationError(
                f'database is empty: {self.db_path}; run "init" to create the schema'
            )
        if classification != 'versioned':
            raise MigrationError(
                'database is not initialized for migrations '
                f'({classification}): {inspection["detail"]}; '
                'run "baseline" for a known legacy database or "init" for a new one'
            )
        if not self._has_mode_marker():
            raise MigrationError(
                'database has no workspace_mode marker: baseline was interrupted '
                'before adopting it; run "baseline" again to finish adoption'
            )
        plan = self.plan()
        pending: list[Migration] = plan['_pending']  # type: ignore[assignment]
        if plan['drift']:
            raise MigrationError(f'checksum or file drift detected: {plan["drift"]}')
        if not pending or dry_run:
            return {
                'db_path': str(self.db_path),
                'dry_run': dry_run,
                'applied': [],
                'pending': plan['pending'],
                'backup_path': None,
                'report_path': None,
                'ok': True,
            }
        with startup_gate(
            self.db_path, busy_detail='另一个进程正在启动该数据库，无法开始迁移'
        ), _MaintenanceLock(self.db_path):
            self._assert_not_in_use()
            return self._run(pending, backup=True)

    def _claim_target_file(self, classification: str):
        """Create the target exclusively, or capture what we must restore.

        Returns ``(identity, original)``. ``identity`` is the ``(st_dev, st_ino)``
        of the file this call may clean up - read from the *open descriptor* for a
        file it created, and from the same descriptor used to read a pre-existing
        empty file. ``original`` is the exact byte content of that file, or
        ``None`` when the file did not exist.
        """
        if classification == 'empty':
            # One descriptor for both identity and bytes: a path swap between a
            # stat() and a separate read_bytes() could otherwise pair one file's
            # content with another file's inode.
            with open(self.db_path, 'rb') as stream:
                stat = os.fstat(stream.fileno())
                original = stream.read()
            return (stat.st_dev, stat.st_ino), original
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(
                str(self.db_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
        except FileExistsError as exc:
            raise MigrationError(
                '另一进程在此期间创建了该数据库文件；请重新执行 inspect 后重试'
            ) from exc
        try:
            # fstat on the descriptor identifies the file this call created even if
            # somebody swaps the path immediately afterwards.
            stat = os.fstat(handle)
        finally:
            os.close(handle)
        return (stat.st_dev, stat.st_ino), None

    def _release_target_file(self, identity, original) -> None:
        """Undo what *this* call created, and only that.

        A failed ``init`` must not leave a half-created schema behind, and must
        never destroy a file another process produced. Ownership is proven on an
        open descriptor before anything is touched (including WAL sidecars); if
        that cannot be proven the cleanup stops and reports, leaving the file for
        manual recovery. Restoring original bytes is done through that same
        descriptor, so a path swap cannot redirect the write. POSIX has no
        portable "unlink by descriptor", so the final unlink of a file we created
        is still path based: all project processes honour ``startup_gate``, and a
        non-cooperative replacement after the descriptor check remains a residual
        limitation that must be resolved manually.
        """
        def foreign() -> MigrationError:
            return MigrationError(
                '初始化失败，但数据库文件已不属于本次操作（可能被其他进程替换）；'
                f'请人工检查 {self.db_path}，未做任何清理'
            )

        try:
            handle = os.open(str(self.db_path), os.O_WRONLY)
        except FileNotFoundError:  # pragma: no cover - already gone
            return
        try:
            stat = os.fstat(handle)
            if identity is None or (stat.st_dev, stat.st_ino) != identity:
                raise foreign()
            for suffix in ('-wal', '-shm'):
                Path(str(self.db_path) + suffix).unlink(missing_ok=True)
            if original is None:
                # Re-prove the path immediately before the destructive unlink.
                current = self.db_path.stat()
                if (current.st_dev, current.st_ino) != identity:
                    raise foreign()
                self.db_path.unlink(missing_ok=True)
            else:
                os.ftruncate(handle, 0)
                remaining = memoryview(original)
                while remaining:
                    remaining = remaining[os.write(handle, remaining):]
        finally:
            os.close(handle)

    def init(
        self,
        *,
        mode: str,
        allow_protected: bool = False,
    ) -> dict[str, object]:
        """Create a brand new database from the migration history."""
        self._guard_protected(allow_protected)
        self._require_mode(mode)
        # The gate must cover the classification *and* the file creation: two
        # processes that both saw "missing" before taking it would otherwise both
        # believe they created the file, and the loser's cleanup would delete the
        # winner's freshly initialised database.
        with startup_gate(
            self.db_path, busy_detail='另一个进程正在启动该数据库，无法初始化'
        ), _MaintenanceLock(self.db_path):
            inspection = self.inspect()
            if inspection['classification'] not in ('missing', 'empty'):
                raise MigrationError(
                    f'init only accepts a missing or empty database, not '
                    f'{inspection["classification"]}: {inspection["detail"]}'
                )
            created_identity, original = self._claim_target_file(
                inspection['classification']
            )
            try:
                report = self._run(
                    self.load_migrations(),
                    backup=False,
                    expect_version_table=False,
                    fresh=True,
                )
                conn = _connect(self.db_path)
                try:
                    conn.execute('PRAGMA journal_mode=WAL')
                finally:
                    conn.close()
                self._write_mode_marker(mode)
                verification = self.verify()
                if not verification['ok']:
                    raise MigrationError(
                        'database was created but verification failed: '
                        f'{verification["problems"]}'
                    )
            except Exception:
                self._release_target_file(created_identity, original)
                raise
        report['mode'] = mode
        report['verification'] = {'ok': True}
        return report

    def baseline(
        self,
        *,
        mode: str,
        allow_protected: bool = False,
    ) -> dict[str, object]:
        """Adopt a legacy database, or finish an interrupted adoption.

        Two starting states are accepted:

        * ``recognized_legacy`` - the schema exactly matches a registered
          historical profile and there are no version records yet;
        * ``versioned`` **without** a ``workspace_mode`` marker - a previous
          baseline committed its version records (or some migrations) and then
          stopped. Re-running baseline finishes the claim instead of leaving a
          database that looks versioned but cannot start.
        """
        self._guard_protected(allow_protected)
        self._require_mode(mode)
        inspection = self.inspect()
        classification = inspection['classification']
        resume = False
        if classification == 'recognized_legacy':
            version = int(inspection['matched_version'])
        elif classification == 'versioned' and not self._has_mode_marker():
            version = max(
                (item['version'] for item in inspection['applied']), default=0
            )
            resume = True
        else:
            raise MigrationError(
                'baseline requires a database that exactly matches a registered '
                f'legacy profile; got {classification}: {inspection["detail"]}'
                + (
                    f'; differences: {inspection["differences"]}'
                    if inspection['differences']
                    else ''
                )
            )
        integrity = _integrity(self.db_path)
        self._verify_database(integrity)
        # Environment identity is validated before anything is written: a
        # conflicting marker or a demo/real data mix must leave no version rows,
        # no seeded brands and no other migration side effect behind.
        self._require_environment(mode, action='baseline')
        with startup_gate(
            self.db_path, busy_detail='另一个进程正在启动该数据库，无法认领'
        ), _MaintenanceLock(self.db_path):
            self._assert_not_in_use()
            # Re-inspect under the maintenance lock: the exact profile must still
            # match, and nothing may have been written in between.
            locked = self.inspect()
            if resume:
                if locked['classification'] != 'versioned' or self._has_mode_marker():
                    raise MigrationError(
                        'database changed while waiting for the maintenance lock: '
                        f'{locked["classification"]}'
                    )
            elif (
                locked['classification'] != 'recognized_legacy'
                or locked['matched_version'] != version
            ):
                raise MigrationError(
                    'database no longer matches the adopted legacy profile: '
                    f'{locked["classification"]} {locked["differences"]}'
                )
            # Re-check the environment under the lock so nothing can change
            # between the read-only check and the first write.
            self._require_environment(mode, action='baseline')
            backup: Path | None = None
            recorded: list[int] = []
            conn = _connect(self.db_path)
            try:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    # Final check inside the write transaction: this closes the
                    # race window completely.
                    problems = adoption_problems(conn, mode)
                    if problems:
                        raise MigrationError(
                            'environment identity changed during baseline: '
                            + '; '.join(str(problem['detail']) for problem in problems)
                        )
                    has_records = _table_exists(conn, MIGRATION_TABLE)
                    if not resume:
                        # Third structural proof, now under the write lock: the
                        # database must still equal the profile exactly and have
                        # no version table.
                        if has_records:
                            raise MigrationError(
                                'schema_migrations appeared while adopting; refusing '
                                'to re-register versions'
                            )
                        actual = describe_schema(conn)
                        differences = diff_schema(
                            self._without_version_table(actual),
                            self._without_version_table(self.manifest(version)),
                        )
                        if differences:
                            raise MigrationError(
                                'schema drifted while adopting: '
                                + '; '.join(differences[:5])
                            )
                        # No DDL before the backup: the version table is created
                        # below, after _backup(), so "backup before the first
                        # write" is true even inside this transaction.
                    else:
                        # Resuming is a write too: the recorded versions and the
                        # actual structure must still agree before anything is
                        # committed, otherwise a drifted database would get a
                        # workspace_mode it can never pass verify() with.
                        if not has_records:
                            raise MigrationError(
                                'schema_migrations disappeared while resuming adoption'
                            )
                        recorded_mode, _ = read_marker(conn)
                        if recorded_mode is not None:
                            raise MigrationError(
                                'workspace_mode appeared while resuming; the database '
                                'is already claimed'
                            )
                        # The version table shape is part of the proof: check it
                        # before the backup so a malformed table cannot leave a
                        # backup behind either.
                        _verify_schema_migrations(conn)
                        self._prove_recorded_structure(conn)
                    # Every pre-write check has passed. Take the backup now,
                    # inside the write transaction and strictly before the
                    # first DDL/DML: a rejected adoption leaves neither a
                    # version row nor a backup file behind.
                    backup = self._backup()
                    if not resume:
                        _create_version_table(conn)
                        _verify_schema_migrations(conn)
                    stamp = _utc_now()
                    present = {
                        row[0]
                        for row in conn.execute('SELECT version FROM schema_migrations')
                    }
                    for migration in self.load_migrations():
                        if migration.version > version:
                            continue
                        if migration.version in present:
                            continue
                        conn.execute(
                            'INSERT INTO schema_migrations '
                            '(version,name,checksum,applied_at,duration_ms) '
                            'VALUES (?,?,?,?,?)',
                            (
                                migration.version,
                                migration.name,
                                migration.checksum,
                                stamp,
                                0,
                            ),
                        )
                        recorded.append(migration.version)
                    conn.execute('COMMIT')
                except Exception:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                    raise
            finally:
                conn.close()
            pending = self.plan()['_pending']  # type: ignore[assignment]
            report = (
                self._run(pending, backup=True)
                if pending
                else {'applied': [], 'ok': True}
            )
            # WAL is configured only by explicit lifecycle operations, never per
            # connection; init and baseline are those operations.
            conn = _connect(self.db_path)
            try:
                conn.execute('PRAGMA journal_mode=WAL')
            finally:
                conn.close()
            self._write_mode_marker(mode)
            verification = self.verify()
            if not verification['ok']:
                raise MigrationError(
                    'database was adopted but verification failed: '
                    f'{verification["problems"]}; backup kept at {backup}'
                )
        return {
            'db_path': str(self.db_path),
            'baseline_version': version,
            'resumed': resume,
            'recorded': recorded,
            'backup_path': str(backup) if backup else None,
            'mode': mode,
            'applied': report.get('applied', []),
            'verification': {'ok': True},
            'ok': True,
        }

    def _prove_recorded_structure(self, conn: sqlite3.Connection) -> None:
        """Prove that committed versions and the live schema still agree.

        Used when resuming an interrupted baseline: the version table already
        exists, so the structural claim is "the database is exactly the manifest
        of its recorded versions". A missing file, a changed checksum, an
        unrecorded file inside the recorded range or any schema difference aborts
        the adoption before ``workspace_mode`` is written.
        """
        rows = conn.execute(
            'SELECT version, name, checksum FROM schema_migrations ORDER BY version'
        ).fetchall()
        if not rows:
            raise MigrationError(
                'schema_migrations is empty; this is not a resumable adoption'
            )
        migrations = self.load_migrations()
        known = {migration.version: migration for migration in migrations}
        for row in rows:
            version, name, checksum = row[0], row[1], row[2]
            migration = known.get(version)
            if migration is None:
                raise MigrationError(
                    f'version {version} ({name}) is recorded but no migration file '
                    'defines it'
                )
            if migration.name != name:
                raise MigrationError(
                    f'version {version} is recorded as {name!r} but the file is '
                    f'{migration.name!r}'
                )
            if migration.checksum != checksum:
                raise MigrationError(
                    f'version {version} checksum is {checksum[:12]}… but the file '
                    f'now hashes to {migration.checksum[:12]}…'
                )
        versions = [row[0] for row in rows]
        if versions != sorted(set(versions)):  # pragma: no cover - PK enforces this
            raise MigrationError(f'version records are not strictly ascending: {versions}')
        highest = versions[-1]
        # The recorded versions must be the *complete* prefix of the file
        # sequence. A gap means a data migration (for example 0003, which
        # backfills questions.is_mock) was never proven to run; registering it
        # silently would claim work that never happened.
        prefix = [
            migration.version
            for migration in migrations
            if migration.version <= highest
        ]
        if versions != prefix:
            missing = sorted(set(prefix) - set(versions))
            raise MigrationError(
                'version records are not a complete prefix of the migration files: '
                f'recorded {versions}, expected {prefix}'
                + (f'; missing {missing}' if missing else '')
            )
        actual = describe_schema(conn)
        differences = diff_schema(
            self._without_version_table(actual),
            self._without_version_table(self.manifest(highest)),
        )
        if differences:
            raise MigrationError(
                f'database does not match its recorded versions up to {highest}: '
                + '; '.join(differences[:5])
            )

    def _run(
        self,
        pending: Sequence[Migration],
        *,
        backup: bool,
        expect_version_table: bool = True,
        fresh: bool = False,
    ) -> dict[str, object]:
        started_at = _utc_now()
        backup_path = self._backup() if backup else None
        applied: list[dict[str, object]] = []
        before_report: dict[str, object] = {}
        before_snapshot: dict = {}
        failure: Exception | None = None
        failed_stage: str | None = None
        failed_version: int | None = None
        try:
            if self.db_path.exists():
                conn = _connect(self.db_path)
                try:
                    before_snapshot = snapshot_tables(
                        conn, self._protected_tables(conn)
                    )
                    before_report = report_of(before_snapshot)
                finally:
                    conn.close()
            for migration in pending:
                applied.append(
                    self._apply_one(
                        migration, expect_version_table=expect_version_table
                    )
                )
        except Exception as exc:  # noqa: BLE001 - recorded then re-raised
            failure = exc
            if isinstance(exc, MigrationStageError):
                failed_stage = exc.stage
                failed_version = exc.version
            else:
                failed_stage = 'prepare'

        after_report: dict[str, object] = {}
        schema: dict[str, object] = {}
        integrity: dict[str, object] = {}
        post_commit_problems: list[str] = []
        if self.db_path.exists():
            conn = _connect_readonly(self.db_path)
            try:
                schema = describe_schema(conn)
                # Pin the column set to the before-state: adding a column is a
                # schema change, not a data change, and must not make the report
                # claim that a table's content moved.
                after_report = report_of(
                    snapshot_tables(
                        conn,
                        self._protected_tables(conn),
                        columns_override={
                            table: item.columns
                            for table, item in before_snapshot.items()
                        },
                    )
                )
            finally:
                conn.close()
            integrity = _integrity(self.db_path)
            if integrity.get('integrity_check') != 'ok':
                post_commit_problems.append(
                    f'integrity_check: {integrity.get("integrity_check")}'
                )
            if integrity.get('foreign_key_violations'):
                post_commit_problems.append(
                    f'foreign_key_check: {integrity.get("foreign_key_violations")}'
                )

        changed_tables = sorted(
            table
            for table in before_report
            if before_report[table] != after_report.get(table)
        )
        # A table created by this run only counts when it actually got rows;
        # an empty new table is a schema change, checked by the schema verifier.
        changed_tables += sorted(
            table
            for table, snapshot in after_report.items()
            if table not in before_report and snapshot['count']
        )
        declared_tables = sorted(
            {
                rule.table
                for migration in pending
                for rule in MUTATIONS.get(migration.version, ())
            }
        )
        undeclared_changes = (
            []
            if fresh
            else [table for table in changed_tables if table not in declared_tables]
        )
        if undeclared_changes:
            # The pre-commit gate should already have rolled this back; this is a
            # safety net so a report can never claim success while its own
            # validation says otherwise.
            post_commit_problems.append(
                'undeclared data changes: ' + ', '.join(undeclared_changes)
            )
        report: dict[str, object] = {
            'schema_version': 1,
            'db_path': str(self.db_path),
            'started_at': started_at,
            'finished_at': _utc_now(),
            'backup_path': str(backup_path) if backup_path else None,
            'applied': applied,
            'pending_after': [],
            'integrity': integrity,
            'identity': {
                'before': before_report,
                'after': after_report,
                'changed_tables': changed_tables,
                'declared_changes': declared_tables,
            },
            'validation': {
                'checked_before_commit': True,
                'identity_consistent': not undeclared_changes,
            },
            'schema': schema,
            'ok': failure is None and not post_commit_problems,
        }
        if post_commit_problems:
            report['post_commit_problems'] = post_commit_problems

        if failure is not None:
            cause = failure.cause if isinstance(failure, MigrationStageError) else failure
            report['error'] = f'{type(cause).__name__}: {cause}'
            report['failed_stage'] = failed_stage
            report['failed_version'] = failed_version
            report['report_path'] = str(self._write_report(report, 'failed'))
            raise MigrationError(
                f'migration failed at stage {failed_stage} '
                f'(version {failed_version}): {cause}; backup kept at {backup_path}'
            ) from failure

        if post_commit_problems:
            report['error'] = 'post-commit checks failed: ' + '; '.join(post_commit_problems)
            report['report_path'] = str(self._write_report(report, 'failed'))
            raise MigrationError(
                'migration committed but post-commit checks failed: '
                f'{post_commit_problems}; backup kept at {backup_path}'
            )

        report['pending_after'] = self.plan()['pending']
        report['report_path'] = str(self._write_report(report, 'apply'))
        return report

    def _apply_one(
        self, migration: Migration, *, expect_version_table: bool = True
    ) -> dict[str, object]:
        conn = _connect(self.db_path)
        try:
            started = time.monotonic()
            stage = 'lock'
            try:
                conn.execute('BEGIN IMMEDIATE')
                stage = 'apply'
                # Re-read inside the write lock: a concurrent process that applied
                # this version first is detected here, not only via plan().
                has_version_table = _table_exists(conn, MIGRATION_TABLE)
                if expect_version_table and not has_version_table:
                    raise MigrationError(
                        'schema_migrations is missing; run "init" or "baseline" '
                        'before applying migrations'
                    )
                recorded = (
                    conn.execute(
                        'SELECT checksum FROM schema_migrations WHERE version=?',
                        (migration.version,),
                    ).fetchone()
                    if has_version_table
                    else None
                )
                if recorded is not None:
                    if recorded['checksum'] != migration.checksum:
                        raise MigrationError(
                            f'version {migration.version} is already applied '
                            'with a different checksum'
                        )
                    conn.execute('ROLLBACK')
                    return {
                        'version': migration.version,
                        'name': migration.name,
                        'skipped': True,
                        'validation': None,
                    }
                rules = MUTATIONS.get(migration.version, ())
                # Baseline protection snapshot is taken inside the write
                # transaction so it can only observe the state this migration
                # starts from.
                baseline = snapshot_tables(
                    conn, self._protected_tables(conn), rules
                )
                for statement in migration.statements:
                    conn.execute(statement)
                verifier = VERIFIERS.get(migration.version)
                if verifier is not None:
                    verifier(conn)
                stage = 'validate'
                validation = self._validate_before_commit(conn, baseline, rules)
                stage = 'commit'
                duration_ms = int((time.monotonic() - started) * 1000)
                if not _table_exists(conn, MIGRATION_TABLE):
                    _create_version_table(conn)
                conn.execute(
                    'INSERT INTO schema_migrations '
                    '(version,name,checksum,applied_at,duration_ms) VALUES (?,?,?,?,?)',
                    (
                        migration.version,
                        migration.name,
                        migration.checksum,
                        _utc_now(),
                        duration_ms,
                    ),
                )
                conn.execute('COMMIT')
            except Exception as exc:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise MigrationStageError(stage, migration.version, exc) from exc
        finally:
            conn.close()
        return {
            'version': migration.version,
            'name': migration.name,
            'checksum': migration.checksum,
            'duration_ms': duration_ms,
            'skipped': False,
            'validation': validation,
        }

    def _validate_before_commit(
        self,
        conn: sqlite3.Connection,
        baseline: dict,
        rules: Iterable[ChangeRule],
    ) -> dict[str, object]:
        """Gate the commit on integrity, foreign keys and full-record content."""
        integrity = _integrity_on(conn)
        self._verify_database(integrity)
        # Snapshot the before-state tables *plus* anything the migration created:
        # a brand new table must be empty unless the version declares its rows.
        tables = sorted((set(baseline) | set(user_tables(conn))) - {MIGRATION_TABLE})
        # Reuse the before-state predicate keys: the migration may have changed
        # the column the predicate filters on. Column sets are pinned to the
        # before-state so an added column is not mistaken for a data change.
        current = snapshot_tables(
            conn,
            tables,
            rules,
            masked_keys={table: item.predicate_keys for table, item in baseline.items()},
            columns_override={
                table: item.columns for table, item in baseline.items()
            },
        )
        problems = validate_data(baseline, current, rules, conn=conn)
        if problems:
            raise MigrationError('data protection failed: ' + '; '.join(problems))
        changes = {
            table: scalar_diff(baseline[table], current[table])
            for table in sorted(baseline)
        }
        return {
            'integrity': integrity,
            'identity_tables': len(current),
            'data_changes': {
                table: counts
                for table, counts in changes.items()
                if any(counts.values())
            },
        }

    # ------------------------------------------------------------------ verifying

    def verify(self) -> dict[str, object]:
        """Read-only check that the database reached the current target schema."""
        problems: list[dict[str, object]] = []
        result: dict[str, object] = {
            'ok': False,
            'db_path': str(self.db_path),
            'applied': [],
            'pending': [],
            'drift': [],
            'integrity': {},
            'identity': {},
            'schema_checks': [],
            'schema_differences': [],
            'problems': problems,
            'target_version': self.target_version,
        }
        if not self.db_path.exists():
            problems.append(
                {'stage': 'open', 'detail': f'database not found: {self.db_path}'}
            )
            return result
        try:
            plan = self.plan()
        except (MigrationError, OSError, sqlite3.Error) as exc:
            problems.append({'stage': 'plan', 'detail': f'{type(exc).__name__}: {exc}'})
            return result

        result['applied'] = plan['applied']
        result['pending'] = plan['pending']
        result['drift'] = plan['drift']
        if plan['drift']:
            problems.append(
                {
                    'stage': 'checksum',
                    'detail': 'applied migration checksum or file drift',
                    'drift': plan['drift'],
                }
            )
        for item in plan['applied']:
            checksum = item['checksum']
            if (
                not isinstance(checksum, str)
                or len(checksum) != 64
                or any(character not in '0123456789abcdef' for character in checksum)
            ):
                problems.append(
                    {
                        'stage': 'identity',
                        'detail': f'version {item["version"]} has an invalid checksum record',
                    }
                )

        conn: sqlite3.Connection | None = None
        try:
            conn = _connect_readonly(self.db_path)
            if not _table_exists(conn, MIGRATION_TABLE):
                problems.append(
                    {
                        'stage': 'not_initialized',
                        'detail': 'schema_migrations is missing; run "init" or "baseline"',
                    }
                )
            else:
                # The business-schema diff excludes the version table, so prove
                # that table separately here. Otherwise a composite PK or an
                # extra unique index could hide from verify() and preflight().
                try:
                    _verify_schema_migrations(conn)
                except MigrationError as exc:
                    problems.append(
                        {'stage': 'version_table', 'detail': str(exc)}
                    )
                if plan['pending']:
                    problems.append(
                        {
                            'stage': 'pending',
                            'detail': 'migrations are not applied yet',
                            'pending': plan['pending'],
                        }
                    )
                actual = describe_schema(conn)
                try:
                    expected = self.manifest()
                except (MigrationError, sqlite3.Error) as exc:
                    problems.append(
                        {'stage': 'schema', 'detail': f'migration files: {exc}'}
                    )
                    expected = {'tables': {}, 'views': {}}
                differences = diff_schema(
                    self._without_version_table(actual),
                    self._without_version_table(expected),
                )
                result['schema_differences'] = differences
                result['schema_fingerprint'] = fingerprint(actual)
                result['expected_fingerprint'] = fingerprint(expected)
                if differences:
                    problems.append(
                        {
                            'stage': 'schema',
                            'detail': 'schema does not match the migration target',
                            'differences': differences,
                        }
                    )
            integrity = _integrity_on(conn)
            result['integrity'] = integrity
            if integrity.get('integrity_check') != 'ok':
                problems.append(
                    {
                        'stage': 'integrity_check',
                        'detail': str(integrity.get('integrity_check')),
                    }
                )
            if integrity.get('foreign_key_violations'):
                problems.append(
                    {
                        'stage': 'foreign_key_check',
                        'detail': integrity['foreign_key_violations'],
                    }
                )
            result['identity'] = report_of(
                snapshot_tables(conn, self._protected_tables(conn))
            )
            mode = self._read_mode_marker(conn)
            result['mode'] = mode
            # Environment identity belongs to "is this database usable", so
            # verify checks the marker and the record-level consistency against
            # the recorded mode. preflight adds "does it match the requested
            # mode"; that is the only difference between the two.
            if mode is None:
                _, marker_issues = read_marker(conn)
                problems.extend(marker_issues or [
                    {'stage': 'mode', 'detail': 'workspace_mode marker is missing'}
                ])
            else:
                problems.extend(data_problems(conn, mode))
            for item in plan['applied']:
                version = item['version']
                verifier = VERIFIERS.get(version)
                if verifier is None:
                    continue
                try:
                    verifier(conn)
                except (MigrationError, sqlite3.Error) as exc:
                    result['schema_checks'].append(
                        {'version': version, 'ok': False, 'detail': str(exc)}
                    )
                    problems.append({'stage': f'verifier:{version}', 'detail': str(exc)})
                else:
                    result['schema_checks'].append({'version': version, 'ok': True})
        except (OSError, sqlite3.Error) as exc:
            problems.append({'stage': 'read', 'detail': f'{type(exc).__name__}: {exc}'})
        finally:
            if conn is not None:
                conn.close()

        result['ok'] = not problems
        return result

    def check(self) -> dict[str, object]:
        """Dry pre-flight of migration files and of the database, if any."""
        problems: list[dict[str, object]] = []
        try:
            migrations = self.load_migrations()
        except MigrationError as exc:
            return {'ok': False, 'problems': [{'stage': 'files', 'detail': str(exc)}]}
        plan = self.plan()
        plan.pop('_pending', None)
        inspection = self.inspect()
        if plan['drift']:
            problems.append({'stage': 'checksum', 'detail': plan['drift']})
        if inspection['classification'] == 'unknown_or_drifted':
            problems.append(
                {
                    'stage': 'schema',
                    'detail': inspection['detail'],
                    'differences': inspection['differences'],
                }
            )
        manifest_fingerprint = None
        try:
            manifest_fingerprint = fingerprint(self.manifest())
        except (MigrationError, sqlite3.Error) as exc:
            problems.append({'stage': 'files', 'detail': str(exc)})
        return {
            'ok': not problems,
            'db_path': str(self.db_path),
            'manifest_fingerprint': manifest_fingerprint,
            'migrations': [
                {'version': item.version, 'name': item.name} for item in migrations
            ],
            'pending': plan['pending'],
            'drift': plan['drift'],
            'classification': inspection['classification'],
            'problems': problems,
        }

    # -------------------------------------------------------------------- helpers

    def _require_mode(self, mode: str) -> None:
        if mode not in VALID_MODES:
            raise MigrationError(
                f'mode must be one of {VALID_MODES}, not {mode!r}'
            )

    def _has_mode_marker(self) -> bool:
        if not self.db_path.exists():
            return False
        conn = _connect_readonly(self.db_path)
        try:
            recorded, _ = read_marker(conn)
        finally:
            conn.close()
        return recorded is not None

    def _require_environment(self, mode: str, *, action: str) -> None:
        """Read-only identity gate used before any write of ``action``."""
        self._require_mode(mode)
        conn = _connect_readonly(self.db_path)
        try:
            problems = adoption_problems(conn, mode)
        finally:
            conn.close()
        if problems:
            raise MigrationError(
                f'{action} refused: environment identity does not match mode '
                f'{mode!r}: ' + '; '.join(str(p['detail']) for p in problems)
            )

    def _read_mode_marker(self, conn: sqlite3.Connection) -> str | None:
        recorded, _ = read_marker(conn)
        return recorded

    def _write_mode_marker(self, mode: str) -> None:
        """Record the workspace mode once, validating the real data first."""
        self._require_mode(mode)
        conn = _connect(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                if not table_exists(conn, 'runtime_state'):
                    raise MigrationError(
                        'runtime_state is missing; the database is not at the target schema'
                    )
                row = conn.execute(
                    'SELECT value FROM runtime_state WHERE key=?', (MODE_KEY,)
                ).fetchone()
                if row is not None:
                    problems = marker_problems(conn, mode)
                    if problems:
                        raise MigrationError(
                            '; '.join(str(p['detail']) for p in problems)
                        )
                else:
                    conflicts = data_problems(conn, mode)
                    if conflicts:
                        raise MigrationError(
                            '已有数据与工作空间模式不一致，请使用新的独立数据库路径：'
                            + '; '.join(str(p['detail']) for p in conflicts)
                        )
                    conn.execute(
                        'INSERT INTO runtime_state VALUES(?,?)',
                        (MODE_KEY, json.dumps(mode)),
                    )
                conn.execute('COMMIT')
            except Exception:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()

    def _assert_not_in_use(self) -> None:
        """Refuse to migrate while the launcher or an independent worker runs."""
        from core.execution_lock import ExecutionBusy, ExecutionLock

        parent = self.db_path.resolve().parent
        for name, label in RUNTIME_LOCKS:
            lock_path = parent / name
            if not lock_path.exists():
                continue
            try:
                with ExecutionLock(lock_path):
                    pass
            except ExecutionBusy as exc:
                raise MigrationError(
                    f'{label}正在使用此数据库（{name} 被占用）；请先停止后再迁移'
                ) from exc

    def _backup(self) -> Path | None:
        if not self.db_path.exists():
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        target = self.backup_dir / f'{self.db_path.stem}-{_stamp()}-{uuid.uuid4().hex[:8]}.bak.db'
        source = _connect(self.db_path)
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        check = _integrity(target)
        if check['integrity_check'] != 'ok':
            target.unlink(missing_ok=True)
            raise MigrationError(
                f'backup integrity check failed: {check["integrity_check"]}'
            )
        return target

    def _verify_database(self, integrity: dict[str, object]) -> None:
        if integrity.get('integrity_check') != 'ok':
            raise MigrationError(
                f'integrity_check failed before commit: {integrity.get("integrity_check")}'
            )
        violations = integrity.get('foreign_key_violations') or []
        if violations:
            raise MigrationError(
                f'foreign_key_check failed before commit: {violations}'
            )

    def _guard_protected(self, allow_protected: bool) -> None:
        if self._is_protected() and not allow_protected:
            raise MigrationError(
                f'{self.db_path} is a protected production database; '
                'pass allow_protected=True only with explicit owner approval'
            )

    def _is_protected(self) -> bool:
        resolved = self.db_path.resolve()
        for directory in PROTECTED_DIRS:
            try:
                resolved.relative_to(directory.resolve())
            except ValueError:
                continue
            return True
        return False

    def _write_report(self, report: dict[str, object], kind: str) -> Path:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        stamp = _stamp()
        target = self.report_dir / f'{stamp}-{kind}.json'
        payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        target.write_text(payload + '\n', encoding='utf-8')
        (self.report_dir / f'latest-{kind}.json').write_text(
            payload + '\n', encoding='utf-8'
        )
        return target


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python -m workbench.migrations.runner',
        description='Inspect, initialise, adopt and migrate the SQLite schema.',
    )
    parser.add_argument(
        'command',
        choices=(
            'inspect',
            'status',
            'check',
            'verify',
            'preflight',
            'init',
            'baseline',
            'apply',
        ),
        help='action to run',
    )
    parser.add_argument('--db', required=True, help='path to the SQLite database')
    parser.add_argument('--versions-dir', default=None)
    parser.add_argument('--backup-dir', default=None)
    parser.add_argument('--report-dir', default=None)
    parser.add_argument(
        '--mode', choices=VALID_MODES, default=None, help='workspace identity'
    )
    parser.add_argument(
        '--dry-run', action='store_true', help='plan apply without writing'
    )
    parser.add_argument(
        '--allow-protected',
        action='store_true',
        help='allow a database under data/ (requires owner approval)',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    runner = MigrationRunner(
        arguments.db,
        versions_dir=arguments.versions_dir,
        backup_dir=arguments.backup_dir,
        report_dir=arguments.report_dir,
    )
    try:
        exit_code = 0
        if arguments.command == 'inspect':
            result: object = runner.inspect()
        elif arguments.command == 'status':
            plan = runner.plan()
            plan.pop('_pending', None)
            result = plan
        elif arguments.command == 'check':
            result = runner.check()
            exit_code = 0 if result['ok'] else 1
        elif arguments.command == 'verify':
            result = runner.verify()
            exit_code = 0 if result['ok'] else 1
        elif arguments.command == 'preflight':
            from .preflight import preflight_database

            if not arguments.mode:
                raise MigrationError('preflight requires --mode')
            result = preflight_database(
                runner.db_path,
                mode=arguments.mode,
                versions_dir=runner.versions_dir,
            )
            exit_code = 0 if result['ok'] else 1
        elif arguments.command == 'init':
            if not arguments.mode:
                raise MigrationError('init requires --mode')
            result = runner.init(
                mode=arguments.mode, allow_protected=arguments.allow_protected
            )
        elif arguments.command == 'baseline':
            if not arguments.mode:
                raise MigrationError('baseline requires --mode')
            result = runner.baseline(
                mode=arguments.mode, allow_protected=arguments.allow_protected
            )
        else:
            result = runner.apply(
                allow_protected=arguments.allow_protected,
                dry_run=arguments.dry_run,
            )
    except MigrationError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 1
    except (OSError, sqlite3.Error) as exc:
        print(
            json.dumps(
                {'ok': False, 'error': f'{type(exc).__name__}: {exc}'},
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
