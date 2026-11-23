"""SQLite persistence. Each transaction owns its connection; no global credentials."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

BRANDS = [
    {'id': 'hongdetang', 'name': '弘德堂', 'color': '#3976e8'},
    {'id': 'hepu', 'name': '赫璞 HEPU', 'color': '#49a58b'},
    {'id': 'mediste', 'name': '美华康辰', 'color': '#926bd3'},
]
ALIASES = {'hongdetang': ('弘德堂',), 'hepu': ('赫璞', 'hepu'), 'mediste': ('美华康辰', 'mediste')}


def now():
    return datetime.now(UTC).isoformat()


def new_id(prefix=''):
    return prefix + uuid.uuid4().hex


def dumps(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def fact_is_current(fact, on_date=None):
    if fact.get('status') != 'verified' or not (fact.get('source_url') or fact.get('source_note')):
        return False
    try:
        return not fact.get('valid_until') or date.fromisoformat(fact['valid_until'][:10]) >= (on_date or date.today())
    except (ValueError, TypeError):
        return False


# Store.TABLES is the allowlist for the Store read/write API. It is NOT the
# schema: the database schema is owned by workbench/migrations/versions and is
# created only by the migration CLI (init/baseline/apply).
JSON_FIELDS = {'platforms', 'brand_ids', 'extra', 'evidence', 'unknowns', 'payload', 'result',
               'output', 'source_observation_ids', 'related_asset_ids', 'fact_ids', 'content_brief',
               'scores', 'findings', 'pages', 'errors', 'plan_snapshot', 'coverage_snapshot'}
BOOL_FIELDS = {'is_mock', 'deep_mode', 'web_search', 'enabled', 'interrupt_requested'}
TABLES = {'brands', 'questions', 'batches', 'jobs', 'observations', 'evidence', 'diagnoses', 'tasks',
          'task_events', 'executions', 'retests', 'facts', 'fact_candidates', 'assets', 'import_quarantine', 'sync_attempts',
          'strategy_runs', 'strategy_ideas', 'website_scans', 'material_imports', 'asset_candidates'}
TABLES.update({'discovery_windows', 'discovery_slots', 'discovery_slot_attempts'})


class ConflictError(ValueError):
    pass


class Store:
    """Typed access to an already migrated workbench database.

    Constructing a Store never creates a directory, a database file, a table or
    any row. Schema creation and upgrades belong to ``workbench.migrations``, and
    application entry points must run the read-only preflight first.
    """

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(
                f'数据库不存在：{self.path}；请先执行迁移 CLI 的 init（新库）或 baseline（历史库）'
            )

    @contextmanager
    def connect(self):
        if not self.path.exists():
            raise FileNotFoundError('数据库不存在：' + str(self.path))
        # mode=rw never creates a file, so there is no window between the
        # existence check and the open in which SQLite could silently create one.
        uri = self.path.resolve().as_uri() + '?mode=rw'
        conn = sqlite3.connect(uri, uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA busy_timeout=15000')
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def read_connection(self):
        """Open SQLite in URI read-only mode without changing journal metadata."""
        uri = self.path.resolve().as_uri() + '?mode=ro'
        conn = sqlite3.connect(uri, uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA busy_timeout=15000')
            yield conn
        finally:
            conn.close()

    @staticmethod
    def decode(row):
        if row is None:
            return None
        obj = dict(row)
        for field in JSON_FIELDS & obj.keys():
            if isinstance(obj[field], str):
                obj[field] = json.loads(obj[field])
        extra = obj.pop('extra', {})
        obj = {**extra, **obj}
        for field in BOOL_FIELDS & obj.keys():
            obj[field] = bool(obj[field])
        return obj

    @staticmethod
    def validate_brand(brand_id):
        if brand_id not in ALIASES:
            raise ValueError('未知品牌；请选择弘德堂、赫璞或美华康辰')

    def get(self, table, record_id):
        if table not in TABLES:
            raise ValueError('未知数据表')
        with self.connect() as conn:
            return self.decode(conn.execute(f'SELECT * FROM {table} WHERE id=?', (record_id,)).fetchone())

    def list(self, table, brand_id=None, include_mock=False, **filters):
        if table not in TABLES:
            raise ValueError('未知数据表')
        with self.connect() as conn:
            cols = {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
            clauses, params = [], []
            if brand_id:
                self.validate_brand(brand_id)
                if 'brand_id' in cols:
                    filters['brand_id'] = brand_id
            if 'is_mock' in cols and not include_mock:
                clauses.append('is_mock=0')
            for key, value in filters.items():
                if value is not None:
                    if key not in cols:
                        raise ValueError(f'未知筛选字段 {key}')
                    clauses.append(f'{key}=?')
                    params.append(value)
            sql = f'SELECT * FROM {table}'
            if clauses:
                sql += ' WHERE ' + ' AND '.join(clauses)
            if 'created_at' in cols:
                sql += ' ORDER BY created_at DESC, id DESC'
            return [self.decode(r) for r in conn.execute(sql, params)]

    def insert(self, table, data, conn=None):
        if table not in TABLES:
            raise ValueError('未知数据表')
        if conn is None:
            with self.connect() as transaction:
                return self.insert(table, data, transaction)
        columns = {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
        obj = dict(data)
        obj.setdefault('id', new_id())
        extra = dict(obj.pop('extra', {}))
        extra.update({k: obj.pop(k) for k in list(obj) if k not in columns})
        if 'extra' in columns:
            obj['extra'] = extra
        for key, value in obj.items():
            if key in JSON_FIELDS and not isinstance(value, str):
                obj[key] = dumps(value)
        keys = list(obj)
        conn.execute(f'INSERT INTO {table} ({",".join(keys)}) VALUES ({",".join("?" for _ in keys)})',
                     [obj[k] for k in keys])
        return self.decode(conn.execute(f'SELECT * FROM {table} WHERE id=?', (obj['id'],)).fetchone())

    def upsert_question(self, data):
        self.validate_brand(data['brand_id'])
        obj = dict(data)
        obj.setdefault('id', new_id('q_'))
        timestamp = now()
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            old = self.decode(conn.execute('SELECT * FROM questions WHERE id=?', (obj['id'],)).fetchone())
            if old and old['brand_id'] != obj['brand_id']:
                raise ValueError('问题不能更换所属品牌')
            merged = {**(old or {}), **obj}
            if old and all(old.get(k) == value for k, value in obj.items() if k not in ('id', 'version', 'created_at', 'updated_at')):
                return old
            merged['version'] = old['version'] + 1 if old else 1
            merged['created_at'] = old['created_at'] if old else timestamp
            merged['updated_at'] = timestamp
            if old:
                columns = {r['name'] for r in conn.execute('PRAGMA table_info(questions)')}
                extra = {k: v for k, v in merged.items() if k not in columns}
                values = {k: dumps(v) if k in JSON_FIELDS else v for k, v in merged.items() if k in columns and k != 'id'}
                values['extra'] = dumps(extra)
                conn.execute('UPDATE questions SET ' + ','.join(f'{k}=?' for k in values) + ' WHERE id=?', [*values.values(), obj['id']])
                saved = self.decode(conn.execute('SELECT * FROM questions WHERE id=?', (obj['id'],)).fetchone())
            else:
                saved = self.insert('questions', merged, conn)
            conn.execute('INSERT INTO question_versions VALUES(?,?,?,?)', (saved['id'], saved['version'], dumps(saved), timestamp))
            return saved

    def save_observation(self, data, evidence=None):
        self.validate_brand(data['brand_id'])
        obj = dict(data)
        obj.setdefault('created_at', now())
        obj.setdefault('is_mock', False)
        with self.connect() as conn:
            for table, key in (('questions', 'question_id'), ('jobs', 'job_id')):
                if obj.get(key):
                    parent = conn.execute(f'SELECT brand_id FROM {table} WHERE id=?', (obj[key],)).fetchone()
                    if not parent or parent['brand_id'] != obj['brand_id']:
                        raise ValueError('观测关联的品牌不一致')
            record = self.insert('observations', obj, conn)
            for item in evidence or []:
                self.insert('evidence', {**item, 'observation_id': record['id'], 'brand_id': record['brand_id']}, conn)
            if obj.get('job_id'):
                attempt = conn.execute(
                    'SELECT id FROM discovery_slot_attempts WHERE job_id=?', (obj['job_id'],)
                ).fetchone()
                if attempt:
                    conn.execute(
                        """UPDATE discovery_slot_attempts SET observation_id=?,actual_question_id=?,
                        actual_question_version=?,actual_platform=?,actual_channel=?,
                        actual_config_fingerprint=?,actual_alias_version=?,actual_release_version=?,
                        status=?,reason_code=? WHERE id=?""",
                        (record['id'], record.get('question_id'),
                         str(record.get('question_version')) if record.get('question_version') is not None else None,
                         record.get('platform'), record.get('channel'),
                         record.get('effective_config_fingerprint'),
                         (record.get('discovery_execution_identity') or {}).get('alias_version'),
                         (record.get('discovery_execution_identity') or {}).get('release_version'),
                         record.get('status'),
                         record.get('error'), attempt['id']),
                    )
            return record

    @staticmethod
    def link_discovery_observation(conn, job_id, observation_id, batch_id=None, slot_id=None):
        """Link an imported observation to the unique existing attempt for its original job."""
        rows = conn.execute(
            """SELECT a.*,s.window_id,s.question_id AS slot_question_id,
                      s.question_version AS slot_question_version,
                      s.platform AS slot_platform,w.batch_id AS window_batch_id,
                      w.brand_id AS window_brand_id,j.batch_id AS job_batch_id,
                      j.brand_id AS job_brand_id,j.question_id AS job_question_id,
                      j.question_version AS job_question_version,j.platform AS job_platform
               FROM discovery_slot_attempts a
               JOIN jobs j ON j.id=a.job_id
               JOIN discovery_slots s ON s.id=a.slot_id
               JOIN discovery_windows w ON w.id=s.window_id
               WHERE j.id=?""",
            (job_id,),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError('原始 job 必须唯一关联到一个采样 attempt')
        attempt = rows[0]
        observation_row = conn.execute(
            'SELECT * FROM observations WHERE id=?', (observation_id,)
        ).fetchone()
        if observation_row is None:
            raise ValueError('采样观测不存在')
        observation = Store.decode(observation_row)

        if (attempt['job_batch_id'] != attempt['window_batch_id']
                or attempt['job_brand_id'] != attempt['window_brand_id']
                or (batch_id is not None and batch_id != attempt['job_batch_id'])
                or (slot_id is not None and slot_id != attempt['slot_id'])):
            raise ValueError('导入 lineage 与原始 job、batch 或 slot 冲突')
        if (observation.get('job_id') != job_id
                or observation.get('batch_id') != attempt['job_batch_id']
                or observation.get('brand_id') != attempt['job_brand_id']
                or observation.get('question_id') != attempt['job_question_id']
                or str(observation.get('question_version')) != str(attempt['job_question_version'])
                or attempt['job_question_id'] != attempt['slot_question_id']
                or str(attempt['job_question_version']) != attempt['slot_question_version']
                or observation.get('question_id') != attempt['slot_question_id']
                or str(observation.get('question_version')) != attempt['slot_question_version']
                or observation.get('platform') != attempt['job_platform']
                or attempt['job_platform'] != attempt['slot_platform']):
            raise ValueError('导入观测身份与原始 job、slot 不一致')

        linked_elsewhere = conn.execute(
            'SELECT id FROM discovery_slot_attempts WHERE observation_id=? AND id!=?',
            (observation_id, attempt['id']),
        ).fetchone()
        if linked_elsewhere:
            raise ValueError('观测已关联到其他采样 attempt')
        if attempt['observation_id'] not in (None, observation_id):
            raise ValueError('原始 attempt 已关联其他观测')

        supplied_identity = {
            'actual_channel': observation.get('channel'),
            'actual_config_fingerprint': observation.get('effective_config_fingerprint'),
            'actual_alias_version': observation.get('actual_alias_version'),
            'actual_release_version': observation.get('actual_release_version'),
        }
        for column, supplied in supplied_identity.items():
            existing = attempt[column]
            if existing and supplied and existing != supplied:
                raise ValueError(f'导入的 {column} 与原始 attempt 证据冲突')
        conn.execute(
            """UPDATE discovery_slot_attempts
               SET observation_id=?,actual_question_id=?,actual_question_version=?,
                   actual_platform=?,actual_channel=COALESCE(actual_channel,?),
                   actual_config_fingerprint=COALESCE(actual_config_fingerprint,?),
                   actual_alias_version=COALESCE(actual_alias_version,?),
                   actual_release_version=COALESCE(actual_release_version,?),
                   status=?,reason_code=?
               WHERE id=?""",
            (observation_id, observation.get('question_id'),
             str(observation.get('question_version')),
             observation.get('platform'), supplied_identity['actual_channel'],
             supplied_identity['actual_config_fingerprint'],
             supplied_identity['actual_alias_version'],
             supplied_identity['actual_release_version'], observation.get('status'),
             observation.get('error'), attempt['id']),
        )
        return attempt['id']

    def invalidate_tasks(self, conn, predicate, reason):
        rows = conn.execute("SELECT * FROM tasks WHERE status NOT IN ('closed','rejected','deferred','blocked')").fetchall()
        for row in rows:
            task = self.decode(row)
            if predicate(task):
                version = task['version'] + 1
                conn.execute("UPDATE tasks SET status='blocked',approved_version=NULL,version=?,updated_at=? WHERE id=?",
                             (version, now(), task['id']))
                self.insert('task_events', {'task_id': task['id'], 'from_status': task['status'], 'to_status': 'blocked',
                            'reason': reason, 'version': version, 'created_at': now()}, conn)

    def invalidate_observation_tasks(self, conn, observation_ids, reason):
        ids = {row['id'] for oid in observation_ids for row in conn.execute('SELECT id FROM diagnoses WHERE observation_id=?', (oid,))}
        self.invalidate_tasks(conn, lambda task: task['diagnosis_id'] in ids, reason)

    def overview(self, brand_id=None, include_mock=False):
        records = [r for r in self.list('observations', brand_id, include_mock=include_mock) if r['is_mock'] == include_mock]
        valid = [r for r in records if r['status'] in ('completed', 'success') and r.get('answer')]
        def mentioned(r):
            return any(alias in r['answer'].lower() for alias in ALIASES[r['brand_id']])
        unbranded = [r for r in valid if r.get('question') and not any(a in r['question'].lower() for a in ALIASES[r['brand_id']])]
        tasks = [t for t in self.list('tasks', brand_id, include_mock=include_mock) if t['is_mock'] == include_mock]
        issues = [d for d in self.list('diagnoses', brand_id, include_mock=include_mock) if d['is_mock'] == include_mock]
        open_issues = [i for i in issues if i['status'] == 'open']
        observations_by_id = {item['id']: item for item in records}
        groups = {}
        for issue in open_issues:
            key = (issue['brand_id'], issue['kind'], issue['suggested_action'])
            group = groups.setdefault(key, {'id': 'group-' + str(len(groups)), 'brand_id': issue['brand_id'],
                'kind': issue['kind'], 'title': issue['title'], 'observation': issue['observation'],
                'suggested_action': issue['suggested_action'], 'status': 'open', 'count': 0,
                'diagnosis_ids': [], 'platforms': []})
            group['count'] += 1
            group['diagnosis_ids'].append(issue['id'])
            platform = (observations_by_id.get(issue.get('observation_id')) or {}).get('platform')
            if platform and platform not in group['platforms']:
                group['platforms'].append(platform)
        metrics = {'pending_issues': len(groups), 'pending_observations': len(open_issues),
                   'suggested_actions': sum(t['status'] == 'pending_review' for t in tasks),
                   'pending_retests': sum(t['status'] == 'awaiting_retest' for t in tasks),
                   'valid_samples': len(valid), 'mention_rate': sum(map(mentioned, valid)) / len(valid) if valid else None,
                   'unbranded_samples': len(unbranded),
                   'natural_discovery_rate': sum(map(mentioned, unbranded)) / len(unbranded) if unbranded else None}
        contexts = {}
        for r in valid:
            settings = r.get('capture_settings')
            if (not r.get('collected_at') or not r.get('question') or not r.get('question_version')
                    or not r.get('platform') or r.get('channel') not in ('web', 'api')
                    or not isinstance(settings, dict) or not settings.get('model')
                    or not isinstance(settings.get('effective_deep_mode'), bool)
                    or not isinstance(settings.get('effective_web_search'), bool)):
                continue
            context = (r['brand_id'], r.get('platform') or '', r.get('channel') or '',
                       r.get('question_id') or r.get('question') or '', r.get('question_version') or 0,
                       json.dumps(settings, sort_keys=True, ensure_ascii=False))
            contexts.setdefault(context, {}).setdefault(r['collected_at'][:10], []).append(r)
        qualified_by_brand = {}
        for context, days in contexts.items():
            if len(days) < 2 or any(len(rows) < 5 for rows in days.values()):
                continue
            qualified_by_brand.setdefault(context[0], []).append((context, days))
        ambiguous_brand = any(len(cohorts) > 1 for cohorts in qualified_by_brand.values())
        scopes = {(context[1], context[2]) for cohorts in qualified_by_brand.values()
                  for context, _ in cohorts}
        trend = []
        if not ambiguous_brand and len(scopes) == 1:
            for cohorts in qualified_by_brand.values():
                context, days = cohorts[0]
                for day, rows in days.items():
                    trend.append({'date': day, 'brand_id': context[0],
                                  'rate': sum(map(mentioned, rows)) / len(rows), 'samples': len(rows),
                                  'platform': context[1], 'channel': context[2]})
        trend_note = ('每个品牌、相同问题/版本、平台/通道及已确认采集设置，至少两个日期且每天不少于 5 个样本。'
                      if trend else ('暂不绘制：存在多个满足样本门槛的问题口径，需先选择单一问题集。'
                                     if ambiguous_brand else '暂不绘制：需要相同问题/版本、平台、通道及已确认采集设置，至少两个日期且每天不少于 5 个有效样本。设置未知的记录不计入趋势。'))
        batches = [b for b in self.list('batches', include_mock=include_mock) if b['is_mock'] == include_mock]
        if brand_id:
            batches = [b for b in batches if brand_id in b['brand_ids']]
        return {'metrics': metrics, 'brands': [b for b in BRANDS if not brand_id or b['id'] == brand_id],
                'trend': trend, 'trend_note': trend_note, 'recent_batches': batches[:10],
                'issues': list(groups.values())[:30], 'tasks': tasks[:10],
                'last_monitored_at': max((r['collected_at'] for r in records if r.get('collected_at')), default=None), 'demo': include_mock, 'sample_scope': 'demo' if include_mock else 'real'}
