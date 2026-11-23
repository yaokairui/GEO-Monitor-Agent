"""Cross-process coordination between application startup and migrations.

Two lock files per database, always acquired in the same order:

``startup.lock``
    The *gate*. An application holds it for the short window between "begin
    starting" and "runtime lock acquired"; a migration holds it for its whole
    duration. Whoever gets it first wins, so a startup that passed preflight can
    never overlap a migration that also passed its own checks.

``server.lock`` / ``worker.lock``
    Runtime ownership, held for the whole lifetime of a running launcher or
    worker. A migration checks them (never waits) after taking the gate.

``worker.lock`` is also what a maintenance write (``import``) takes: importing
rewrites business rows, so it must not interleave with a worker that is
processing batches.

Order is always gate -> runtime lock (application) or gate -> maintenance lock
-> runtime check (migration), so the two paths cannot deadlock.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .errors import MigrationError

STARTUP_LOCK = 'startup.lock'
SERVER_LOCK = 'server.lock'
WORKER_LOCK = 'worker.lock'
RUNTIME_LOCKS = ((SERVER_LOCK, '工作台服务'), (WORKER_LOCK, '独立 Worker'))


@contextmanager
def startup_gate(
    db_path: Path | str, *, busy_detail: str = '另一个进程正在启动或迁移该数据库'
) -> Iterator[Path]:
    """Exclusive gate shared by application startup and migrations."""
    from core.execution_lock import ExecutionBusy, ExecutionLock

    resolved = Path(db_path).resolve()
    lock_path = resolved.parent / STARTUP_LOCK
    lock = ExecutionLock(lock_path)
    try:
        lock.__enter__()
    except ExecutionBusy as exc:
        raise MigrationError(busy_detail) from exc
    try:
        yield lock_path
    finally:
        lock.__exit__(None, None, None)


def runtime_lock(path: Path | str):
    """Return an unentered runtime lock; the caller owns enter/exit."""
    from core.execution_lock import ExecutionLock

    return ExecutionLock(path)


@contextmanager
def maintenance_write(db_path: Path | str, *, busy_detail: str) -> Iterator[None]:
    """Exclusive maintenance write (history import).

    Import rewrites questions/observations/evidence/assets in many small
    transactions, so it must not interleave with anything else that writes:

    * ``server.lock`` - the launcher's API also writes (batches, facts, assets),
      so ``serve --no-worker`` is **not** read-only;
    * ``worker.lock`` - a worker is processing batches.

    Both are probed non-blocking, then ``worker.lock`` is held for the duration so
    a worker cannot start mid-import. The caller must already hold
    :func:`startup_gate`; the order gate -> runtime lock is the launcher's order,
    so the two cannot deadlock.
    """
    from core.execution_lock import ExecutionBusy

    resolved = Path(db_path).resolve()
    parent = resolved.parent
    for name, label in RUNTIME_LOCKS:
        probe = parent / name
        if not probe.exists():
            continue
        try:
            with runtime_lock(probe):
                pass
        except ExecutionBusy as exc:
            raise MigrationError(
                f'{label}正在使用该数据库（{name} 被占用）；导入属于维护写入，'
                '请先停止工作台与 Worker 后再执行'
            ) from exc
    lock = runtime_lock(parent / WORKER_LOCK)
    try:
        lock.__enter__()
    except ExecutionBusy as exc:
        raise MigrationError(busy_detail) from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)
