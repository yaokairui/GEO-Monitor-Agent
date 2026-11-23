"""Forward-only SQLite migration infrastructure for the local workbench database.

Public entry points:

- ``MigrationRunner.inspect`` / ``verify`` / ``check`` are read-only.
- ``MigrationRunner.init`` creates a brand new database.
- ``MigrationRunner.baseline`` adopts a database whose schema exactly matches a
  registered historical profile.
- ``MigrationRunner.apply`` applies pending migrations to an initialised
  database only.

Application entry points must use
:func:`workbench.migrations.preflight.preflight_database` instead of migrating on
startup.
"""

from .errors import MigrationError, MigrationStageError
from .schema import describe_schema, fingerprint
from .sqlfile import Migration, load_migrations

__all__ = [
    'Migration',
    'MigrationError',
    'MigrationStageError',
    'describe_schema',
    'fingerprint',
    'load_migrations',
]
