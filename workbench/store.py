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


SCHEMA = '''
CREATE TABLE IF NOT EXISTS brands(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT);
CREATE TABLE IF NOT EXISTS questions(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),prompt TEXT NOT NULL,
 scene TEXT,platforms TEXT NOT NULL DEFAULT '[]',deep_mode INTEGER DEFAULT 0,
 web_search INTEGER DEFAULT 0,enabled INTEGER DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,
 is_mock INTEGER NOT NULL DEFAULT 0,
 source TEXT,external_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS question_versions(
 question_id TEXT NOT NULL REFERENCES questions(id),version INTEGER NOT NULL,
 payload TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(question_id,version));
CREATE TABLE IF NOT EXISTS batches(
 id TEXT PRIMARY KEY,status TEXT NOT NULL DEFAULT 'queued',planned INTEGER NOT NULL DEFAULT 0,
 completed INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0,current_platform TEXT,
 error TEXT,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,
 brand_ids TEXT NOT NULL DEFAULT '[]',platforms TEXT NOT NULL DEFAULT '[]',scene TEXT,
 mode TEXT NOT NULL DEFAULT 'web',is_mock INTEGER NOT NULL DEFAULT 0,
 idempotency_key TEXT UNIQUE,interrupt_requested INTEGER NOT NULL DEFAULT 0,
 sync_status TEXT NOT NULL DEFAULT 'pending',extra TEXT NOT NULL DEFAULT '{}');
CREATE UNIQUE INDEX IF NOT EXISTS one_active_batch ON batches((1)) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 brand_id TEXT NOT NULL REFERENCES brands(id),question_id TEXT REFERENCES questions(id),
 question_version INTEGER,question TEXT NOT NULL,platform TEXT NOT NULL,channel TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued',attempts INTEGER NOT NULL DEFAULT 0,error TEXT,
 created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,observation_id TEXT,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS observations(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),batch_id TEXT REFERENCES batches(id),
 job_id TEXT REFERENCES jobs(id),question_id TEXT REFERENCES questions(id),question_version INTEGER,
 question TEXT,platform TEXT,answer TEXT,status TEXT NOT NULL DEFAULT 'unknown',channel TEXT,
 score REAL,exposure TEXT,entity_qc TEXT,collected_at TEXT,is_mock INTEGER NOT NULL DEFAULT 0,
 error TEXT,sync_status TEXT NOT NULL DEFAULT 'unknown',sync_error TEXT,source TEXT,external_id TEXT,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(source,external_id));
CREATE TABLE IF NOT EXISTS evidence(
 id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations(id),
 brand_id TEXT NOT NULL REFERENCES brands(id),url TEXT,title TEXT,
 kind TEXT NOT NULL DEFAULT 'unverified',verification_status TEXT NOT NULL DEFAULT 'unverified',
 quote TEXT,source TEXT,external_id TEXT,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(source,external_id));
CREATE TABLE IF NOT EXISTS diagnoses(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),observation_id TEXT REFERENCES observations(id),
 kind TEXT NOT NULL,title TEXT NOT NULL,observation TEXT NOT NULL,evidence TEXT NOT NULL DEFAULT '[]',
 hypothesis TEXT NOT NULL,unknowns TEXT NOT NULL DEFAULT '[]',suggested_action TEXT NOT NULL,
 acceptance TEXT NOT NULL,priority TEXT NOT NULL DEFAULT 'medium',status TEXT NOT NULL DEFAULT 'open',
 is_mock INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(observation_id,kind));
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),diagnosis_id TEXT REFERENCES diagnoses(id),
 title TEXT NOT NULL,action_type TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending_review',
 priority TEXT NOT NULL DEFAULT 'medium',acceptance TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,
 approved_version INTEGER,fact_gate TEXT NOT NULL DEFAULT 'blocked',is_mock INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(diagnosis_id));
CREATE TABLE IF NOT EXISTS task_events(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),from_status TEXT,to_status TEXT NOT NULL,
 reason TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS executions(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 summary TEXT NOT NULL,artifact_path TEXT,published_url TEXT,content_version TEXT,task_version INTEGER NOT NULL,
 created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retests(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 baseline_observation_id TEXT NOT NULL REFERENCES observations(id),
 followup_observation_id TEXT NOT NULL REFERENCES observations(id),summary TEXT,
 result TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(task_id,baseline_observation_id,followup_observation_id));
CREATE TABLE IF NOT EXISTS facts(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),subject TEXT,claim TEXT NOT NULL,
 source_url TEXT,source_note TEXT,status TEXT NOT NULL DEFAULT 'draft',valid_until TEXT,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS fact_candidates(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),subject TEXT,claim TEXT NOT NULL,
 source_path TEXT NOT NULL,source_excerpt TEXT NOT NULL,source_hash TEXT NOT NULL,
 line_start INTEGER NOT NULL,line_end INTEGER NOT NULL,source_kind TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending',created_at TEXT NOT NULL,reviewed_at TEXT,
 result_fact_id TEXT REFERENCES facts(id),extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(brand_id,source_path,source_hash));
CREATE TABLE IF NOT EXISTS assets(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),title TEXT NOT NULL,url TEXT,body TEXT,
 kind TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',updated_at TEXT NOT NULL,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS import_quarantine(
 id TEXT PRIMARY KEY,source TEXT NOT NULL,record_type TEXT NOT NULL,external_id TEXT,
 payload TEXT NOT NULL,error TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(source,record_type,external_id));
CREATE TABLE IF NOT EXISTS sync_attempts(
 id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations(id),target TEXT NOT NULL,
 status TEXT NOT NULL,error TEXT,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strategy_runs(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),input_hash TEXT NOT NULL,
 prompt_version TEXT NOT NULL,model TEXT,status TEXT NOT NULL,output TEXT NOT NULL DEFAULT '{}',
 input_tokens INTEGER,output_tokens INTEGER,cost_usd REAL,error TEXT,created_at TEXT NOT NULL,
 UNIQUE(brand_id,input_hash,prompt_version,model));
CREATE TABLE IF NOT EXISTS strategy_ideas(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES strategy_runs(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 title TEXT NOT NULL,action_type TEXT NOT NULL,priority TEXT NOT NULL DEFAULT 'medium',
 rationale TEXT NOT NULL,source_observation_ids TEXT NOT NULL DEFAULT '[]',related_asset_ids TEXT NOT NULL DEFAULT '[]',
 fact_ids TEXT NOT NULL DEFAULT '[]',dedupe_status TEXT NOT NULL DEFAULT 'unknown',content_brief TEXT NOT NULL DEFAULT '{}',
 review_state TEXT NOT NULL DEFAULT 'pending_review',task_id TEXT,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS material_imports(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),source TEXT NOT NULL,
 status TEXT NOT NULL,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS asset_candidates(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),title TEXT NOT NULL,body TEXT NOT NULL,
 url TEXT,kind TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',source_path TEXT NOT NULL,
 source_hash TEXT NOT NULL,source_excerpt TEXT NOT NULL,created_at TEXT NOT NULL,
 result_asset_id TEXT REFERENCES assets(id),extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(brand_id,source_path,source_hash));
CREATE TABLE IF NOT EXISTS website_scans(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),url TEXT NOT NULL,
 scores TEXT NOT NULL DEFAULT '{}',findings TEXT NOT NULL DEFAULT '[]',pages TEXT NOT NULL DEFAULT '[]',
 errors TEXT NOT NULL DEFAULT '[]',pages_checked INTEGER NOT NULL DEFAULT 0,sitemap_urls INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
'''
JSON_FIELDS = {'platforms', 'brand_ids', 'extra', 'evidence', 'unknowns', 'payload', 'result',
               'output', 'source_observation_ids', 'related_asset_ids', 'fact_ids', 'content_brief',
               'scores', 'findings', 'pages', 'errors'}
BOOL_FIELDS = {'is_mock', 'deep_mode', 'web_search', 'enabled', 'interrupt_requested'}
TABLES = {'brands', 'questions', 'batches', 'jobs', 'observations', 'evidence', 'diagnoses', 'tasks',
          'task_events', 'executions', 'retests', 'facts', 'fact_candidates', 'assets', 'import_quarantine', 'sync_attempts',
          'strategy_runs', 'strategy_ideas', 'website_scans', 'material_imports', 'asset_candidates'}


class ConflictError(ValueError):
    pass


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            question_columns = {r['name'] for r in conn.execute('PRAGMA table_info(questions)')}
            if 'is_mock' not in question_columns:
                conn.execute('ALTER TABLE questions ADD COLUMN is_mock INTEGER NOT NULL DEFAULT 0')
                conn.execute("UPDATE questions SET is_mock=1 WHERE json_extract(extra,'$.is_mock')=1")
            # Retire the old generic citation-gap diagnosis; raw observations/evidence remain untouched.
            conn.execute("UPDATE diagnoses SET status='superseded' WHERE kind='insufficient_evidence' AND status='open'")
            conn.executemany('INSERT OR IGNORE INTO brands(id,name,color) VALUES(:id,:name,:color)', BRANDS)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=15000')
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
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
            return record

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
