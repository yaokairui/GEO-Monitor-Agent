"""Shared migration error types (kept separate to avoid import cycles)."""

from __future__ import annotations


class MigrationError(RuntimeError):
    """Raised when a migration cannot be applied safely."""


class MigrationStageError(MigrationError):
    """Failure tagged with the stage and version that produced it.

    ``stage`` is one of ``lock`` (write lock), ``apply`` (running SQL),
    ``validate`` (pre-commit integrity, foreign-key, schema or data checks) or
    ``commit`` (recording the version and committing). The wrapped exception
    stays available as ``cause``.
    """

    def __init__(self, stage: str, version: int, cause: Exception) -> None:
        super().__init__(f'{stage} failed for version {version}: {cause}')
        self.stage = stage
        self.version = version
        self.cause = cause
