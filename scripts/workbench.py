"""Local launcher, independent worker, consistent backup and guarded restore."""
from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.execution_lock import ExecutionBusy, ExecutionLock
from workbench.migrations.errors import MigrationError
from workbench.migrations.gate import maintenance_write, runtime_lock, startup_gate
from workbench.migrations.preflight import format_problems, preflight_database
from workbench.runtime import DEFAULT_DATABASE, Runtime, safe_error
from workbench.store import Store


def backup_database(source: Path, destination: Path):
    if not source.exists():
        raise ValueError('源数据库不存在')
    if destination.exists():
        raise ValueError('备份目标已存在，请使用新文件名')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(f'{source.resolve().as_uri()}?mode=ro', uri=True) as src, sqlite3.connect(destination) as dst:
        src.backup(dst)
        if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('备份完整性检查失败，不能用于恢复')
    print(f'备份已保存：{destination.resolve()}')


def restore_database(source: Path, destination: Path):
    """Restore into a new path; never overwrite a business database."""
    backup_database(source, destination)
    with sqlite3.connect(destination) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'brands', 'questions', 'observations', 'batches'} <= tables:
            raise ValueError('文件不是有效的 GEO 工作台数据库，请保留现有数据并检查备份')
    marker = _restored_workspace_mode(destination)
    result = preflight_database(destination, mode=marker)
    if not result['ok']:
        raise ValueError(
            '恢复副本未通过启动检查，不能直接切换：' + format_problems(result)
        )
    print(f'恢复到新文件完成（{marker} 工作空间）。请停止旧服务，再用 --database 指向此文件启动。')


def _restored_workspace_mode(database: Path) -> str:
    """Read the restored database's own identity; never assume one."""
    from workbench.migrations.environment import read_marker

    uri = database.resolve().as_uri() + '?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        mode, problems = read_marker(conn)
    finally:
        conn.close()
    if mode is None:
        raise ValueError(
            '恢复副本没有可用的工作空间标记，不能直接切换：'
            + '; '.join(str(problem['detail']) for problem in problems)
        )
    return mode


def seed_demo(store: Store):
    Runtime(store, demo=True).refresh_catalog()


def require_preflight(database: Path, demo: bool):
    """Read-only startup gate; never migrates, never creates the database."""
    result = preflight_database(database, mode='demo' if demo else 'real')
    if not result['ok']:
        raise ValueError(
            '数据库未通过启动检查：'
            + format_problems(result)
            + '；请先执行 python -m workbench.migrations.runner inspect/init/baseline/apply'
        )
    return result


def read_workspace_mode(store: Store):
    with store.read_connection() as conn:
        row = conn.execute("SELECT value FROM runtime_state WHERE key='workspace_mode'").fetchone()
    return json.loads(row['value']) if row else None


def bind_workspace_mode(runtime, demo):
    """Read-only identity check; the marker is written by init/baseline only."""
    mode = 'demo' if demo else 'real'
    previous = read_workspace_mode(runtime.store)
    if previous is None:
        raise ValueError('数据库未登记工作空间模式；请先用迁移命令执行 init 或 baseline')
    if previous != mode:
        name = '演示' if previous == 'demo' else '正式'
        raise ValueError(f'此数据库属于{name}工作空间，不能切换模式；请使用独立数据库路径')



def serve(args):
    import uvicorn
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    from workbench.api import create_app

    database = args.database.resolve()
    # Startup is a transaction: preflight, Store/Runtime construction and taking
    # the runtime lock all happen while holding the gate, so a migration can never
    # slip in between the check and the lock.
    with startup_gate(
        database, busy_detail='迁移进行中或另一个服务正在启动，无法启动工作台'
    ):
        require_preflight(database, args.demo)
        store = Store(database)
        runtime = Runtime(store, demo=args.demo)
        bind_workspace_mode(runtime, args.demo)
        if args.demo:
            seed_demo(store)
        app = create_app(store, runtime)
        server_lock = runtime_lock(database.parent / 'server.lock')
        server_lock.__enter__()
    dist = ROOT / 'web' / 'dist'
    if (dist / 'assets').exists():
        app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='assets')

    config = uvicorn.Config(app, host='127.0.0.1', port=args.port, log_level='warning')
    server = uvicorn.Server(config)

    @app.post('/api/control/stop')
    def stop_service():
        server.should_exit = True
        return {'status': 'stopping'}

    @app.get('/{path:path}', include_in_schema=False)
    def frontend(path: str):
        if path.startswith('api/'):
            raise HTTPException(404, '接口不存在')
        index = dist / 'index.html'
        if not index.exists():
            raise HTTPException(503, '前端尚未构建，请在 web 目录执行 npm ci 和 npm run build')
        return FileResponse(index, headers={'Cache-Control': 'no-cache'})

    worker = None
    log_file = None
    try:
        if not args.no_worker:
            command = [sys.executable, str(Path(__file__).resolve()), 'worker', '--database', str(database)]
            if args.demo:
                command.append('--demo')
            log_path = database.parent / 'worker.log'
            log_file = log_path.open('a', encoding='utf-8')
            worker = subprocess.Popen(command, cwd=ROOT, stdout=log_file, stderr=log_file)
        print(f"GEO Monitor {'[隔离演示]' if args.demo else '[正式]'}：http://127.0.0.1:{args.port}", flush=True)
        print(f'数据库：{database}；启动不会自动监测。Ctrl+C 或 stop 命令可停止。', flush=True)
        try:
            server.run()
        finally:
            if worker is not None:
                active = [b for b in store.list('batches', include_mock=True) if b['status'] in ('queued', 'running')]
                for batch in active:
                    runtime.interrupt(batch['id'])
                worker.terminate()
                try:
                    worker.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
                with ExecutionLock(runtime.lock_path):
                    runtime.recover()
            if log_file:
                log_file.close()
    finally:
        server_lock.__exit__(None, None, None)


def stop(args):
    import requests
    session = requests.Session()
    session.trust_env = False
    try:
        response = session.post(f'http://127.0.0.1:{args.port}/api/control/stop', timeout=5)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ValueError('本地服务未运行或无法停止：' + safe_error(exc)) from exc
    print('已请求停止本地服务；活动批次将在停止后标记中断。')


def main():
    parser = argparse.ArgumentParser(description='GEO Monitor 本地工作台（默认仅本机访问）')
    parser.add_argument('command', choices=('serve', 'worker', 'stop', 'backup', 'restore', 'import', 'status'))
    parser.add_argument('--database', type=Path, default=None)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--demo', action='store_true', help='隔离模拟模式；不连接真实平台和表格')
    parser.add_argument('--no-worker', action='store_true', help='仅提供API；需另启worker')
    parser.add_argument('--output', type=Path, help='备份/恢复目标，必须为尚不存在的新文件')
    parser.add_argument('--input', type=Path, help='备份源/导入JSON文件')
    parser.add_argument('--source', choices=('feishu_v1', 'feishu_v2', 'wecom', 'geo_article_writer', 'geo_writer_distribution', 'local_content_archive'))
    args = parser.parse_args()
    args.database = args.database or (ROOT / 'data' / 'workbench-demo' / 'geo.db' if args.demo else DEFAULT_DATABASE)
    try:
        if not 1024 <= args.port <= 65535:
            raise ValueError('端口须在1024–65535范围内')
        if args.command == 'serve':
            serve(args)
        elif args.command == 'worker':
            database = args.database.resolve()
            with startup_gate(
                database, busy_detail='迁移进行中或另一个 Worker 正在启动，无法启动 Worker'
            ):
                require_preflight(database, args.demo)
                runtime = Runtime(Store(database), demo=args.demo)
                bind_workspace_mode(runtime, args.demo)
                worker_lock = runtime_lock(database.parent / 'worker.lock')
                worker_lock.__enter__()
            stop_event = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
            signal.signal(signal.SIGINT, lambda *_: stop_event.set())
            try:
                runtime.worker_loop(stop_event, lock_held=True)
            finally:
                worker_lock.__exit__(None, None, None)
        elif args.command == 'stop':
            stop(args)
        elif args.command in ('backup', 'restore'):
            if args.output is None:
                raise ValueError('必须传入 --output 新文件路径')
            source = args.input or args.database
            operation = backup_database if args.command == 'backup' else restore_database
            operation(source, args.output)
        elif args.command == 'import':
            from workbench.importer import import_records
            if not args.input or not args.source:
                raise ValueError('必须传入 --input JSON文件 和 --source 来源')
            # Fail before any gate, lock or database read: historical records are
            # formal data and must never be replayed into the isolated demo DB.
            # The importer validates the target identity again from the DB marker,
            # so a direct call cannot bypass this rule either.
            if args.demo:
                raise ValueError('演示模式不允许导入正式历史；请在正式工作台导入真实导出文件')
            database = args.database.resolve()
            # Importing rewrites questions/observations/evidence/assets in many
            # small transactions, so it is a maintenance write: the gate keeps a
            # migration out, and the worker lock keeps a running worker (including
            # the one `serve` starts) from interleaving with it.
            with startup_gate(
                database, busy_detail='迁移进行中或其他进程正在启动，无法导入'
            ), maintenance_write(
                database,
                busy_detail='Worker 正在处理该数据库，无法导入；请先停止服务或 Worker',
            ):
                require_preflight(database, args.demo)
                data = json.loads(args.input.read_text(encoding='utf-8'))
                print(json.dumps(import_records(Store(database), args.source, data), ensure_ascii=False, indent=2))
        else:
            require_preflight(args.database.resolve(), args.demo)
            if not args.database.exists():
                print('数据库尚未创建；请先执行迁移命令 init 或 baseline。')
                return 1
            print(json.dumps(Runtime(Store(args.database), demo=args.demo).health(), ensure_ascii=False))
        return 0
    except (ValueError, OSError, sqlite3.Error, ExecutionBusy, MigrationError) as exc:
        print('工作台操作失败：' + safe_error(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
