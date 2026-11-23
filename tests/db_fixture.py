"""Explicit temporary database construction for tests.

``Store`` no longer creates a database, a directory or any schema object, so a
test that needs a workbench database must build one through the same boundary
production uses: the migration CLI. ``make_store`` is the drop-in replacement
for the old ``Store(tmp_path / 'x.db')`` pattern and is idempotent, so re-opening
an already initialised database is safe.

Every helper here only ever touches paths under ``tmp_path``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from workbench.migrations.runner import MigrationRunner
from workbench.store import Store

VERSIONS_DIR = Path(__file__).resolve().parents[1] / 'workbench' / 'migrations' / 'versions'
BASELINE_SQL = VERSIONS_DIR / '0002_workbench_baseline_schema.sql'
QUESTIONS_ANCHOR = (
    ' source TEXT,external_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,'
)


def has_version_table(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def init_database(path: Path | str, *, mode: str = 'real') -> Path:
    """Create (or confirm) a migrated database at ``path``."""
    target = Path(path)
    if has_version_table(target):
        return target
    MigrationRunner(
        target,
        backup_dir=target.parent / 'migration_backups',
        report_dir=target.parent / 'migration_reports',
    ).init(mode=mode)
    return target


def make_store(path: Path | str, *, mode: str = 'real') -> Store:
    """Return a Store backed by a freshly initialised temporary database."""
    return Store(init_database(path, mode=mode))


def legacy_ddl(*, inline_is_mock: bool = True) -> str:
    """DDL of the historical ``Store.SCHEMA`` shape, reproduced verbatim.

    The baseline migration deliberately omits ``questions.is_mock`` so that a
    fresh init and an adopted legacy database converge; older databases carried
    the column inline, which is what this helper reproduces.
    """
    text = BASELINE_SQL.read_text(encoding='utf-8')
    if inline_is_mock:
        text = text.replace(
            QUESTIONS_ANCHOR,
            ' is_mock INTEGER NOT NULL DEFAULT 0,\n' + QUESTIONS_ANCHOR,
        )
    return text


def create_legacy_database(
    path: Path | str,
    *,
    inline_is_mock: bool = True,
    with_runtime_state: bool = True,
) -> Path:
    """Build a database in the pre-migration shape (no version table)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    try:
        conn.executescript(legacy_ddl(inline_is_mock=inline_is_mock))
        if with_runtime_state:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS runtime_state('
                'key TEXT PRIMARY KEY,value TEXT NOT NULL)'
            )
        conn.commit()
    finally:
        conn.close()
    return target


def adopt_legacy(path: Path | str, *, mode: str = 'real') -> dict:
    """Baseline an existing legacy database through the migration boundary."""
    target = Path(path)
    return MigrationRunner(
        target,
        backup_dir=target.parent / 'migration_backups',
        report_dir=target.parent / 'migration_reports',
    ).baseline(mode=mode)
