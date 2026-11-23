"""Loading and splitting forward-only migration files.

Migration files are the single authoritative source of schema DDL. This module
only parses them; it never executes anything.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .errors import MigrationError

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VERSIONS_DIR = Path(__file__).resolve().parent / 'versions'
MIGRATION_PATTERN = re.compile(r'^(\d{4})_([a-z0-9_]+)\.sql$')
TRANSACTION_KEYWORDS = {'BEGIN', 'COMMIT', 'END', 'ROLLBACK', 'SAVEPOINT', 'RELEASE'}


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    checksum: str
    statements: tuple[str, ...]


def file_checksum(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _code_only(text: str) -> str:
    """Drop whole-line ``--`` comments so completeness checks see real SQL."""
    return '\n'.join(
        line for line in text.splitlines() if not line.strip().startswith('--')
    ).strip()


def _first_keyword(statement: str) -> str:
    for line in statement.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('--'):
            continue
        return stripped.split(None, 1)[0].upper().rstrip(';')
    return ''


def split_statements(sql: str, source: Path) -> tuple[str, ...]:
    """Split a migration file into complete statements.

    ``sqlite3.complete_statement`` is used instead of a naive ``;`` split so that
    string literals and trigger bodies stay intact. Migration files must not open
    their own transaction; the runner owns the transaction boundary.
    """
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines(keepends=True):
        buffer.append(line)
        candidate = ''.join(buffer)
        code = _code_only(candidate)
        if code and sqlite3.complete_statement(code):
            statement = candidate.strip()
            if statement:
                statements.append(statement)
            buffer = []
    tail = ''.join(buffer).strip()
    if _code_only(tail):
        raise MigrationError(f'{source.name} ends with an incomplete statement')
    for statement in statements:
        head = _first_keyword(statement)
        if head in TRANSACTION_KEYWORDS:
            raise MigrationError(
                f'{source.name} must not control transactions itself ({head})'
            )
    return tuple(statements)


def load_migrations(versions_dir: Path | str) -> list[Migration]:
    directory = Path(versions_dir)
    if not directory.is_dir():
        raise MigrationError(f'migration directory not found: {directory}')
    migrations: list[Migration] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        match = MIGRATION_PATTERN.match(path.name)
        if match is None:
            raise MigrationError(
                f'{path.name} must match <4-digit version>_<snake_case name>.sql'
            )
        migrations.append(
            Migration(
                version=int(match.group(1)),
                name=match.group(2),
                path=path,
                checksum=file_checksum(path),
                statements=split_statements(
                    path.read_text(encoding='utf-8'), path
                ),
            )
        )
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise MigrationError(f'duplicate migration versions: {versions}')
    if versions != sorted(versions):
        raise MigrationError('migration files are not in ascending version order')
    return migrations
