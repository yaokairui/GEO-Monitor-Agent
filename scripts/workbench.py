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
    print('恢复到新文件完成。请停止旧服务，再用 --database 指向此文件启动。')


def seed_demo(store: Store):
    Runtime(store, demo=True).refresh_catalog()


def bind_workspace_mode(runtime, demo):
    mode = 'demo' if demo else 'real'
    with runtime.store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute("SELECT value FROM runtime_state WHERE key='workspace_mode'").fetchone()
        if row:
            previous = json.loads(row['value'])
            if previous != mode:
                name = '演示' if previous == 'demo' else '正式'
                raise ValueError(f'此数据库属于{name}工作空间，不能切换模式；请使用独立数据库路径')
        else:
            # Existing unmarked databases are classified by their actual records.
            flags = {r[0] for r in conn.execute('SELECT DISTINCT is_mock FROM observations UNION SELECT DISTINCT is_mock FROM questions')}
            if (demo and 0 in flags) or (not demo and 1 in flags):
                raise ValueError('已有数据与工作空间模式不一致，请使用新的独立数据库路径')
            conn.execute('INSERT INTO runtime_state VALUES(?,?)', ('workspace_mode', json.dumps(mode)))


def serve(args):
    import uvicorn
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    from workbench.api import create_app

    database = args.database.resolve()
    store = Store(database)
    runtime = Runtime(store, demo=args.demo)
    bind_workspace_mode(runtime, args.demo)
    if args.demo:
        seed_demo(store)
    app = create_app(store, runtime)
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
    with ExecutionLock(database.parent / 'server.lock'):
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
            runtime = Runtime(Store(args.database), demo=args.demo)
            bind_workspace_mode(runtime, args.demo)
            stop_event = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
            signal.signal(signal.SIGINT, lambda *_: stop_event.set())
            runtime.worker_loop(stop_event)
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
            data = json.loads(args.input.read_text(encoding='utf-8'))
            print(json.dumps(import_records(Store(args.database), args.source, data), ensure_ascii=False, indent=2))
        else:
            if not args.database.exists():
                print('数据库尚未创建；请先启动工作台。')
                return 1
            print(json.dumps(Runtime(Store(args.database), demo=args.demo).health(), ensure_ascii=False))
        return 0
    except (ValueError, OSError, sqlite3.Error, ExecutionBusy) as exc:
        print('工作台操作失败：' + safe_error(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
