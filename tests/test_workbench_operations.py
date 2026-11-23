import sqlite3

import pytest
from db_fixture import init_database, make_store

from scripts.workbench import backup_database, restore_database
from workbench.runtime import Runtime
from workbench.store import Store


def test_backup_includes_committed_wal_and_restore_preserves_records(tmp_path):
    original = make_store(tmp_path / 'original.db')
    original.upsert_question({'id': 'q', 'brand_id': 'hepu', 'prompt': '赫璞是什么品牌？', 'platforms': ['Kimi']})
    backup = tmp_path / 'backup.db'
    restored = tmp_path / 'restored.db'
    backup_database(original.path, backup)
    restore_database(backup, restored)
    assert Store(restored).get('questions', 'q')['prompt'] == '赫璞是什么品牌？'
    with sqlite3.connect(restored) as conn:
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    with pytest.raises(ValueError, match='已存在'):
        restore_database(backup, original.path)
    assert original.get('questions', 'q')['prompt'] == '赫璞是什么品牌？'


def test_launcher_cannot_open_real_database_as_demo_or_reverse(tmp_path):
    from scripts.workbench import bind_workspace_mode
    store = make_store(tmp_path / 'original.db', mode='real')
    runtime = Runtime(store)
    bind_workspace_mode(runtime, False)
    with pytest.raises(ValueError, match='正式'):
        bind_workspace_mode(runtime, True)
    other = Runtime(make_store(tmp_path / 'sandbox.db', mode='demo'), demo=True)
    bind_workspace_mode(other, True)
    with pytest.raises(ValueError, match='演示'):
        bind_workspace_mode(other, False)


def test_launcher_refuses_to_invent_a_missing_workspace_mode(tmp_path):
    """A database without the marker must be claimed by init/baseline, not startup."""
    import sqlite3

    from scripts.workbench import bind_workspace_mode

    database = make_store(tmp_path / 'unmarked.db').path
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM runtime_state WHERE key='workspace_mode'")

    with pytest.raises(ValueError, match='未登记工作空间模式'):
        bind_workspace_mode(Runtime(Store(database)), False)
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM runtime_state WHERE key='workspace_mode'"
        ).fetchone()[0] == 0


def test_safe_error_does_not_leak_token_or_validation_input():
    from workbench.runtime import safe_error
    text = safe_error(RuntimeError('request https://example.com/hook?access_token=private-token failed'))
    assert 'private-token' not in text
    assert 'example.com/hook' in text


def test_require_preflight_stops_startup_before_store_is_built(tmp_path):
    from scripts.workbench import require_preflight

    missing = tmp_path / 'missing.db'
    with pytest.raises(ValueError, match='未通过启动检查'):
        require_preflight(missing, False)
    assert not missing.exists()
    assert not missing.parent.joinpath('missing.db-wal').exists()

    database = init_database(tmp_path / 'app.db')
    with sqlite3.connect(database) as conn:
        conn.execute('DROP INDEX discovery_slots_window')
        conn.commit()
    with pytest.raises(ValueError, match='未通过启动检查'):
        require_preflight(database, False)
