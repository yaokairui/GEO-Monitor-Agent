"""Migration runner guarantees on temporary databases only.

The runner is the only code allowed to create or upgrade the schema, so these
tests exercise the real lifecycle: ``init`` for a new database, ``baseline`` for
a known legacy database, ``apply`` for pending versions, and read-only
``inspect`` / ``status`` / ``check`` / ``verify``.
"""

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from db_fixture import create_legacy_database, make_store

import workbench.migrations.runner as runner_module
from workbench.migrations.runner import (
    REPO_ROOT,
    MigrationError,
    MigrationRunner,
    MigrationStageError,
    main,
)
from workbench.store import now

VERSIONS = REPO_ROOT / 'workbench' / 'migrations' / 'versions'
AUTHORITATIVE_SQL = VERSIONS / '0001_add_schema_migrations.sql'
PUBLISHED = tuple(sorted(VERSIONS.glob('*.sql')))


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def published_sql_is_untouched():
    """No test may edit a published migration file."""
    before = {path.name: _sha256(path) for path in PUBLISHED}
    yield
    assert {path.name: _sha256(path) for path in PUBLISHED} == before, (
        'tests must only modify migration copies under tmp_path'
    )


def _write_migration(directory, name, sql):
    path = directory / name
    path.write_text(sql, encoding='utf-8')
    return path


def _copied_versions(tmp_path):
    """Copy the published chain so a test can append versions or edit copies."""
    versions = tmp_path / 'versions'
    versions.mkdir()
    for path in PUBLISHED:
        (versions / path.name).write_bytes(path.read_bytes())
    return versions


def _runner(tmp_path, versions=None, db_name='app.db'):
    return MigrationRunner(
        tmp_path / db_name,
        versions_dir=versions or VERSIONS,
        backup_dir=tmp_path / 'backups',
        report_dir=tmp_path / 'reports',
    )


def _initialised(tmp_path, versions=None):
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    return runner


def _row(db_path, sql, parameters=()):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, parameters).fetchone()
    finally:
        conn.close()


def _failure(tmp_path):
    return json.loads(
        (tmp_path / 'reports' / 'latest-failed.json').read_text(encoding='utf-8')
    )


# --------------------------------------------------------------------- init


def test_init_creates_full_schema_and_records_every_version(tmp_path):
    runner = _runner(tmp_path)
    assert runner.inspect()['classification'] == 'missing'

    report = runner.init(mode='real')

    assert report['ok'] is True
    assert [item['version'] for item in report['applied']] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert report['pending_after'] == []
    assert report['integrity']['integrity_check'] == 'ok'
    assert report['integrity']['foreign_key_violations'] == []
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM schema_migrations')[0] == 8
    assert runner.verify()['ok'] is True
    assert runner.inspect()['classification'] == 'versioned'


def test_init_is_refused_for_an_existing_database(tmp_path):
    runner = _runner(tmp_path)
    runner.init(mode='real')

    with pytest.raises(MigrationError, match='only accepts a missing or empty'):
        runner.init(mode='real')


def test_init_rejects_an_unsupported_mode(tmp_path):
    with pytest.raises(MigrationError, match='mode must be one of'):
        _runner(tmp_path).init(mode='staging')


def test_report_is_written_and_records_schema(tmp_path):
    runner = _runner(tmp_path)
    report = runner.init(mode='real')

    path = tmp_path / 'reports' / 'latest-apply.json'
    assert path.exists()
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert stored['ok'] is True
    assert 'schema_migrations' in stored['schema']['tables']
    assert stored['schema']['tables']['schema_migrations']['columns']
    assert Path(report['report_path']).exists()
    assert Path(report['report_path']).name.endswith('-apply.json')


# -------------------------------------------------------------------- apply


def test_apply_refuses_an_uninitialised_or_legacy_database(tmp_path):
    missing = _runner(tmp_path)
    with pytest.raises(MigrationError, match='database not found'):
        missing.apply()

    empty = tmp_path / 'empty.db'
    empty.write_bytes(b'')
    with pytest.raises(MigrationError, match='database is empty'):
        _runner(tmp_path, db_name='empty.db').apply()

    create_legacy_database(tmp_path / 'legacy.db')
    with pytest.raises(MigrationError, match='not initialized'):
        _runner(tmp_path, db_name='legacy.db').apply()


def test_checksum_drift_is_rejected(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    # Only the temporary copy may be edited; the repository file stays intact.
    version_file = versions / AUTHORITATIVE_SQL.name
    version_file.write_text(
        version_file.read_text(encoding='utf-8') + '\n-- edited\n', encoding='utf-8'
    )
    assert _sha256(version_file) != _sha256(AUTHORITATIVE_SQL)

    assert runner.plan()['drift'][0]['issue'] == 'checksum_mismatch'
    with pytest.raises(MigrationError, match='drift'):
        runner.apply()
    assert _sha256(AUTHORITATIVE_SQL) == _sha256(Path(AUTHORITATIVE_SQL))


def test_backup_is_created_before_existing_data_is_migrated(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    store = make_store(tmp_path / 'app.db')
    store.insert(
        'tasks',
        {
            'brand_id': 'hepu',
            'title': '既有任务',
            'action_type': 'create_article',
            'acceptance': '人工确认',
            'created_at': now(),
            'updated_at': now(),
        },
    )
    store.insert(
        'observations',
        {
            'id': 'obs_keep',
            'brand_id': 'hepu',
            'status': 'completed',
            'answer': '既有回答',
            'created_at': now(),
        },
    )

    _write_migration(versions, '9900_add_marker.sql', 'CREATE TABLE marker (id TEXT);\n')
    report = runner.apply()

    backup = report['backup_path']
    assert backup and Path(backup).exists()
    assert _row(backup, 'SELECT COUNT(*) FROM observations')[0] == 1
    # An empty new table is a schema change, not a data change.
    assert report['identity']['changed_tables'] == []
    for table, snapshot in report['identity']['before'].items():
        assert report['identity']['after'][table] == snapshot, table
    assert report['identity']['after']['marker']['count'] == 0
    assert [item['version'] for item in report['applied']] == [9900]
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM observations')[0] == 1


def test_failed_migration_rolls_back_and_keeps_backup(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')

    _write_migration(
        versions,
        '9900_broken.sql',
        'CREATE TABLE second_step (id TEXT PRIMARY KEY);\n'
        "INSERT INTO missing_table (id) VALUES ('x');\n",
    )

    with pytest.raises(MigrationError, match='migration failed'):
        runner.apply()

    db_path = tmp_path / 'app.db'
    assert _row(
        db_path, "SELECT COUNT(*) FROM sqlite_master WHERE name='second_step'"
    )[0] == 0
    assert _row(db_path, 'SELECT COUNT(*) FROM schema_migrations')[0] == 8
    assert (tmp_path / 'backups').is_dir()
    failure = _failure(tmp_path)
    assert failure['ok'] is False
    assert failure['failed_stage'] == 'apply'
    assert failure['failed_version'] == 9900
    assert Path(failure['backup_path']).exists()
    assert 'missing_table' in failure['error']


def test_duplicate_versions_and_invalid_names_are_rejected(tmp_path):
    versions = tmp_path / 'versions'
    versions.mkdir()
    _write_migration(versions, '0001_one.sql', 'CREATE TABLE one (id TEXT);\n')
    _write_migration(versions, '0001_two.sql', 'CREATE TABLE two (id TEXT);\n')
    duplicate = MigrationRunner(tmp_path / 'app.db', versions_dir=versions)
    with pytest.raises(MigrationError, match='duplicate migration versions'):
        duplicate.load_migrations()

    versions_two = tmp_path / 'versions_two'
    versions_two.mkdir()
    _write_migration(versions_two, '1_short.sql', 'CREATE TABLE one (id TEXT);\n')
    invalid = MigrationRunner(tmp_path / 'two.db', versions_dir=versions_two)
    with pytest.raises(MigrationError, match='4-digit'):
        invalid.load_migrations()


def test_migration_file_may_not_open_its_own_transaction(tmp_path):
    versions = tmp_path / 'versions'
    versions.mkdir()
    _write_migration(
        versions,
        '0001_manual.sql',
        'BEGIN;\nCREATE TABLE manual (id TEXT);\nCOMMIT;\n',
    )
    runner = MigrationRunner(tmp_path / 'app.db', versions_dir=versions)
    with pytest.raises(MigrationError, match='must not control transactions'):
        runner.load_migrations()


def test_protected_database_is_refused_by_default(tmp_path):
    protected = MigrationRunner(REPO_ROOT / 'data' / 'workbench' / 'geo.db')
    assert protected._is_protected() is True
    with pytest.raises(MigrationError, match='protected production database'):
        protected.apply()
    with pytest.raises(MigrationError, match='protected production database'):
        protected.init(mode='real')

    assert _runner(tmp_path)._is_protected() is False


# -------------------------------------------------------- data protection


def test_business_field_change_rolls_back_before_commit(tmp_path):
    """Keeping primary keys is not enough: content changes must be rejected."""
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    store = make_store(tmp_path / 'app.db')
    store.insert(
        'facts',
        {
            'brand_id': 'hepu',
            'claim': '既有事实',
            'status': 'draft',
            'created_at': now(),
        },
    )

    _write_migration(
        versions,
        '9900_rewrite_claim.sql',
        "UPDATE facts SET claim='被静默改写' WHERE 1=1;\n",
    )

    with pytest.raises(MigrationError, match='data protection failed'):
        runner.apply()

    assert _row(tmp_path / 'app.db', 'SELECT claim FROM facts')[0] == '既有事实'
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM schema_migrations')[0] == 8
    failure = _failure(tmp_path)
    assert failure['failed_stage'] == 'validate'
    assert failure['failed_version'] == 9900
    assert Path(failure['backup_path']).exists()


def test_dropped_protected_table_fails_before_commit(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    store = make_store(tmp_path / 'app.db')
    store.insert(
        'facts',
        {
            'brand_id': 'hepu',
            'claim': '既有关键事实',
            'status': 'draft',
            'created_at': now(),
        },
    )

    _write_migration(versions, '9900_drop_facts.sql', 'DROP TABLE facts;\n')

    with pytest.raises(MigrationError, match='facts was removed'):
        runner.apply()

    db_path = tmp_path / 'app.db'
    assert _row(
        db_path, "SELECT COUNT(*) FROM sqlite_master WHERE name='facts'"
    )[0] == 1
    assert _row(db_path, 'SELECT COUNT(*) FROM facts')[0] == 1
    assert _row(db_path, 'SELECT claim FROM facts')[0] == '既有关键事实'
    assert _row(db_path, 'SELECT COUNT(*) FROM schema_migrations')[0] == 8

    failure = _failure(tmp_path)
    assert failure['failed_stage'] == 'validate'
    assert failure['failed_version'] == 9900
    assert 'facts' in failure['error']
    assert Path(failure['backup_path']).exists()


def test_removed_protected_table_without_dependents_is_detected(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    store = make_store(tmp_path / 'app.db')
    store.insert(
        'assets',
        {
            'brand_id': 'hepu',
            'title': '既有资产',
            'kind': 'article',
            'updated_at': now(),
        },
    )

    _write_migration(versions, '9900_drop_assets.sql', 'DROP TABLE assets;\n')

    with pytest.raises(MigrationError, match='assets was removed'):
        runner.apply()

    assert _row(
        tmp_path / 'app.db', "SELECT COUNT(*) FROM sqlite_master WHERE name='assets'"
    )[0] == 1
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM assets')[0] == 1
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM schema_migrations')[0] == 8


def test_operational_validation_runs_before_commit(tmp_path, monkeypatch):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _write_migration(versions, '9900_noop.sql', 'CREATE TABLE extra_step (id TEXT);\n')

    real_integrity = runner_module._integrity_on

    def corrupt_inside_transaction(conn):
        result = real_integrity(conn)
        if conn.in_transaction:
            return {'integrity_check': 'corrupt', 'foreign_key_violations': []}
        return result

    monkeypatch.setattr(runner_module, '_integrity_on', corrupt_inside_transaction)

    with pytest.raises(MigrationError, match='integrity_check failed before commit'):
        runner.apply()

    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM schema_migrations')[0] == 8
    failure = _failure(tmp_path)
    assert failure['failed_stage'] == 'validate'
    assert 'integrity_check' in failure['error']
    assert Path(failure['backup_path']).exists()


def test_identity_baseline_is_read_inside_transaction(tmp_path, monkeypatch):
    versions = tmp_path / 'versions'
    versions.mkdir()
    for path in PUBLISHED:
        if path.name.startswith('0006'):
            continue
        (versions / path.name).write_bytes(path.read_bytes())
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    (versions / '0006_seed_default_brands.sql').write_bytes(
        (VERSIONS / '0006_seed_default_brands.sql').read_bytes()
    )

    observed: list[bool] = []
    real_snapshot = runner_module.snapshot_tables

    def spy(conn, tables, rules=(), masked_keys=None, columns_override=None):
        observed.append(conn.in_transaction)
        return real_snapshot(conn, tables, rules, masked_keys, columns_override)

    monkeypatch.setattr(runner_module, 'snapshot_tables', spy)
    runner.apply()

    assert observed[0] is False, 'the run report snapshot stays outside the transaction'
    assert observed[1] is True, 'the gate baseline must be read under the write lock'
    assert runner.verify()['ok'] is True


def test_apply_one_skips_version_recorded_by_another_writer(tmp_path, monkeypatch):
    runner = _initialised(tmp_path)
    migration = runner.load_migrations()[0]

    observed: list[bool] = []
    real_snapshot = runner_module.snapshot_tables

    def spy(conn, tables, rules=(), masked_keys=None):
        observed.append(True)
        return real_snapshot(conn, tables, rules, masked_keys)

    monkeypatch.setattr(runner_module, 'snapshot_tables', spy)
    result = runner._apply_one(migration)

    assert result['skipped'] is True
    assert observed == [], 'a skipped version must not run SQL or read a baseline'
    assert _row(tmp_path / 'app.db', 'SELECT COUNT(*) FROM schema_migrations')[0] == 8


def test_apply_one_rejects_conflicting_checksum_inside_transaction(tmp_path):
    runner = _initialised(tmp_path)
    migration = runner.load_migrations()[0]

    conn = sqlite3.connect(tmp_path / 'app.db')
    try:
        conn.execute(
            'UPDATE schema_migrations SET checksum=? WHERE version=?',
            ('0' * 64, migration.version),
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(MigrationStageError, match='different checksum') as error:
        runner._apply_one(migration)

    assert error.value.stage == 'apply'
    assert _row(
        tmp_path / 'app.db', 'SELECT checksum FROM schema_migrations WHERE version=1'
    )[0] == '0' * 64


# ------------------------------------------------------------------- verify


def test_verify_reports_success_with_exit_code_zero(tmp_path, capsys):
    _initialised(tmp_path)

    exit_code = main(
        [
            'verify',
            '--db',
            str(tmp_path / 'app.db'),
            '--backup-dir',
            str(tmp_path / 'backups'),
            '--report-dir',
            str(tmp_path / 'reports'),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload['ok'] is True
    assert payload['problems'] == []
    assert payload['integrity']['integrity_check'] == 'ok'
    assert all(item['ok'] for item in payload['schema_checks'])
    assert [item['version'] for item in payload['applied']] == [1, 2, 3, 4, 5, 6, 7, 8]


def test_verify_returns_nonzero_on_checksum_drift(tmp_path, capsys):
    versions = _copied_versions(tmp_path)
    _initialised(tmp_path, versions)
    copy = versions / AUTHORITATIVE_SQL.name
    copy.write_text(
        copy.read_text(encoding='utf-8') + '\n-- drift\n', encoding='utf-8'
    )

    exit_code = main(
        [
            'verify',
            '--db',
            str(tmp_path / 'app.db'),
            '--versions-dir',
            str(versions),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload['ok'] is False
    assert payload['drift']
    assert any(item['stage'] == 'checksum' for item in payload['problems'])


def test_verify_returns_nonzero_when_integrity_check_fails(
    tmp_path, monkeypatch, capsys
):
    _initialised(tmp_path)
    monkeypatch.setattr(
        runner_module,
        '_integrity_on',
        lambda conn: {'integrity_check': 'corrupt', 'foreign_key_violations': []},
    )

    exit_code = main(
        [
            'verify',
            '--db',
            str(tmp_path / 'app.db'),
            '--backup-dir',
            str(tmp_path / 'backups'),
            '--report-dir',
            str(tmp_path / 'reports'),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload['ok'] is False
    assert any(item['stage'] == 'integrity_check' for item in payload['problems'])


def test_verify_returns_nonzero_for_missing_database(tmp_path, capsys):
    exit_code = main(['verify', '--db', str(tmp_path / 'missing.db')])

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload['ok'] is False
    assert payload['problems'][0]['stage'] == 'open'


def test_verify_fails_when_a_pending_migration_remains(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    _write_migration(versions, '9900_pending.sql', 'CREATE TABLE later (id TEXT);\n')

    result = runner.verify()

    assert result['ok'] is False
    assert any(problem['stage'] == 'pending' for problem in result['problems'])


# ------------------------------------------------------------ rollback/restore


def test_rollback_keeps_records_and_backup_restores_to_a_new_path(tmp_path):
    versions = _copied_versions(tmp_path)
    runner = _runner(tmp_path, versions)
    runner.init(mode='real')
    store = make_store(tmp_path / 'app.db')
    store.insert(
        'facts',
        {
            'brand_id': 'hepu',
            'claim': '回滚验收事实',
            'status': 'draft',
            'created_at': now(),
        },
    )
    store.insert(
        'observations',
        {
            'id': 'obs_rollback',
            'brand_id': 'hepu',
            'status': 'completed',
            'answer': '回滚验收回答',
            'created_at': now(),
            'extra': {
                'discovery_binding_status': 'bound',
                'alias_version': 'alias-v1',
                'geo_core_version': 'geo_core-v1',
            },
        },
    )
    with store.read_connection() as conn:
        before_ids = {
            table: [row[0] for row in conn.execute(f'SELECT id FROM {table} ORDER BY id')]
            for table in ('facts', 'observations')
        }
        before_extra = conn.execute(
            "SELECT extra FROM observations WHERE id='obs_rollback'"
        ).fetchone()[0]

    _write_migration(versions, '9900_drop_facts.sql', 'DROP TABLE facts;\n')

    with pytest.raises(MigrationError):
        runner.apply()

    with store.read_connection() as conn:
        after_ids = {
            table: [row[0] for row in conn.execute(f'SELECT id FROM {table} ORDER BY id')]
            for table in ('facts', 'observations')
        }
        after_extra = conn.execute(
            "SELECT extra FROM observations WHERE id='obs_rollback'"
        ).fetchone()[0]
    assert after_ids == before_ids
    assert json.loads(after_extra) == json.loads(before_extra)

    failure = _failure(tmp_path)
    assert failure['failed_stage'] == 'validate'
    assert failure['failed_version'] == 9900
    backup = Path(failure['backup_path'])
    assert backup.exists()

    restored = tmp_path / 'restored' / 'app.db'
    restored.parent.mkdir(parents=True)
    shutil.copy(backup, restored)
    assert _row(restored, 'SELECT COUNT(*) FROM observations')[0] == 1
    assert _row(restored, 'SELECT claim FROM facts')[0] == '回滚验收事实'
    restored_extra = _row(
        restored, "SELECT extra FROM observations WHERE id='obs_rollback'"
    )[0]
    assert json.loads(restored_extra) == json.loads(before_extra)

    # The restored copy is verified against the published chain, without the
    # failing 0008 that only exists in this test's temporary directory.
    restored_runner = MigrationRunner(
        restored,
        backup_dir=tmp_path / 'restored' / 'backups',
        report_dir=tmp_path / 'restored' / 'reports',
    )
    verified = restored_runner.verify()
    assert verified['ok'] is True, verified['problems']
    assert verified['integrity']['integrity_check'] == 'ok'
    assert restored_runner.apply()['applied'] == []
    assert restored_runner.verify()['ok'] is True
