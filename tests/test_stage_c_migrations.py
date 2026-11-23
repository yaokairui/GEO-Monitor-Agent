"""Stage C migration and historical-compatibility tests (temporary DBs only)."""
from __future__ import annotations

import hashlib
import sqlite3

import pytest
from db_fixture import make_store

from workbench.migrations.preflight import preflight_database
from workbench.migrations.runner import MigrationRunner
from workbench.migrations.sqlfile import DEFAULT_VERSIONS_DIR, load_migrations

VERSIONS = DEFAULT_VERSIONS_DIR
# Published migrations are immutable. Stage C may only append 0007.
PUBLISHED_CHECKSUMS = {
    '0001': 'f979edb86260109869ecc3a289fa8ad9d3636d86f8592064f3430f502f26d59b',
    '0002': 'be04a88fb2b647ab0cc572decffa36f0b8bf742d730777e9d49f50cd0ac49169',
    '0003': '265b7128a7f443f1a74524c711995ea1c4772275555b308abb934bc84d90b7a0',
    '0004': '890de639bace8f29894b6cf7c09b315eae0109d587d3d2417305687a1b867d83',
    '0005': '7ce289d88652b416f073456f9d63dadc308da35bc56a0a29948ad87f9fe1d151',
    '0006': '6bef3d34a7281e0087b5d8216eabe5b935c535b9e971f5ec6037487f3ef11e3d',
    '0007': '49291bfd5e5bcdc660f3a93d39cb0d45ad5993d60930f28b4995f0bc843497d4',
}
STAGE_C_TABLES = {
    'target_audiences', 'user_intents', 'intent_audience_links',
    'user_intent_questions',
}
STAGE_C_TRIGGERS = {
    'stage_c_uiq_insert_guard',
    'stage_c_uiq_update_guard',
    'stage_c_uiq_needs_review_on_new_version',
}


def _runner(path, versions=None, tmp=None):
    return MigrationRunner(
        path, versions_dir=versions or VERSIONS,
        backup_dir=(tmp or path.parent) / 'backups',
        report_dir=(tmp or path.parent) / 'reports',
    )


def _objects(conn, kind):
    return {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type=?", (kind,)
        )
    }


def _content_snapshot(path):
    """Sorted row representations for every user table (order-independent)."""
    conn = sqlite3.connect(path)
    try:
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            table: sorted(
                repr(row) for row in conn.execute(f'SELECT * FROM "{table}"')
            )
            for table in tables
        }
    finally:
        conn.close()


def _versions_without_0007(tmp_path):
    """A copy of the published chain with 0007+ removed, for legacy-apply tests."""
    directory = tmp_path / 'versions_0006'
    directory.mkdir()
    copied = []
    for path in sorted(VERSIONS.glob('*.sql')):
        if path.name.startswith(('0007', '0008')):
            continue
        (directory / path.name).write_bytes(path.read_bytes())
        copied.append(path.name)
    return directory, copied


def test_0007_extends_the_chain_without_touching_earlier_files(tmp_path):
    migrations = load_migrations(VERSIONS)
    assert [m.version for m in migrations] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert migrations[-1].name == 'stage_d_optimization_units'
    # Stage C must not edit published migrations: pin their exact bytes.
    for migration in migrations[:-1]:
        prefix = f'{migration.version:04d}'
        assert hashlib.sha256(migration.path.read_bytes()).hexdigest() == (
            PUBLISHED_CHECKSUMS[prefix]
        ), f'{migration.path.name} was rewritten'


def test_fresh_init_contains_all_stage_c_objects(tmp_path):
    database = tmp_path / 'fresh.db'
    runner = _runner(database, tmp=tmp_path)
    assert runner.init(mode='real')['ok'] is True
    assert runner.verify()['ok'] is True
    assert preflight_database(database, mode='real')['ok'] is True

    conn = sqlite3.connect(database)
    try:
        tables = _objects(conn, 'table')
        triggers = _objects(conn, 'trigger')
        indexes = _objects(conn, 'index')
        assert STAGE_C_TABLES <= tables
        assert STAGE_C_TRIGGERS <= triggers
        assert {
            'stage_c_audiences_brand_status',
            'stage_c_intents_brand_status',
            'stage_c_ial_brand_audience',
            'stage_c_uiq_brand_question',
        } <= indexes
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version=7"
        ).fetchone()[0] == 1
        for table in STAGE_C_TABLES:
            assert conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
        # Both composite FKs on the link table are real and point at UNIQUE keys.
        grouped = {}
        for row in conn.execute('PRAGMA foreign_key_list(intent_audience_links)'):
            grouped.setdefault(row[2], []).append((row[1], row[3], row[4]))
        assert sorted(grouped['target_audiences']) == [
            (0, 'brand_id', 'brand_id'), (1, 'audience_id', 'id'),
        ]
        assert sorted(grouped['user_intents']) == [
            (0, 'brand_id', 'brand_id'), (1, 'intent_id', 'id'),
        ]
        # A real composite FK protects the historical Question Version. The
        # trigger guard alone cannot stop a DELETE of the referenced row.
        version_fks = [
            row for row in conn.execute(
                'PRAGMA foreign_key_list(user_intent_questions)'
            )
            if row[2] == 'question_versions'
        ]
        assert {(row[3], row[4], row[6]) for row in version_fks} == {
            ('question_id', 'question_id', 'RESTRICT'),
            ('question_version', 'version', 'RESTRICT'),
        }
    finally:
        conn.close()


def test_questions_has_no_brand_id_unique_index_so_trigger_guard_is_used(tmp_path):
    """Pin the design decision: no composite FK to questions is possible."""
    database = tmp_path / 'shape.db'
    make_store(database)
    conn = sqlite3.connect(database)
    try:
        indexes = [
            row for row in conn.execute('PRAGMA index_list(questions)')
        ]
        for row in indexes:
            columns = [
                item[2] for item in conn.execute(f'PRAGMA index_xinfo("{row[1]}")')
                if item[5] == 1
            ]
            assert columns != ['brand_id', 'id'], (
                'if questions gains UNIQUE(brand_id,id), replace the trigger guard '
                'with a real composite FK'
            )
        assert 'stage_c_uiq_insert_guard' in _objects(conn, 'trigger')
    finally:
        conn.close()


def test_applying_0007_to_a_0006_database_preserves_existing_rows(tmp_path):
    versions6, copied = _versions_without_0007(tmp_path)
    assert len(copied) == 6
    database = tmp_path / 'legacy.db'
    runner6 = _runner(database, versions=versions6, tmp=tmp_path)
    assert runner6.init(mode='real')['ok'] is True

    store = make_store(database)
    question = store.upsert_question({
        'brand_id': 'hepu', 'prompt': '历史监测问题',
        'platforms': ['Kimi'], 'source': 'stage-c-compat',
    })
    store.insert('observations', {
        'id': 'legacy-obs', 'brand_id': 'hepu', 'question_id': question['id'],
        'question_version': question['version'], 'question': '历史监测问题',
        'answer': '历史回答', 'status': 'completed', 'created_at': '2026-01-01',
    })
    before = _content_snapshot(database)

    runner7 = _runner(database, tmp=tmp_path)
    result = runner7.apply()
    assert result['ok'] is True
    assert runner7.verify()['ok'] is True
    assert preflight_database(database, mode='real')['ok'] is True

    after = _content_snapshot(database)
    # schema_migrations legitimately gains the 0007 and 0008 version rows;
    # every other table (all pre-existing business data) must be byte-for-byte
    # unchanged.
    for table, rows in before.items():
        if table == 'schema_migrations':
            continue
        assert after.get(table) == rows, f'{table} rows changed during 0007'
    assert len(after['schema_migrations']) == len(before['schema_migrations']) + 2
    assert any('stage_c_audience_intent_mapping' in row
               for row in after['schema_migrations'])
    assert any('stage_d_optimization_units' in row
               for row in after['schema_migrations'])
    for table in STAGE_C_TABLES:
        assert after[table] == [], f'{table} must start empty'

    conn = sqlite3.connect(database)
    try:
        assert STAGE_C_TRIGGERS <= _objects(conn, 'trigger')
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    finally:
        conn.close()


def test_version_guard_rejects_a_mapping_for_an_unknown_question_version(tmp_path):
    """The database-level guard, not only the service, enforces version existence."""
    database = tmp_path / 'guard.db'
    store = make_store(database)
    from workbench.audience_intent_service import AudienceIntentService

    service = AudienceIntentService(store)
    intent = service.create_intent({
        'brand_id': 'hepu', 'name': '比较场景', 'user_job': '了解差异',
        'desired_outcome': '获得建议',
    })
    question = store.upsert_question({
        'brand_id': 'hepu', 'prompt': '版本校验问题',
        'platforms': ['Kimi'], 'source': 'stage-c-compat',
    })
    conn = sqlite3.connect(database)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        with pytest.raises(sqlite3.IntegrityError, match='question version does not exist'):
            conn.execute(
                'INSERT INTO user_intent_questions '
                '(brand_id,intent_id,question_id,question_version,relation_type,'
                ' coverage_note,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)',
                ('hepu', intent['id'], question['id'], 99, 'primary', 'x', 't', 't'),
            )
    finally:
        conn.close()


def test_direct_sql_cannot_create_a_cross_brand_mapping(tmp_path):
    """`questions` has no UNIQUE(brand_id,id); the trigger is the real guard."""
    database = tmp_path / 'cross-brand.db'
    store = make_store(database)
    from workbench.audience_intent_service import AudienceIntentService

    service = AudienceIntentService(store)
    intent = service.create_intent({
        'brand_id': 'mediste', 'name': '品牌意图', 'user_job': '了解差异',
        'desired_outcome': '获得建议',
    })
    question = store.upsert_question({
        'brand_id': 'hepu', 'prompt': '另一品牌的问题',
        'platforms': ['Kimi'], 'source': 'stage-c-compat',
    })
    conn = sqlite3.connect(database)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        with pytest.raises(sqlite3.IntegrityError, match='question brand mismatch'):
            conn.execute(
                'INSERT INTO user_intent_questions '
                '(brand_id,intent_id,question_id,question_version,relation_type,'
                ' coverage_note,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)',
                ('mediste', intent['id'], question['id'], question['version'],
                 'primary', 'x', 't', 't'),
            )
    finally:
        conn.close()
