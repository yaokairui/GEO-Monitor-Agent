"""Read-only startup gate for every application entry point.

``preflight`` never creates a directory, a database file, a version table or a
mode marker, and it never runs a migration. It answers one question: may this
process open this database in this mode right now?

Success semantics are deliberately layered on top of ``verify``:

* ``verify`` - the database is structurally at the migration target and
  internally consistent, judged against its own recorded workspace mode;
* ``preflight`` - everything ``verify`` requires **plus** the requested mode
  matching the recorded marker and the records;

so a passing preflight always implies a passing verify.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .environment import VALID_MODES, validate_environment
from .runner import MigrationRunner, _connect_readonly


def preflight_database(
    db_path: Path | str,
    *,
    mode: str,
    versions_dir: Path | str | None = None,
) -> dict[str, object]:
    """Return ``{'ok': bool, 'problems': [...]}`` without writing anything."""
    path = Path(db_path)
    result: dict[str, object] = {
        'ok': False,
        'db_path': str(path),
        'mode': mode,
        'classification': 'missing',
        'pending': [],
        'problems': [],
    }
    problems: list[dict[str, object]] = result['problems']  # type: ignore[assignment]
    if mode not in VALID_MODES:
        problems.append({'stage': 'mode', 'detail': f'unknown mode: {mode!r}'})
        return result
    if not path.exists():
        problems.append(
            {
                'stage': 'missing',
                'detail': f'database not found: {path}; run "init" first',
            }
        )
        return result

    runner = MigrationRunner(path, versions_dir=versions_dir)
    inspection = runner.inspect()
    result['classification'] = inspection['classification']
    if inspection['classification'] != 'versioned':
        problems.append(
            {
                'stage': 'schema',
                'detail': (
                    f'database is {inspection["classification"]}: '
                    f'{inspection["detail"]}'
                ),
                'differences': inspection['differences'],
            }
        )
        return result

    verification = runner.verify()
    result['pending'] = verification['pending']
    result['target_version'] = verification['target_version']
    result['schema_version'] = max(
        (item['version'] for item in verification['applied']), default=None
    )
    problems.extend(verification['problems'])

    conn = _connect_readonly(path)
    try:
        problems.extend(validate_environment(conn, mode))
    except sqlite3.Error as exc:
        problems.append({'stage': 'read', 'detail': f'{type(exc).__name__}: {exc}'})
    finally:
        conn.close()

    # verify already validated the recorded mode's data consistency; the shared
    # validator above additionally proves the *requested* mode matches.
    deduplicated: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for problem in problems:
        key = (str(problem.get('stage')), str(problem.get('detail')))
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(problem)
    result['problems'] = deduplicated
    result['ok'] = not deduplicated
    return result


def format_problems(result: dict[str, object]) -> str:
    problems = result.get('problems') or []
    return '; '.join(str(problem.get('detail', problem)) for problem in problems)
