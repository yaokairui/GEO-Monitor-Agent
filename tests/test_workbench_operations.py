import sqlite3

import pytest

from scripts.workbench import backup_database, restore_database
from workbench.runtime import Runtime
from workbench.store import Store


def test_backup_includes_committed_wal_and_restore_preserves_records(tmp_path):
    original = Store(tmp_path / 'original.db')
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
    store = Store(tmp_path / 'original.db')
    runtime = Runtime(store)
    bind_workspace_mode(runtime, False)
    with pytest.raises(ValueError, match='正式'):
        bind_workspace_mode(runtime, True)
    other = Runtime(Store(tmp_path / 'sandbox.db'), demo=True)
    bind_workspace_mode(other, True)
    with pytest.raises(ValueError, match='演示'):
        bind_workspace_mode(other, False)


def test_safe_error_does_not_leak_token_or_validation_input():
    from workbench.runtime import safe_error
    text = safe_error(RuntimeError('request https://example.com/hook?access_token=private-token failed'))
    assert 'private-token' not in text
    assert 'example.com/hook' in text
