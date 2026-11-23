"""Stage B2 schema governance: classification, adoption, verification and isolation.

Every test uses ``tmp_path`` and never touches ``data/``.
"""

import json
import os
import sqlite3
from pathlib import Path

import pytest
from db_fixture import (
    create_legacy_database,
    init_database,
    make_store,
)

from workbench.migrations import preflight
from workbench.migrations.preflight import preflight_database
from workbench.migrations.runner import (
    REPO_ROOT,
    MigrationError,
    MigrationRunner,
    _MaintenanceLock,
    main,
)
from workbench.migrations.schema import describe_schema, fingerprint
from workbench.store import Store

VERSIONS = REPO_ROOT / 'workbench' / 'migrations' / 'versions'
PUBLISHED = tuple(sorted(VERSIONS.glob('*.sql')))


def _copied(tmp_path, *, exclude=()):
    versions = tmp_path / 'versions'
    versions.mkdir()
    for path in PUBLISHED:
        if any(path.name.startswith(prefix) for prefix in exclude):
            continue
        (versions / path.name).write_bytes(path.read_bytes())
    return versions


def _runner(tmp_path, versions=None, db_name='app.db'):
    return MigrationRunner(
        tmp_path / db_name,
        versions_dir=versions or VERSIONS,
        backup_dir=tmp_path / 'backups',
        report_dir=tmp_path / 'reports',
    )


def _rebuild_evidence_without_foreign_key(database):
    conn = sqlite3.connect(database)
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(
            'CREATE TABLE evidence_new ('
            ' id TEXT PRIMARY KEY, observation_id TEXT NOT NULL,'
            " brand_id TEXT NOT NULL, url TEXT, title TEXT,"
            " kind TEXT NOT NULL DEFAULT 'unverified',"
            " verification_status TEXT NOT NULL DEFAULT 'unverified', quote TEXT,"
            ' source TEXT, external_id TEXT, extra TEXT NOT NULL DEFAULT \'{}\','
            ' UNIQUE(source,external_id))'
        )
        conn.execute(
            'INSERT INTO evidence_new SELECT id,observation_id,brand_id,url,title,kind,'
            'verification_status,quote,source,external_id,extra FROM evidence'
        )
        conn.execute('DROP TABLE evidence')
        conn.execute('ALTER TABLE evidence_new RENAME TO evidence')
        conn.commit()
    finally:
        conn.close()


def _fingerprint(path):
    conn = sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return fingerprint(describe_schema(conn))
    finally:
        conn.close()


def _execute(path, sql, parameters=()):
    conn = sqlite3.connect(path)
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(sql, parameters)
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------- read-only inspection


def test_read_only_commands_never_create_a_database(tmp_path):
    target = tmp_path / 'nested' / 'missing.db'

    for command in ('inspect', 'status', 'check', 'verify'):
        exit_code = main([command, '--db', str(target), '--report-dir', str(tmp_path / 'r')])
        assert exit_code == (0 if command in ('inspect', 'status', 'check') else 1), command
        assert not target.exists(), command
        assert not target.parent.exists(), command

    result = preflight_database(target, mode='real')
    assert result['ok'] is False
    assert result['problems'][0]['stage'] == 'missing'
    assert not target.exists()
    assert not target.parent.exists()


def test_inspect_classifies_missing_and_empty(tmp_path):
    runner = _runner(tmp_path)
    assert runner.inspect()['classification'] == 'missing'

    empty = tmp_path / 'empty.db'
    empty.write_bytes(b'')
    assert _runner(tmp_path, db_name='empty.db').inspect()['classification'] == 'empty'

    with pytest.raises(MigrationError, match='database is empty'):
        _runner(tmp_path, db_name='empty.db').apply()

    _runner(tmp_path, db_name='empty.db').init(mode='real')
    assert _runner(tmp_path, db_name='empty.db').inspect()['classification'] == 'versioned'


def test_check_reports_invalid_migration_file_names(tmp_path):
    versions = tmp_path / 'versions'
    versions.mkdir()
    (versions / '1_too_short.sql').write_text('CREATE TABLE x (id TEXT);\n', encoding='utf-8')

    result = _runner(tmp_path, versions).check()

    assert result['ok'] is False
    assert result['problems'][0]['stage'] == 'files'


def test_missing_migration_file_is_reported_as_drift(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    (versions / '0004_runtime_state.sql').unlink()

    plan = runner.plan()
    assert plan['drift'][0]['issue'] == 'migration_file_missing'
    verification = runner.verify()
    assert verification['ok'] is False
    assert any(problem['stage'] == 'checksum' for problem in verification['problems'])
    with pytest.raises(MigrationError, match='drift'):
        runner.apply()


# ------------------------------------------------------------- adoption


def test_baseline_adopts_an_exact_legacy_profile(tmp_path):
    database = create_legacy_database(tmp_path / 'legacy.db')
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO brands VALUES('hepu','赫璞 HEPU','#49a58b')")
        conn.execute(
            "INSERT INTO questions(id,brand_id,prompt,created_at,updated_at,extra)"
            " VALUES('q1','hepu','老问题','2026-01-01','2026-01-01','{}')"
        )
        conn.commit()
    runner = _runner(tmp_path, db_name='legacy.db')
    inspection = runner.inspect()
    assert inspection['classification'] == 'recognized_legacy'
    assert inspection['matched_version'] == 4

    result = runner.baseline(mode='real')

    assert result['ok'] is True
    assert result['baseline_version'] == 4
    assert result['recorded'] == [1, 2, 3, 4]
    assert [item['version'] for item in result['applied']] == [5, 6, 7, 8]
    assert Path(result['backup_path']).exists()
    assert runner.inspect()['classification'] == 'versioned'
    assert runner.verify()['ok'] is True
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT prompt FROM questions WHERE id='q1'"
        ).fetchone()[0] == '老问题'


@pytest.mark.parametrize(
    'breakage',
    (
        'extra_table',
        'missing_index',
        'missing_trigger',
        'missing_column',
        'wrong_index',
        'wrong_foreign_key',
    ),
)
def test_baseline_refuses_anything_but_an_exact_profile(tmp_path, breakage):
    database = create_legacy_database(tmp_path / 'legacy.db')
    statements = {
        'extra_table': 'CREATE TABLE stray (id TEXT);',
        'missing_index': 'DROP INDEX discovery_windows_due;',
        'missing_trigger': 'DROP TRIGGER discovery_window_closed_delete;',
        'missing_column': 'ALTER TABLE discovery_slots DROP COLUMN reason_code;',
        'wrong_index': 'DROP INDEX discovery_slots_window;'
        ' CREATE INDEX discovery_slots_window ON discovery_slots(window_id,question_id);',
        'wrong_foreign_key': '',
    }
    if breakage == 'wrong_foreign_key':
        _rebuild_evidence_without_foreign_key(database)
    else:
        for statement in statements[breakage].split(';'):
            if statement.strip():
                _execute(database, statement)

    runner = _runner(tmp_path, db_name='legacy.db')
    inspection = runner.inspect()
    assert inspection['classification'] == 'unknown_or_drifted'
    assert inspection['differences']

    with pytest.raises(MigrationError, match='baseline requires'):
        runner.baseline(mode='real')
    assert not (tmp_path / 'migration_reports').exists() or not any(
        (tmp_path / 'migration_reports').glob('latest-apply.json')
    )
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'"
        ).fetchone()[0] == 0


def test_baseline_refuses_a_partial_database(tmp_path):
    database = tmp_path / 'partial.db'
    conn = sqlite3.connect(database)
    try:
        conn.execute('CREATE TABLE brands(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT)')
        conn.commit()
    finally:
        conn.close()

    runner = _runner(tmp_path, db_name='partial.db')
    assert runner.inspect()['classification'] == 'unknown_or_drifted'
    with pytest.raises(MigrationError, match='baseline requires'):
        runner.baseline(mode='real')


def _database_state(path):
    """Schema fingerprint plus every table's content digest."""
    conn = sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        from workbench.migrations.dataprotect import report_of, snapshot_tables
        from workbench.migrations.schema import user_tables

        return {
            'schema': fingerprint(describe_schema(conn)),
            'content': report_of(snapshot_tables(conn, sorted(user_tables(conn)))),
        }
    finally:
        conn.close()


def test_baseline_conflict_writes_nothing_at_all(tmp_path):
    """A demo/real mismatch must not leave version rows, seeds or backups."""
    database = create_legacy_database(tmp_path / 'legacy.db')
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO brands VALUES('hepu','赫璞 HEPU','#49a58b')")
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,is_mock,created_at)"
            " VALUES('obs','hepu','q','a','completed',1,'2026-01-01')"
        )
        conn.commit()

    before = _database_state(database)
    before_bytes = database.read_bytes()

    with pytest.raises(MigrationError, match='environment identity'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    assert _database_state(database) == before
    assert database.read_bytes() == before_bytes
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'"
        ).fetchone()[0] == 0
        assert [row[0] for row in conn.execute('SELECT id FROM brands')] == ['hepu']
    assert not (tmp_path / 'backups').exists()
    assert not (tmp_path / 'reports').exists()


# -------------------------------------------------------------- verification


def test_verify_detects_missing_table_column_index_and_trigger(tmp_path):
    database = init_database(tmp_path / 'app.db')
    runner = _runner(tmp_path)
    assert runner.verify()['ok'] is True

    _execute(database, 'DROP INDEX discovery_windows_due;')
    result = runner.verify()
    assert result['ok'] is False
    assert any('discovery_windows_due' in str(d) for d in result['schema_differences'])

    _execute(database, 'DROP TRIGGER discovery_window_closed_delete;')
    result = runner.verify()
    assert result['ok'] is False
    assert any(
        'discovery_window_closed_delete' in str(difference)
        for difference in result['schema_differences']
    )


def test_verify_detects_a_missing_column_and_table(tmp_path):
    database = init_database(tmp_path / 'app.db')
    runner = _runner(tmp_path)

    _execute(database, 'ALTER TABLE questions DROP COLUMN external_id;')
    differences = runner.verify()['schema_differences']
    assert any('external_id' in difference for difference in differences)

    _execute(database, 'DROP TABLE sync_attempts;')
    differences = runner.verify()['schema_differences']
    assert any('sync_attempts' in difference for difference in differences)


def test_verify_detects_foreign_key_drift(tmp_path):
    database = init_database(tmp_path / 'app.db')
    runner = _runner(tmp_path)

    conn = sqlite3.connect(database)
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(
            'CREATE TABLE evidence_new ('
            ' id TEXT PRIMARY KEY, observation_id TEXT NOT NULL,'
            " brand_id TEXT NOT NULL, url TEXT, title TEXT,"
            " kind TEXT NOT NULL DEFAULT 'unverified',"
            " verification_status TEXT NOT NULL DEFAULT 'unverified', quote TEXT,"
            ' source TEXT, external_id TEXT, extra TEXT NOT NULL DEFAULT \'{}\','
            ' UNIQUE(source,external_id))'
        )
        conn.execute(
            'INSERT INTO evidence_new SELECT id,observation_id,brand_id,url,title,kind,'
            'verification_status,quote,source,external_id,extra FROM evidence'
        )
        conn.execute('DROP TABLE evidence')
        conn.execute('ALTER TABLE evidence_new RENAME TO evidence')
        conn.commit()
    finally:
        conn.close()

    result = runner.verify()
    assert result['ok'] is False
    assert any('foreign_keys' in difference for difference in result['schema_differences'])


def test_verify_detects_trigger_body_drift(tmp_path):
    database = init_database(tmp_path / 'app.db')
    runner = _runner(tmp_path)

    _execute(database, 'DROP TRIGGER discovery_window_closed_update;')
    _execute(
        database,
        'CREATE TRIGGER discovery_window_closed_update BEFORE UPDATE ON discovery_windows '
        "WHEN OLD.status='closed' BEGIN SELECT RAISE(ABORT,'closed'); END;",
    )

    result = runner.verify()
    assert result['ok'] is False
    assert any('triggers' in difference for difference in result['schema_differences'])


def test_declared_migrations_leave_everything_else_untouched(tmp_path):
    """Seed, is_mock backfill and diagnosis status changes are scoped exactly."""
    database = create_legacy_database(tmp_path / 'legacy.db')
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO brands VALUES('hepu','自定义赫璞','#111111')")
        conn.execute("INSERT INTO brands VALUES('mediste','美华康辰','#926bd3')")
        conn.execute(
            "INSERT INTO questions(id,brand_id,prompt,created_at,updated_at,extra)"
            " VALUES('q1','hepu','q','2026-01-01','2026-01-01','{}')"
        )
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,created_at)"
            " VALUES('obs1','hepu','q','a','completed','2026-01-01')"
        )
        for diagnosis_id, kind in (('d-retire', 'insufficient_evidence'), ('d-keep', 'other')):
            conn.execute(
                "INSERT INTO diagnoses(id,brand_id,observation_id,kind,title,observation,"
                "hypothesis,suggested_action,acceptance,status,created_at)"
                " VALUES(?, 'hepu', NULL, ?, 't', 'o', 'h', 'a', 'acc', 'open', '2026-01-01')",
                (diagnosis_id, kind),
            )
        conn.commit()

    _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    with sqlite3.connect(database) as conn:
        statuses = dict(conn.execute('SELECT id,status FROM diagnoses'))
        brands = dict(conn.execute('SELECT id,name FROM brands'))
        questions = conn.execute(
            "SELECT prompt, is_mock FROM questions WHERE id='q1'"
        ).fetchone()
        observations = conn.execute(
            "SELECT answer, extra FROM observations WHERE id='obs1'"
        ).fetchone()
    assert statuses == {'d-retire': 'superseded', 'd-keep': 'open'}
    assert brands['hepu'] == '自定义赫璞', 'seed must not overwrite an existing brand'
    assert brands['hongdetang'] == '弘德堂'
    assert questions == ('q', 0)
    assert observations == ('a', '{}')


# ---------------------------------------------------- full-record protection


def _add_pending(tmp_path, versions, name, sql):
    (versions / name).write_text(sql, encoding='utf-8')


def test_extra_column_change_is_rejected_even_with_stable_primary_key(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    store = make_store(tmp_path / 'app.db')
    observation = store.save_observation(
        {
            'id': 'obs1',
            'brand_id': 'hepu',
            'question': 'q',
            'answer': '原始回答',
            'status': 'completed',
            'created_at': '2026-01-01T00:00:00+00:00',
        }
    )
    assert observation['id'] == 'obs1'

    _add_pending(
        tmp_path,
        versions,
        '9900_rewrite_extra.sql',
        "UPDATE observations SET extra='{\"tampered\":true}' WHERE id='obs1';\n",
    )

    with pytest.raises(MigrationError, match='data protection failed'):
        runner.apply()
    assert store.get('observations', 'obs1')['answer'] == '原始回答'


def test_composite_primary_key_table_is_protected(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        conn.execute("INSERT INTO brands VALUES('extra','额外品牌','#49a58b')")
        conn.execute(
            "INSERT INTO questions(id,brand_id,prompt,created_at,updated_at,extra)"
            " VALUES('q1','extra','prompt','2026-01-01','2026-01-01','{}')"
        )
        conn.execute(
            "INSERT INTO question_versions(question_id,version,payload,created_at)"
            " VALUES('q1',1,'{\"prompt\":\"prompt\"}','2026-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    _add_pending(
        tmp_path,
        versions,
        '9900_rewrite_version.sql',
        "UPDATE question_versions SET payload='{\"prompt\":\"tampered\"}'"
        " WHERE question_id='q1' AND version=1;\n",
    )

    with pytest.raises(MigrationError, match='data protection failed'):
        runner.apply()
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute('SELECT payload FROM question_versions').fetchone()[0] == (
            '{"prompt":"prompt"}'
        )
    finally:
        conn.close()


def test_runtime_state_uses_its_key_primary_key(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        conn.execute("INSERT INTO runtime_state VALUES('heartbeat','1')")
        conn.commit()
    finally:
        conn.close()

    _add_pending(
        tmp_path,
        versions,
        '9900_rewrite_state.sql',
        "UPDATE runtime_state SET value='2' WHERE key='heartbeat';\n",
    )

    with pytest.raises(MigrationError, match='data protection failed'):
        runner.apply()
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            "SELECT value FROM runtime_state WHERE key='heartbeat'"
        ).fetchone()[0] == '1'
    finally:
        conn.close()


def test_table_without_primary_key_must_stay_byte_identical(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    # Creating an empty table is a schema change and is allowed on its own.
    _add_pending(
        tmp_path,
        versions,
        '9900_add_log.sql',
        'CREATE TABLE log_line (msg TEXT);\n',
    )
    runner.apply()

    with sqlite3.connect(tmp_path / 'app.db') as conn:
        conn.execute("INSERT INTO log_line VALUES ('first')")
        conn.commit()

    _add_pending(
        tmp_path,
        versions,
        '9901_rewrite_log.sql',
        "UPDATE log_line SET msg='second';\n",
    )

    with pytest.raises(MigrationError, match='no primary key'):
        runner.apply()
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute('SELECT msg FROM log_line').fetchall() == [('first',)]
    finally:
        conn.close()


def test_declared_data_migration_is_accepted_and_recorded(tmp_path, monkeypatch):
    """The only allowed change is the one a version declares."""
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        conn.execute("INSERT INTO brands VALUES('extra','额外品牌','#49a58b')")
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,created_at)"
            " VALUES('obs1','extra','q','a','completed','2026-01-01')"
        )
        conn.execute(
            "INSERT INTO diagnoses(id,brand_id,observation_id,kind,title,observation,"
            "hypothesis,suggested_action,acceptance,status,created_at)"
            " VALUES('d1','extra','obs1','insufficient_evidence','t','o','h','a','acc',"
            "        'open','2026-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    _add_pending(
        tmp_path,
        versions,
        '9900_retire_diagnoses.sql',
        "UPDATE diagnoses SET status='superseded'"
        " WHERE kind='insufficient_evidence' AND status='open';\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='diagnoses',
                columns=('status',),
                predicate="kind='insufficient_evidence' AND status='open'",
            ),
        ),
    )

    report = runner.apply()

    assert report['ok'] is True
    assert report['identity']['changed_tables'] == ['diagnoses']
    assert report['identity']['declared_changes'] == ['diagnoses']
    assert report['applied'][0]['validation']['data_changes'] == {
        'diagnoses': {'deleted': 0, 'inserted': 0, 'updated': 1}
    }
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute('SELECT status FROM diagnoses').fetchone()[0] == 'superseded'
    finally:
        conn.close()


# ------------------------------------------------- Store / Runtime decoupling


def test_store_and_runtime_construction_do_not_write(tmp_path):
    database = init_database(tmp_path / 'app.db')
    store = Store(database)
    store.insert('brands', {'id': 'extra', 'name': '额外品牌', 'color': '#000000'})

    before_bytes = database.read_bytes()
    before_fingerprint = _fingerprint(database)

    from workbench.runtime import Runtime

    reopened = Store(database)
    assert reopened.list('brands')
    Runtime(reopened)

    assert database.read_bytes() == before_bytes
    assert _fingerprint(database) == before_fingerprint


def test_store_refuses_a_missing_database_without_creating_it(tmp_path):
    target = tmp_path / 'nested' / 'missing.db'

    with pytest.raises(FileNotFoundError):
        Store(target)
    assert not target.exists()
    assert not target.parent.exists()


def test_runtime_does_not_create_runtime_state(tmp_path):
    from workbench.runtime import Runtime

    database = create_legacy_database(tmp_path / 'legacy.db', with_runtime_state=False)
    Runtime(Store(database))

    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='runtime_state'"
        ).fetchone()[0] == 0


# ----------------------------------------------------------- preflight gates


def test_preflight_blocks_startup_with_pending_migrations(tmp_path):
    versions = _copied(tmp_path, exclude=('0006',))
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    (versions / '0006_seed_default_brands.sql').write_bytes(
        (VERSIONS / '0006_seed_default_brands.sql').read_bytes()
    )

    result = preflight_database(tmp_path / 'app.db', mode='real', versions_dir=versions)

    assert result['ok'] is False
    assert any(problem['stage'] == 'pending' for problem in result['problems'])
    assert result['pending'] == [{'version': 6, 'name': 'seed_default_brands'}]


def test_preflight_blocks_startup_on_schema_drift(tmp_path):
    database = init_database(tmp_path / 'app.db')
    _execute(database, 'DROP INDEX discovery_attempts_slot;')

    result = preflight_database(database, mode='real')

    assert result['ok'] is False
    assert any(problem['stage'] == 'schema' for problem in result['problems'])


def test_preflight_blocks_the_wrong_environment(tmp_path):
    database = init_database(tmp_path / 'real.db', mode='real')

    assert preflight_database(database, mode='real')['ok'] is True
    mismatch = preflight_database(database, mode='demo')
    assert mismatch['ok'] is False
    assert any(problem['stage'] == 'mode' for problem in mismatch['problems'])


def test_demo_marker_with_real_rows_is_rejected(tmp_path):
    database = init_database(tmp_path / 'demo.db', mode='demo')
    store = Store(database)
    store.save_observation(
        {
            'id': 'real-row',
            'brand_id': 'hepu',
            'question': 'q',
            'answer': 'a',
            'status': 'completed',
            'is_mock': False,
            'created_at': '2026-01-01T00:00:00+00:00',
        }
    )

    result = preflight_database(database, mode='demo')

    assert result['ok'] is False
    assert any('正式记录' in str(problem['detail']) for problem in result['problems'])


def test_preflight_requires_a_marker_even_for_a_custom_path(tmp_path):
    database = make_store(tmp_path / 'custom' / 'app.db').path
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM runtime_state WHERE key='workspace_mode'")

    result = preflight_database(database, mode='real')

    assert result['ok'] is False
    assert any(problem['stage'] == 'mode' for problem in result['problems'])
    assert preflight.format_problems(result)


# ------------------------------------------------------- locking behaviour


def test_second_migration_waits_for_the_maintenance_lock(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    with _MaintenanceLock(tmp_path / 'app.db'), pytest.raises(
        MigrationError, match='maintenance lock'
    ):
        runner.apply()

    assert runner.apply()['ok'] is True


@pytest.mark.parametrize('lock_name', ('server.lock', 'worker.lock'))
def test_migration_refuses_while_a_lock_holder_runs(tmp_path, lock_name):
    from core.execution_lock import ExecutionLock

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    with ExecutionLock(
        (tmp_path / 'app.db').resolve().parent / lock_name
    ), pytest.raises(MigrationError, match='被占用'):
        runner.apply()

    assert runner.apply()['ok'] is True


def test_worker_lock_holder_blocks_baseline(tmp_path):
    from core.execution_lock import ExecutionLock

    database = create_legacy_database(tmp_path / 'legacy.db')
    runner = _runner(tmp_path, db_name='legacy.db')

    with ExecutionLock(
        database.resolve().parent / 'worker.lock'
    ), pytest.raises(MigrationError, match='独立 Worker'):
        runner.baseline(mode='real')

    assert runner.baseline(mode='real')['ok'] is True


def test_multi_process_maintenance_lock_is_exclusive(tmp_path):
    """A second OS process must not be able to migrate the same database."""
    import subprocess
    import sys
    import textwrap
    import time

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    database = tmp_path / 'app.db'
    ready = tmp_path / 'lock-ready'
    script = textwrap.dedent(
        f"""
        import time
        from pathlib import Path
        from workbench.migrations.runner import _MaintenanceLock

        with _MaintenanceLock(Path({str(database)!r})):
            Path({str(ready)!r}).write_text('ready', encoding='utf-8')
            time.sleep(15)
        """
    )
    process = subprocess.Popen(
        [sys.executable, '-c', script], cwd=str(REPO_ROOT)
    )
    try:
        deadline = time.monotonic() + 15
        while not ready.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail('helper process exited before taking the lock')
            time.sleep(0.02)
        assert ready.exists(), 'helper process never acquired the lock'

        with pytest.raises(MigrationError, match='maintenance lock'):
            runner.apply()
    finally:
        process.terminate()
        process.wait(timeout=15)

    assert runner.apply()['ok'] is True


# --------------------------------------------------------- CLI surface


def test_cli_init_and_inspect_round_trip(tmp_path, capsys):
    database = tmp_path / 'cli.db'

    assert main(['init', '--db', str(database), '--mode', 'real']) == 0
    capsys.readouterr()
    assert main(['inspect', '--db', str(database)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['classification'] == 'versioned'
    assert payload['matched_version'] == 8

    assert main(['preflight', '--db', str(database), '--mode', 'demo']) == 1
    assert main(['verify', '--db', str(database)]) == 0


def test_cli_init_requires_a_mode(tmp_path, capsys):
    assert main(['init', '--db', str(tmp_path / 'x.db')]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert 'init requires --mode' in payload['error']


# --------------------------------------------------- environment enforcement


def test_invalid_is_mock_value_fails_closed(tmp_path):
    database = init_database(tmp_path / 'app.db')
    conn = sqlite3.connect(database)
    try:
        conn.execute("INSERT INTO brands VALUES('x','X','#000000')")
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,is_mock,created_at)"
            " VALUES('obs','x','q','a','completed',2,'2026-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    result = preflight_database(database, mode='real')

    assert result['ok'] is False
    assert any('outside 0/1' in str(problem['detail']) for problem in result['problems'])


def test_matching_marker_does_not_skip_data_validation(tmp_path):
    """The marker says what the database claims; the records decide."""
    database = init_database(tmp_path / 'demo.db', mode='demo')
    conn = sqlite3.connect(database)
    try:
        conn.execute("INSERT INTO brands VALUES('x','X','#000000')")
        conn.execute(
            "INSERT INTO tasks(id,brand_id,title,action_type,acceptance,is_mock,"
            "created_at,updated_at)"
            " VALUES('t1','x','t','create_article','acc',0,'2026-01-01','2026-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    result = preflight_database(database, mode='demo')

    assert result['ok'] is False
    assert any('tasks' in str(problem['detail']) for problem in result['problems'])


@pytest.mark.parametrize('table', ('batches', 'questions', 'observations', 'diagnoses', 'tasks'))
def test_every_is_mock_table_is_checked(tmp_path, table):
    from workbench.migrations.environment import data_problems

    database = init_database(tmp_path / 'app.db')
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("INSERT INTO brands VALUES('x','X','#000000')")
        if table == 'batches':
            conn.execute(
                "INSERT INTO batches(id,created_at,is_mock) VALUES('b','2026-01-01',1)"
            )
        elif table == 'questions':
            conn.execute(
                "INSERT INTO questions(id,brand_id,prompt,is_mock,created_at,updated_at)"
                " VALUES('q','x','p',1,'2026-01-01','2026-01-01')"
            )
        elif table == 'observations':
            conn.execute(
                "INSERT INTO observations(id,brand_id,status,is_mock,created_at)"
                " VALUES('o','x','completed',1,'2026-01-01')"
            )
        elif table == 'diagnoses':
            conn.execute(
                "INSERT INTO diagnoses(id,brand_id,kind,title,observation,hypothesis,"
                "suggested_action,acceptance,is_mock,created_at)"
                " VALUES('d','x','k','t','o','h','a','acc',1,'2026-01-01')"
            )
        else:
            conn.execute(
                "INSERT INTO tasks(id,brand_id,title,action_type,acceptance,is_mock,"
                "created_at,updated_at)"
                " VALUES('t','x','t','a','acc',1,'2026-01-01','2026-01-01')"
            )
        conn.commit()
        problems = data_problems(conn, 'real')
    finally:
        conn.close()

    assert any(table in str(problem['detail']) for problem in problems)


# ------------------------------------------------- v2 profile with real rows


def _v2_legacy_with_questions(tmp_path, extra_values):
    database = create_legacy_database(
        tmp_path / 'legacy.db', inline_is_mock=False, with_runtime_state=False
    )
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO brands VALUES('hepu','赫璞 HEPU','#49a58b')")
        for index, extra in enumerate(extra_values):
            conn.execute(
                "INSERT INTO questions(id,brand_id,prompt,scene,created_at,updated_at,extra)"
                " VALUES(?, 'hepu', ?, ?, ?, ?, ?)",
                (
                    f'q{index}',
                    f'问题{index}',
                    '推荐' if index else None,
                    f'2026-01-0{index + 1}',
                    f'2026-01-0{index + 1}',
                    extra,
                ),
            )
        conn.commit()
    return database


def test_v2_legacy_questions_are_backfilled_without_rewriting_anything(tmp_path):
    """Adding the column must not look like a rewrite of every existing row."""
    database = _v2_legacy_with_questions(
        tmp_path, ('{"is_mock":1}', '{"is_mock":1}')
    )
    runner = _runner(tmp_path, db_name='legacy.db')
    inspection = runner.inspect()
    assert inspection['classification'] == 'recognized_legacy'
    assert inspection['matched_version'] == 2

    result = runner.baseline(mode='demo')

    assert result['ok'] is True
    assert result['baseline_version'] == 2
    with sqlite3.connect(database) as conn:
        rows = list(
            conn.execute(
                'SELECT id,prompt,scene,is_mock,created_at,updated_at,extra'
                ' FROM questions ORDER BY id'
            )
        )
    assert [row[1] for row in rows] == ['问题0', '问题1']
    assert [row[2] for row in rows] == [None, '推荐']
    assert [row[3] for row in rows] == [1, 1], 'extra.is_mock must be backfilled'
    assert [row[4] for row in rows] == ['2026-01-01', '2026-01-02']
    assert [row[6] for row in rows] == ['{"is_mock":1}', '{"is_mock":1}']
    assert runner.verify()['ok'] is True


def test_v2_legacy_real_questions_keep_is_mock_zero(tmp_path):
    database = _v2_legacy_with_questions(tmp_path, ('{}', '{}'))

    result = _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    assert result['ok'] is True
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT is_mock FROM questions ORDER BY id').fetchall() == [
            (0,),
            (0,),
        ]
        assert conn.execute(
            'SELECT prompt FROM questions ORDER BY id'
        ).fetchall() == [('问题0',), ('问题1',)]


# ------------------------------------------------- new-table row protection


def test_undeclared_rows_in_a_new_table_roll_back(tmp_path):
    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _add_pending(
        tmp_path,
        versions,
        '9900_smuggle.sql',
        'CREATE TABLE smuggled (id TEXT PRIMARY KEY, secret TEXT);\n'
        "INSERT INTO smuggled VALUES ('x','undeclared');\n",
    )

    with pytest.raises(MigrationError, match='without a declared data change'):
        runner.apply()

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='smuggled'"
        ).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0] == 8
    finally:
        conn.close()
    failure = json.loads(
        (tmp_path / 'reports' / 'latest-failed.json').read_text(encoding='utf-8')
    )
    assert failure['failed_stage'] == 'validate'
    assert failure['ok'] is False
    assert 'new table smuggled' in failure['error']
    # Nothing was committed, so the post-run state is still internally consistent.
    assert failure['identity']['changed_tables'] == []


# ----------------------------------------------------- expectation enforcement


def test_declared_insert_with_wrong_values_is_rejected(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _add_pending(
        tmp_path,
        versions,
        '9900_bad_seed.sql',
        "INSERT INTO brands(id,name,color) VALUES('seed','错误名称','#ffffff');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='brands',
                insert_ids=('seed',),
                expect_inserted=(('seed', (('name', '期望名称'),)),),
            ),
        ),
    )

    with pytest.raises(MigrationError, match='expected'):
        runner.apply()
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM brands WHERE id='seed'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_declared_update_must_reach_the_expected_value(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        conn.execute("INSERT INTO brands VALUES('x','X','#000000')")
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,created_at)"
            " VALUES('o','x','q','a','completed','2026-01-01')"
        )
        conn.execute(
            "INSERT INTO diagnoses(id,brand_id,observation_id,kind,title,observation,"
            "hypothesis,suggested_action,acceptance,status,created_at)"
            " VALUES('d','x','o','kind','t','o','h','a','acc','open','2026-01-01')"
        )
        conn.commit()
    finally:
        conn.close()

    _add_pending(
        tmp_path,
        versions,
        '9900_half_retire.sql',
        "UPDATE diagnoses SET status='retired' WHERE kind='kind' AND status='open';\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='diagnoses',
                columns=('status',),
                predicate="kind='kind' AND status='open'",
                expect_after="status='superseded'",
            ),
        ),
    )

    with pytest.raises(MigrationError, match='do not satisfy'):
        runner.apply()
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute('SELECT status FROM diagnoses').fetchone()[0] == 'open'
    finally:
        conn.close()


# ------------------------------------------------- schema fingerprint details


def test_composite_foreign_key_grouping_and_order(tmp_path):
    from workbench.migrations.schema import describe_schema

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('CREATE TABLE parent (a TEXT, b TEXT, PRIMARY KEY(a,b))')
        conn.execute(
            'CREATE TABLE child (x TEXT, y TEXT,'
            ' FOREIGN KEY (x,y) REFERENCES parent(a,b) ON DELETE CASCADE)'
        )
        described = describe_schema(conn)['tables']['child']
    finally:
        conn.close()

    assert described['foreign_keys'] == [
        ['parent', [['x', 'a'], ['y', 'b']], 'NO ACTION', 'CASCADE', 'NONE']
    ]


def test_index_columns_use_seqno_order(tmp_path):
    from workbench.migrations.schema import describe_schema

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('CREATE TABLE t (a TEXT, b TEXT, c TEXT)')
        conn.execute('CREATE UNIQUE INDEX t_abc ON t(c,b,a)')
        described = describe_schema(conn)['tables']['t']
    finally:
        conn.close()

    index = next(item for item in described['indexes'] if item[0] == 't_abc')
    assert [column[0] for column in index[4]] == ['c', 'b', 'a']
    assert index[1] == 1


def test_column_collation_is_part_of_the_fingerprint(tmp_path):
    from workbench.migrations.schema import describe_schema, diff_schema

    def build(sql):
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(sql)
            return describe_schema(conn)
        finally:
            conn.close()

    plain = build('CREATE TABLE t (name TEXT)')
    nocase = build('CREATE TABLE t (name TEXT COLLATE NOCASE)')
    assert plain != nocase
    assert diff_schema(nocase, plain)


def test_table_constraint_order_is_part_of_the_fingerprint():
    from workbench.migrations.schema import describe_schema, diff_schema

    def build(sql):
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(sql)
            return describe_schema(conn)
        finally:
            conn.close()

    forward = build('CREATE TABLE t (a TEXT, b TEXT, UNIQUE(a,b))')
    backward = build('CREATE TABLE t (a TEXT, b TEXT, UNIQUE(b,a))')
    assert forward != backward
    assert diff_schema(backward, forward)


def test_schema_migrations_shape_includes_not_null(tmp_path):
    from workbench.migrations.runner import _verify_schema_migrations

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            'CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY,'
            ' name TEXT, checksum TEXT, applied_at TEXT, duration_ms INTEGER)'
        )
        with pytest.raises(MigrationError, match='NOT NULL'):
            _verify_schema_migrations(conn)
    finally:
        conn.close()


COMPOSITE_VERSION_TABLE = (
    'CREATE TABLE schema_migrations ('
    'version INTEGER NOT NULL, name TEXT NOT NULL, checksum TEXT NOT NULL,'
    ' applied_at TEXT NOT NULL, duration_ms INTEGER NOT NULL,'
    ' PRIMARY KEY(version, name))'
)


def test_schema_migrations_rejects_a_composite_primary_key():
    """version.pk == 1 is not enough: (version, name) is a different table."""
    from workbench.migrations.runner import _verify_schema_migrations

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(COMPOSITE_VERSION_TABLE)
        with pytest.raises(MigrationError, match='sole INTEGER PRIMARY KEY'):
            _verify_schema_migrations(conn)
    finally:
        conn.close()


def test_verify_and_preflight_reject_a_drifted_version_table(tmp_path):
    """The business diff excludes the version table; this closes that hole."""
    database = init_database(tmp_path / 'app.db')
    conn = sqlite3.connect(database)
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(
            'ALTER TABLE schema_migrations RENAME TO schema_migrations_old'
        )
        conn.execute(COMPOSITE_VERSION_TABLE)
        conn.execute(
            'INSERT INTO schema_migrations '
            '(version,name,checksum,applied_at,duration_ms) '
            'SELECT version,name,checksum,applied_at,duration_ms '
            'FROM schema_migrations_old'
        )
        conn.execute('DROP TABLE schema_migrations_old')
        conn.commit()
    finally:
        conn.close()

    result = _runner(tmp_path).verify()
    assert result['ok'] is False
    assert any(
        problem['stage'] == 'version_table' for problem in result['problems']
    ), result['problems']
    assert preflight_database(database, mode='real')['ok'] is False


# ------------------------------------------------------ init / restore edges


def test_failed_init_on_an_empty_file_leaves_it_retryable(tmp_path):
    broken = tmp_path / 'broken_versions'
    broken.mkdir()
    (broken / '0001_ok.sql').write_text('CREATE TABLE ok (id TEXT);\n', encoding='utf-8')
    (broken / '0002_broken.sql').write_text(
        'CREATE TABLE ok2 (id TEXT);\nINSERT INTO missing (id) VALUES (1);\n',
        encoding='utf-8',
    )

    database = tmp_path / 'empty.db'
    database.write_bytes(b'')
    runner = _runner(tmp_path, broken, db_name='empty.db')

    with pytest.raises(MigrationError):
        runner.init(mode='real')

    assert database.exists()
    assert database.read_bytes() == b''
    assert _runner(tmp_path, db_name='empty.db').inspect()['classification'] == 'empty'
    assert _runner(tmp_path, db_name='empty.db').init(mode='real')['ok'] is True


def test_restore_requires_a_workspace_marker(tmp_path):
    from scripts.workbench import backup_database, restore_database

    source = create_legacy_database(tmp_path / 'legacy.db')
    backup = tmp_path / 'backup.db'
    backup_database(source, backup)

    with pytest.raises(ValueError, match='工作空间标记'):
        restore_database(backup, tmp_path / 'restored.db')


def test_restore_uses_the_recorded_environment(tmp_path):
    from scripts.workbench import backup_database, restore_database

    source = init_database(tmp_path / 'demo.db', mode='demo')
    backup = tmp_path / 'backup.db'
    backup_database(source, backup)

    restored = tmp_path / 'restored.db'
    restore_database(backup, restored)

    assert preflight_database(restored, mode='demo')['ok'] is True
    assert preflight_database(restored, mode='real')['ok'] is False


def test_store_connect_never_recreates_a_deleted_database(tmp_path):
    database = init_database(tmp_path / 'app.db')
    store = Store(database)
    database.unlink()

    with pytest.raises(FileNotFoundError), store.connect():
        pass
    assert not database.exists()


# ------------------------------------------------ v2 legacy extra.is_mock evidence


def _assert_untouched(database, tmp_path, before_state, before_bytes):
    assert _database_state(database) == before_state
    assert database.read_bytes() == before_bytes
    assert not (tmp_path / 'backups').exists()
    assert not (tmp_path / 'reports').exists()


def test_v2_demo_questions_cannot_be_adopted_as_real(tmp_path):
    database = _v2_legacy_with_questions(tmp_path, ('{"is_mock":1}', '{"is_mock":1}'))
    before_state = _database_state(database)
    before_bytes = database.read_bytes()

    with pytest.raises(MigrationError, match='environment identity'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    _assert_untouched(database, tmp_path, before_state, before_bytes)
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'"
        ).fetchone()[0] == 0


def test_v2_real_questions_cannot_be_adopted_as_demo(tmp_path):
    database = _v2_legacy_with_questions(tmp_path, ('{}', '{}'))
    before_state = _database_state(database)
    before_bytes = database.read_bytes()

    with pytest.raises(MigrationError, match='environment identity'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='demo')

    _assert_untouched(database, tmp_path, before_state, before_bytes)


def test_v2_unreadable_extra_json_fails_closed(tmp_path):
    database = _v2_legacy_with_questions(tmp_path, ('{not json',))
    before_state = _database_state(database)
    before_bytes = database.read_bytes()

    with pytest.raises(MigrationError, match='environment identity'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    _assert_untouched(database, tmp_path, before_state, before_bytes)


def test_v2_out_of_range_extra_is_mock_fails_closed(tmp_path):
    database = _v2_legacy_with_questions(tmp_path, ('{"is_mock":2}',))
    before_state = _database_state(database)
    before_bytes = database.read_bytes()

    with pytest.raises(MigrationError, match='environment identity'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    _assert_untouched(database, tmp_path, before_state, before_bytes)


# ----------------------------------------------------------- init safety


def test_view_only_database_is_not_empty_and_is_never_deleted(tmp_path):
    database = tmp_path / 'view-only.db'
    conn = sqlite3.connect(database)
    try:
        conn.execute('CREATE VIEW v AS SELECT 1 AS one')
        conn.commit()
    finally:
        conn.close()
    before_bytes = database.read_bytes()

    runner = _runner(tmp_path, db_name='view-only.db')
    inspection = runner.inspect()
    assert inspection['classification'] == 'unknown_or_drifted'
    assert 'view' in inspection['detail']

    with pytest.raises(MigrationError, match='only accepts a missing or empty'):
        runner.init(mode='real')

    assert database.exists()
    assert database.read_bytes() == before_bytes
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='v'"
        ).fetchone()[0] == 1


def test_failed_init_restores_the_original_bytes(tmp_path):
    broken = tmp_path / 'broken_versions'
    broken.mkdir()
    (broken / '0001_ok.sql').write_text('CREATE TABLE ok (id TEXT);\n', encoding='utf-8')
    (broken / '0002_broken.sql').write_text(
        'CREATE TABLE ok2 (id TEXT);\nINSERT INTO missing (id) VALUES (1);\n',
        encoding='utf-8',
    )
    database = tmp_path / 'empty.db'
    database.write_bytes(b'')
    original = database.read_bytes()

    with pytest.raises(MigrationError):
        _runner(tmp_path, broken, db_name='empty.db').init(mode='real')

    assert database.read_bytes() == original
    assert _runner(tmp_path, db_name='empty.db').inspect()['classification'] == 'empty'


# ------------------------------------------- init file ownership edges (iter 5)


def test_claim_empty_file_uses_one_open_descriptor(tmp_path, monkeypatch):
    """Identity and original bytes must not come from two separate path reads."""
    from pathlib import Path

    target = tmp_path / 'app.db'
    target.write_bytes(b'')

    def forbidden(self, *args, **kwargs):
        raise AssertionError('path-based read_bytes would race a file swap')

    monkeypatch.setattr(Path, 'read_bytes', forbidden)
    identity, original = _runner(tmp_path)._claim_target_file('empty')

    assert original == b''
    assert identity == (
        os.stat(target).st_dev, os.stat(target).st_ino
    )


@pytest.mark.parametrize('classification', ('empty', 'missing'))
def test_release_refuses_a_file_replaced_by_a_foreign_process(
    tmp_path, classification
):
    """A non-cooperative swap must never be cleaned up as our own file."""
    runner = _runner(tmp_path, db_name='app.db')
    if classification == 'empty':
        (tmp_path / 'app.db').write_bytes(b'')
    identity, original = runner._claim_target_file(classification)
    foreign = tmp_path / 'foreign.db'
    foreign.write_bytes(b'foreign database')
    # Both files exist at the same time, so the replacement keeps its own inode.
    os.replace(foreign, runner.db_path)

    with pytest.raises(MigrationError, match='不属于本次操作'):
        runner._release_target_file(identity, original)

    assert runner.db_path.read_bytes() == b'foreign database'


# ------------------------------------------------ declared new-table rows


def test_declared_new_table_rows_are_accepted(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        'CREATE TABLE new_config (id TEXT PRIMARY KEY, value TEXT);\n'
        "INSERT INTO new_config VALUES('cfg','on');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='new_config',
                insert_ids=('cfg',),
                expect_inserted=(('cfg', (('value', 'on'),)),),
            ),
        ),
    )

    report = runner.apply()

    assert report['ok'] is True
    assert report['identity']['changed_tables'] == ['new_config']
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute('SELECT value FROM new_config').fetchone()[0] == 'on'
    finally:
        conn.close()


def test_declared_new_table_with_wrong_value_is_rejected(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        'CREATE TABLE new_config (id TEXT PRIMARY KEY, value TEXT);\n'
        "INSERT INTO new_config VALUES('cfg','tampered');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='new_config',
                insert_ids=('cfg',),
                expect_inserted=(('cfg', (('value', 'on'),)),),
            ),
        ),
    )

    with pytest.raises(MigrationError, match='expected'):
        runner.apply()

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='new_config'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_declared_new_table_with_extra_row_is_rejected(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        'CREATE TABLE new_config (id TEXT PRIMARY KEY, value TEXT);\n'
        "INSERT INTO new_config VALUES('cfg','on');\n"
        "INSERT INTO new_config VALUES('sneaky','on');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='new_config',
                insert_ids=('cfg',),
                expect_inserted=(('cfg', (('value', 'on'),)),),
            ),
        ),
    )

    with pytest.raises(MigrationError, match='undeclared record'):
        runner.apply()


# ------------------------------------------------------- startup/migration gate


def test_startup_gate_blocks_migration_while_an_app_starts(tmp_path):
    from workbench.migrations.gate import startup_gate

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    with startup_gate(
        tmp_path / 'app.db', busy_detail='应用正在启动'
    ), pytest.raises(MigrationError, match='启动'):
        runner.apply()

    assert runner.apply()['ok'] is True


def test_startup_gate_blocks_a_second_startup(tmp_path):
    from workbench.migrations.gate import startup_gate

    database = init_database(tmp_path / 'app.db')
    with startup_gate(database, busy_detail='迁移进行中'), pytest.raises(
        MigrationError, match='另一个进程'
    ), startup_gate(database):
        pass


def test_wrong_lock_order_cannot_deadlock(tmp_path):
    """An app holding its runtime lock never blocks a migration's gate check."""
    from core.execution_lock import ExecutionLock

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    with ExecutionLock(
        (tmp_path / 'app.db').resolve().parent / 'server.lock'
    ), pytest.raises(MigrationError, match='被占用'):
        runner.apply()

    assert runner.apply()['ok'] is True


def test_multi_process_gate_blocks_migration(tmp_path):
    import subprocess
    import sys
    import textwrap
    import time

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_marker.sql', 'CREATE TABLE marker (id TEXT);\n')

    database = tmp_path / 'app.db'
    ready = tmp_path / 'gate-ready'
    script = textwrap.dedent(
        f"""
        import time
        from pathlib import Path
        from workbench.migrations.gate import startup_gate

        with startup_gate(Path({str(database)!r})):
            Path({str(ready)!r}).write_text('ready', encoding='utf-8')
            time.sleep(15)
        """
    )
    process = subprocess.Popen([sys.executable, '-c', script], cwd=str(REPO_ROOT))
    try:
        deadline = time.monotonic() + 15
        while not ready.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail('helper process exited before taking the gate')
            time.sleep(0.02)
        assert ready.exists(), 'helper process never acquired the gate'

        with pytest.raises(MigrationError, match='启动'):
            runner.apply()
    finally:
        process.terminate()
        process.wait(timeout=15)

    assert runner.apply()['ok'] is True


# ----------------------------------------------------- interrupted baseline


def test_interrupted_baseline_is_resumable(tmp_path):
    _v2_legacy_with_questions(tmp_path, ('{}', '{}'))
    versions = _copied(tmp_path)
    _add_pending(
        tmp_path,
        versions,
        '9900_broken.sql',
        'CREATE TABLE broken_step (id TEXT);\nINSERT INTO nope (id) VALUES (1);\n',
    )
    runner = _runner(tmp_path, versions, db_name='legacy.db')

    with pytest.raises(MigrationError):
        runner.baseline(mode='real')

    inspection = runner.inspect()
    assert inspection['classification'] == 'versioned'
    assert runner._has_mode_marker() is False
    with pytest.raises(MigrationError, match='baseline was interrupted'):
        runner.apply()

    (versions / '9900_broken.sql').unlink()
    result = runner.baseline(mode='real')

    assert result['ok'] is True
    assert result['resumed'] is True
    assert runner._has_mode_marker() is True
    assert runner.verify()['ok'] is True


def test_apply_refuses_a_versioned_database_without_marker(tmp_path):
    database = init_database(tmp_path / 'app.db')
    with sqlite3.connect(database) as conn:
        conn.execute("DELETE FROM runtime_state WHERE key='workspace_mode'")

    with pytest.raises(MigrationError, match='baseline was interrupted'):
        _runner(tmp_path).apply()


# --------------------------------------------------- cross-platform locking


def test_no_migration_module_imports_fcntl_directly():
    import workbench.migrations

    package = Path(workbench.migrations.__file__).parent
    offenders = [
        path.name
        for path in package.glob('*.py')
        if 'import fcntl' in path.read_text(encoding='utf-8')
    ]
    assert offenders == [], f'fcntl must stay behind core.execution_lock: {offenders}'


# ------------------------------------------------------- table options drift


def test_table_options_are_part_of_the_fingerprint():
    from workbench.migrations.schema import describe_schema, diff_schema

    def build(sql):
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(sql)
            return describe_schema(conn)
        finally:
            conn.close()

    plain = build('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')
    strict = build('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT) STRICT')
    assert plain['tables']['t']['options'] != strict['tables']['t']['options']
    assert diff_schema(strict, plain)

    seq = build('CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT)')
    assert seq['tables']['t']['options'][2] is True
    assert diff_schema(seq, plain)


# ------------------------------------------------ concurrent init (P1, iter 3)


def _spawn_init(database, go, backup, reports):
    import subprocess
    import sys
    import textwrap

    script = textwrap.dedent(
        f"""
        import sys, time
        from pathlib import Path
        from workbench.migrations.runner import MigrationError, MigrationRunner

        database = Path({str(database)!r})
        go = Path({str(go)!r})
        deadline = time.monotonic() + 30
        while not go.exists():
            if time.monotonic() > deadline:
                sys.exit(4)
            time.sleep(0.005)
        runner = MigrationRunner(
            database,
            backup_dir=Path({str(backup)!r}),
            report_dir=Path({str(reports)!r}),
        )
        try:
            runner.init(mode='real')
        except MigrationError as exc:
            print('refused:', exc)
            sys.exit(3)
        print('ok')
        """
    )
    return subprocess.Popen(
        [sys.executable, '-c', script],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.mark.parametrize('existing_empty_file', (False, True))
def test_concurrent_init_keeps_the_winner_database(tmp_path, existing_empty_file):
    """Two processes initialising the same target: one wins, none is deleted."""
    database = tmp_path / 'app.db'
    if existing_empty_file:
        database.write_bytes(b'')
    go = tmp_path / 'go'
    processes = [
        _spawn_init(database, go, tmp_path / 'backups', tmp_path / 'reports')
        for _ in range(3)
    ]
    go.write_text('go', encoding='utf-8')
    results = []
    try:
        for process in processes:
            output, _ = process.communicate(timeout=90)
            results.append((process.returncode, output))
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=30)

    codes = sorted(code for code, _ in results)
    assert codes == [0, 3, 3], results

    # The winner's database must be complete and intact.
    runner = _runner(tmp_path)
    assert runner.verify()['ok'] is True
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0] == 8
        assert conn.execute(
            "SELECT value FROM runtime_state WHERE key='workspace_mode'"
        ).fetchone()[0] == '"real"'


# ------------------------------------------------ new-table full row (P1, iter 3)


NEW_TABLE_SQL = 'CREATE TABLE new_config (id TEXT PRIMARY KEY, value TEXT, secret TEXT);\n'


def _new_table_rule(columns):
    from workbench.migrations.dataprotect import ChangeRule

    return ChangeRule(
        table='new_config',
        insert_ids=('cfg',),
        expect_inserted=(('cfg', columns),),
    )


def test_new_table_full_row_declaration_is_accepted(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        NEW_TABLE_SQL + "INSERT INTO new_config VALUES('cfg','on',NULL);\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (_new_table_rule((('value', 'on'), ('secret', None))),),
    )

    report = runner.apply()

    assert report['ok'] is True
    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            'SELECT value, secret FROM new_config'
        ).fetchall() == [('on', None)]
    finally:
        conn.close()


def test_new_table_row_with_undeclared_column_is_rejected(tmp_path, monkeypatch):
    """A partially declared row would leave the other columns unreviewed."""
    import workbench.migrations.runner as runner_module

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        NEW_TABLE_SQL + "INSERT INTO new_config VALUES('cfg','on','unreviewed');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900, (_new_table_rule((('value', 'on'),)),)
    )

    with pytest.raises(MigrationError, match='must declare every non-key column'):
        runner.apply()

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='new_config'"
        ).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0] == 8
    finally:
        conn.close()


def test_new_table_undeclared_column_value_cannot_drift(tmp_path, monkeypatch):
    """Declaring the column is not enough: its value must match too."""
    import workbench.migrations.runner as runner_module

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(
        tmp_path,
        versions,
        '9900_config.sql',
        NEW_TABLE_SQL + "INSERT INTO new_config VALUES('cfg','on','leaked');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (_new_table_rule((('value', 'on'), ('secret', None))),),
    )

    with pytest.raises(MigrationError, match='secret='):
        runner.apply()


def test_declared_insert_that_never_happens_is_rejected(tmp_path, monkeypatch):
    import workbench.migrations.runner as runner_module

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _add_pending(tmp_path, versions, '9900_config.sql', NEW_TABLE_SQL)
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (_new_table_rule((('value', 'on'), ('secret', None))),),
    )

    with pytest.raises(MigrationError, match='did not insert declared record'):
        runner.apply()


# ------------------------------------------- resumed baseline proof (P1, iter 3)


def _interrupted_baseline(tmp_path, values=('{}',)):
    """Adopt a v2 database with a broken pending migration, then fix the file."""
    database = _v2_legacy_with_questions(tmp_path, values)
    versions = _copied(tmp_path)
    _add_pending(
        tmp_path,
        versions,
        '9900_broken.sql',
        'CREATE TABLE broken_step (id TEXT);\nINSERT INTO nope (id) VALUES (1);\n',
    )
    runner = _runner(tmp_path, versions, db_name='legacy.db')
    with pytest.raises(MigrationError):
        runner.baseline(mode='real')
    assert runner._has_mode_marker() is False
    (versions / '9900_broken.sql').unlink()
    return database, versions, runner


def test_resumed_baseline_refuses_a_drifted_database(tmp_path):
    """A drifted resumed database must never receive a workspace marker."""
    database, _, runner = _interrupted_baseline(tmp_path)
    with sqlite3.connect(database) as conn:
        conn.execute('DROP INDEX discovery_slots_window')

    with pytest.raises(MigrationError):
        runner.baseline(mode='real')
    assert runner._has_mode_marker() is False


def test_resumed_baseline_proves_structure_inside_the_transaction(
    tmp_path, monkeypatch
):
    """Drift introduced after the lock-time inspect still blocks the claim."""
    import workbench.migrations.runner as runner_module

    _, _, runner = _interrupted_baseline(tmp_path)
    real_adoption_problems = runner_module.adoption_problems

    def drift_while_holding_the_write_lock(conn, mode):
        problems = real_adoption_problems(conn, mode)
        if conn.in_transaction:
            # Same connection, same transaction: this is exactly what a drifted
            # database looks like at commit time. The rollback undoes it.
            conn.execute('DROP INDEX discovery_slots_window')
        return problems

    monkeypatch.setattr(
        runner_module, 'adoption_problems', drift_while_holding_the_write_lock
    )

    with pytest.raises(MigrationError, match='does not match its recorded versions'):
        runner.baseline(mode='real')
    assert runner._has_mode_marker() is False

    monkeypatch.setattr(runner_module, 'adoption_problems', real_adoption_problems)
    result = runner.baseline(mode='real')
    assert result['ok'] is True
    assert result['resumed'] is True
    assert runner.verify()['ok'] is True


def test_rejected_baseline_leaves_no_backup_file(tmp_path, monkeypatch):
    """The backup is taken only after the last pre-write check."""
    import workbench.migrations.runner as runner_module

    database = _v2_legacy_with_questions(tmp_path, ('{}',))
    real_adoption_problems = runner_module.adoption_problems

    def late_conflict(conn, mode):
        if conn.in_transaction:
            return [{'stage': 'mode', 'detail': 'simulated late conflict'}]
        return real_adoption_problems(conn, mode)

    monkeypatch.setattr(runner_module, 'adoption_problems', late_conflict)

    before = _database_state(database)
    with pytest.raises(MigrationError, match='simulated late conflict'):
        _runner(tmp_path, db_name='legacy.db').baseline(mode='real')

    assert _database_state(database) == before
    assert not (tmp_path / 'backups').exists()
    assert not (tmp_path / 'reports').exists()


# ------------------------------------------------------- import lock (P1, iter 3)


def test_import_refuses_while_a_worker_holds_the_lock(tmp_path, monkeypatch, capsys):
    import subprocess
    import sys
    import textwrap
    import time

    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    payload = tmp_path / 'records.json'
    payload.write_text(json.dumps({'questions': []}), encoding='utf-8')
    ready = tmp_path / 'worker-ready'
    script = textwrap.dedent(
        f"""
        import time
        from pathlib import Path
        from core.execution_lock import ExecutionLock

        with ExecutionLock(Path({str(database.parent / 'worker.lock')!r})):
            Path({str(ready)!r}).write_text('ready', encoding='utf-8')
            time.sleep(15)
        """
    )
    process = subprocess.Popen([sys.executable, '-c', script], cwd=str(REPO_ROOT))
    try:
        deadline = time.monotonic() + 15
        while not ready.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail('helper process exited before taking worker.lock')
            time.sleep(0.02)
        assert ready.exists(), 'helper process never acquired worker.lock'

        monkeypatch.setattr(
            sys,
            'argv',
            [
                'workbench.py',
                'import',
                '--database',
                str(database),
                '--input',
                str(payload),
                '--source',
                'feishu_v1',
            ],
        )
        code = cli()
    finally:
        process.terminate()
        process.wait(timeout=15)

    assert code == 1
    assert 'Worker' in capsys.readouterr().err


def test_import_runs_when_no_worker_holds_the_lock(tmp_path, monkeypatch, capsys):
    import sys

    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    payload = tmp_path / 'records.json'
    payload.write_text(json.dumps({'questions': []}), encoding='utf-8')
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'workbench.py',
            'import',
            '--database',
            str(database),
            '--input',
            str(payload),
            '--source',
            'feishu_v1',
        ],
    )

    assert cli() == 0
    capsys.readouterr()
    # The lock is released afterwards, so a Worker can start again.
    from core.execution_lock import ExecutionLock

    with ExecutionLock(database.parent / 'worker.lock'):
        pass


# ---------------------------------------------- combined table options (P2, iter 3)


@pytest.mark.parametrize(
    'suffix', ('STRICT, WITHOUT ROWID', 'WITHOUT ROWID, STRICT')
)
def test_combined_table_options_are_parsed(suffix):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f'CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT) {suffix}')
        options = describe_schema(conn)['tables']['t']['options']
    finally:
        conn.close()

    assert options == [True, True, False]


# ------------------------------------------------- import maintenance policy


def _records_payload():
    return {
        'source': 'feishu_v1',
        'records': {
            'questions': [
                {
                    'record_id': 'legacy-q1',
                    'fields': {
                        'brand_id': 'hepu',
                        'prompt': '历史导入问题',
                        'is_mock': 0,
                    },
                }
            ]
        },
    }


def test_import_refuses_while_a_server_holds_the_lock(tmp_path, monkeypatch, capsys):
    """``serve --no-worker`` still writes through the API: import must wait."""
    import sys

    from core.execution_lock import ExecutionLock
    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    payload = tmp_path / 'records.json'
    payload.write_text(json.dumps(_records_payload(), ensure_ascii=False), 'utf-8')
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'workbench.py',
            'import',
            '--database',
            str(database),
            '--input',
            str(payload),
            '--source',
            'feishu_v1',
        ],
    )

    with ExecutionLock(database.parent / 'server.lock'):
        code = cli()

    assert code == 1
    assert '工作台服务' in capsys.readouterr().err
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT COUNT(*) FROM questions').fetchone()[0] == 0


def test_api_import_is_refused_while_the_service_runs(tmp_path):
    """The API process cannot take the maintenance exclusion, so it refuses."""
    from fastapi.testclient import TestClient

    from workbench.api import create_app

    class RuntimeStub:
        demo = False

        def health(self):
            return {}

        def capabilities(self):
            return {}

    database = init_database(tmp_path / 'app.db')
    client = TestClient(
        create_app(Store(database), RuntimeStub()), base_url='http://localhost'
    )

    response = client.post('/api/import', json=_records_payload())

    assert response.status_code == 409, response.text
    assert '维护写入' in response.json()['detail']
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT COUNT(*) FROM questions').fetchone()[0] == 0


def test_failed_import_releases_the_maintenance_lock(tmp_path, monkeypatch, capsys):
    import sys

    from core.execution_lock import ExecutionLock
    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    payload = tmp_path / 'records.json'
    payload.write_text('{not json', encoding='utf-8')
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'workbench.py',
            'import',
            '--database',
            str(database),
            '--input',
            str(payload),
            '--source',
            'feishu_v1',
        ],
    )

    assert cli() == 1
    capsys.readouterr()
    with ExecutionLock(database.parent / 'worker.lock'):
        pass


# ------------------------------------------- resume: complete version prefix


def test_resume_refuses_a_gap_in_the_version_records(tmp_path):
    """A missing 0003 must never be back-registered without running its backfill."""
    database = init_database(tmp_path / 'app.db')
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO questions(id,brand_id,prompt,is_mock,created_at,updated_at,extra)"
            " VALUES('q1','hepu','问题',0,'2026-01-01','2026-01-01','{\"is_mock\":1}')"
        )
        conn.execute('DELETE FROM schema_migrations WHERE version=3')
        conn.execute("DELETE FROM runtime_state WHERE key='workspace_mode'")
        conn.commit()

    runner = _runner(tmp_path)
    with pytest.raises(MigrationError, match='complete prefix'):
        runner.baseline(mode='real')

    assert runner._has_mode_marker() is False
    assert not (tmp_path / 'backups').exists()
    with sqlite3.connect(database) as conn:
        versions = [row[0] for row in conn.execute(
            'SELECT version FROM schema_migrations ORDER BY version'
        )]
        assert versions == [1, 2, 4, 5, 6, 7, 8], '0003 must not be back-registered'
        assert conn.execute(
            "SELECT is_mock FROM questions WHERE id='q1'"
        ).fetchone()[0] == 0


def test_resume_verifies_the_version_table_before_backing_up(tmp_path):
    """A malformed version table is rejected before any backup is written."""
    database, _, runner = _interrupted_baseline(tmp_path)
    # The interrupted run already produced a backup; this attempt must add none.
    existing = sorted((tmp_path / 'backups').glob('*'))
    with sqlite3.connect(database) as conn:
        conn.execute('ALTER TABLE schema_migrations ADD COLUMN extra TEXT')
        conn.commit()

    with pytest.raises(MigrationError, match='schema_migrations'):
        runner.baseline(mode='real')

    assert runner._has_mode_marker() is False
    assert sorted((tmp_path / 'backups').glob('*')) == existing


# ------------------------------------------------ declared seed must exist


def test_declared_brand_seed_that_is_missing_is_rejected(tmp_path, monkeypatch):
    """0006-style seeds are only safe if every declared id really appears."""
    import workbench.migrations.runner as runner_module
    from workbench.migrations.dataprotect import ChangeRule

    versions = _copied(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    # A seed migration that forgets one of its declared brands.
    _add_pending(
        tmp_path,
        versions,
        '9900_partial_seed.sql',
        "INSERT INTO brands(id,name,color) VALUES('scripted','脚本品牌','#000000');\n",
    )
    monkeypatch.setitem(
        runner_module.MUTATIONS,
            9900,
        (
            ChangeRule(
                table='brands',
                insert_ids=('scripted', 'forgotten'),
                expect_inserted=(
                    ('scripted', (('name', '脚本品牌'), ('color', '#000000'))),
                    ('forgotten', (('name', '缺失品牌'), ('color', None))),
                ),
            ),
        ),
    )

    with pytest.raises(MigrationError, match='declared insert'):
        runner.apply()

    with sqlite3.connect(tmp_path / 'app.db') as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM brands WHERE id='scripted'"
        ).fetchone()[0] == 0


# ------------------------------------- import environment isolation (P1, iter 5)


def _import_argv(database, payload, *, demo=False):
    argv = [
        'workbench.py', 'import',
        '--database', str(database),
        '--input', str(payload),
        '--source', 'feishu_v1',
    ]
    if demo:
        argv.append('--demo')
    return argv


def _question_row(record_id, **fields):
    return {
        'record_id': record_id,
        'fields': {'brand_id': 'hepu', 'prompt': '历史导入问题', **fields},
    }


def test_demo_cli_import_is_refused_with_zero_writes(
    tmp_path, monkeypatch, capsys
):
    """--demo must not replay formal history (missing is_mock -> 0) at all."""
    import sys

    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'demo.db', mode='demo')
    payload = tmp_path / 'records.json'
    payload.write_text(
        json.dumps({'questions': [_question_row('q1')], 'observations': [
            {'record_id': 'o1', 'fields': {
                'brand_id': 'hepu', 'question_id': 'q1', 'answer': '公开资料',
            }}
        ]}, ensure_ascii=False),
        encoding='utf-8',
    )
    before = _database_state(database)
    before_bytes = database.read_bytes()
    before_names = sorted(path.name for path in tmp_path.iterdir())

    monkeypatch.setattr(
        sys, 'argv', _import_argv(database, payload, demo=True)
    )
    assert cli() == 1
    assert '演示模式不允许导入正式历史' in capsys.readouterr().err

    assert _database_state(database) == before, 'no business row may be written'
    assert database.read_bytes() == before_bytes
    assert sorted(path.name for path in tmp_path.iterdir()) == before_names, (
        'the refusal happens before any gate or lock file is created'
    )


def test_real_cli_import_refuses_mock_records_with_zero_writes(
    tmp_path, monkeypatch, capsys
):
    """An explicit is_mock=1 anywhere blocks the import before the first write."""
    import sys

    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    _execute(
        database,
        "INSERT INTO questions(id,brand_id,prompt,is_mock,created_at,updated_at,extra)"
        " VALUES('existing','hepu','既有正式问题',0,'2026-01-01','2026-01-01','{}')",
    )
    payload = tmp_path / 'records.json'
    payload.write_text(
        json.dumps({
            'questions': [
                _question_row('valid-q'),
                _question_row('mock-q', is_mock=1),
            ],
            'observations': [
                {'record_id': 'mock-o', 'fields': {
                    'brand_id': 'hepu', 'question_id': 'valid-q',
                    'answer': '模拟回答', 'is_mock': '1',
                }}
            ],
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    before = _database_state(database)
    before_bytes = database.read_bytes()
    before_names = {path.name for path in tmp_path.iterdir()}

    monkeypatch.setattr(sys, 'argv', _import_argv(database, payload))
    assert cli() == 1
    assert '模拟记录' in capsys.readouterr().err

    assert _database_state(database) == before, (
        'no partial import, no quarantine row and no change to existing rows'
    )
    assert database.read_bytes() == before_bytes
    # Unlike the --demo refusal (which happens before any gate), a real-mode
    # refusal happens *after* startup_gate/maintenance_write. ExecutionLock
    # creates its file with open('a+b') and keeps it on release, so worker.lock
    # is a coordination artefact that is expected here. Pin the real behaviour
    # rather than claiming that no lock file is ever created.
    added = {path.name for path in tmp_path.iterdir()} - before_names
    assert added == {'worker.lock'}, added
    assert not {name for name in added if name.endswith('.db')}, (
        'no business database file may be created by a refused import'
    )
    conn = sqlite3.connect(
        f'{database.resolve().as_uri()}?mode=ro', uri=True
    )
    try:
        assert conn.execute(
            'SELECT COUNT(*) FROM import_quarantine'
        ).fetchone()[0] == 0
        assert conn.execute(
            'SELECT COUNT(*) FROM questions'
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_real_cli_import_refuses_explicit_null_with_zero_writes(
    tmp_path, monkeypatch, capsys
):
    """JSON ``"is_mock": null`` from the CLI is not a missing field."""
    import sys

    from scripts.workbench import main as cli

    database = init_database(tmp_path / 'app.db')
    payload = tmp_path / 'records.json'
    payload.write_text(
        json.dumps({
            'questions': [
                _question_row('valid-q'),
                _question_row('null-q', is_mock=None),
            ],
            'observations': [
                {'record_id': 'null-o', 'fields': {
                    'brand_id': 'hepu', 'answer': '公开资料', 'is_mock': None,
                }}
            ],
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    assert '"is_mock": null' in payload.read_text(encoding='utf-8')
    before = _database_state(database)
    before_bytes = database.read_bytes()

    monkeypatch.setattr(sys, 'argv', _import_argv(database, payload))
    assert cli() == 1
    assert '显式为 null' in capsys.readouterr().err

    assert _database_state(database) == before
    assert database.read_bytes() == before_bytes
    conn = sqlite3.connect(
        f'{database.resolve().as_uri()}?mode=ro', uri=True
    )
    try:
        assert conn.execute(
            'SELECT COUNT(*) FROM import_quarantine'
        ).fetchone()[0] == 0
        assert conn.execute(
            'SELECT COUNT(*) FROM questions'
        ).fetchone()[0] == 0
        assert conn.execute(
            'SELECT COUNT(*) FROM observations'
        ).fetchone()[0] == 0
    finally:
        conn.close()
