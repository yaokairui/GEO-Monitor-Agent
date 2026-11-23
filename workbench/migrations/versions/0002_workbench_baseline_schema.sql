-- Baseline workbench schema.
--
-- This file is the authoritative definition of every business table, index and
-- trigger that existed in workbench.store.SCHEMA at the time the migration
-- system took ownership of schema creation. Two deliberate differences:
--
--   * questions.is_mock is NOT part of this baseline. Older databases added it
--     out of band after the fact, so it is introduced by 0003 together with the
--     backfill from questions.extra. A fresh init and an adopted legacy
--     database therefore converge on the same shape.
--   * runtime_state is created by 0004, because Runtime used to create it
--     lazily and not every historical database has it.
--
-- Statements are plain CREATE (no IF NOT EXISTS) so applying this migration to a
-- partial database fails loudly instead of silently accepting a broken schema.

CREATE TABLE brands(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT);
CREATE TABLE questions(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),prompt TEXT NOT NULL,
 scene TEXT,platforms TEXT NOT NULL DEFAULT '[]',deep_mode INTEGER DEFAULT 0,
 web_search INTEGER DEFAULT 0,enabled INTEGER DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,
 source TEXT,external_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE question_versions(
 question_id TEXT NOT NULL REFERENCES questions(id),version INTEGER NOT NULL,
 payload TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(question_id,version));
CREATE TABLE batches(
 id TEXT PRIMARY KEY,status TEXT NOT NULL DEFAULT 'queued',planned INTEGER NOT NULL DEFAULT 0,
 completed INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0,current_platform TEXT,
 error TEXT,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,
 brand_ids TEXT NOT NULL DEFAULT '[]',platforms TEXT NOT NULL DEFAULT '[]',scene TEXT,
 mode TEXT NOT NULL DEFAULT 'web',is_mock INTEGER NOT NULL DEFAULT 0,
 idempotency_key TEXT UNIQUE,interrupt_requested INTEGER NOT NULL DEFAULT 0,
 sync_status TEXT NOT NULL DEFAULT 'pending',extra TEXT NOT NULL DEFAULT '{}');
CREATE UNIQUE INDEX one_active_batch ON batches((1)) WHERE status IN ('queued','running');
CREATE TABLE jobs(
 id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 brand_id TEXT NOT NULL REFERENCES brands(id),question_id TEXT REFERENCES questions(id),
 question_version INTEGER,question TEXT NOT NULL,platform TEXT NOT NULL,channel TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued',attempts INTEGER NOT NULL DEFAULT 0,error TEXT,
 created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,observation_id TEXT,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE observations(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),batch_id TEXT REFERENCES batches(id),
 job_id TEXT REFERENCES jobs(id),question_id TEXT REFERENCES questions(id),question_version INTEGER,
 question TEXT,platform TEXT,answer TEXT,status TEXT NOT NULL DEFAULT 'unknown',channel TEXT,
 score REAL,exposure TEXT,entity_qc TEXT,collected_at TEXT,is_mock INTEGER NOT NULL DEFAULT 0,
 error TEXT,sync_status TEXT NOT NULL DEFAULT 'unknown',sync_error TEXT,source TEXT,external_id TEXT,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(source,external_id));
CREATE TABLE evidence(
 id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations(id),
 brand_id TEXT NOT NULL REFERENCES brands(id),url TEXT,title TEXT,
 kind TEXT NOT NULL DEFAULT 'unverified',verification_status TEXT NOT NULL DEFAULT 'unverified',
 quote TEXT,source TEXT,external_id TEXT,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(source,external_id));
CREATE TABLE diagnoses(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),observation_id TEXT REFERENCES observations(id),
 kind TEXT NOT NULL,title TEXT NOT NULL,observation TEXT NOT NULL,evidence TEXT NOT NULL DEFAULT '[]',
 hypothesis TEXT NOT NULL,unknowns TEXT NOT NULL DEFAULT '[]',suggested_action TEXT NOT NULL,
 acceptance TEXT NOT NULL,priority TEXT NOT NULL DEFAULT 'medium',status TEXT NOT NULL DEFAULT 'open',
 is_mock INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(observation_id,kind));
CREATE TABLE tasks(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),diagnosis_id TEXT REFERENCES diagnoses(id),
 title TEXT NOT NULL,action_type TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending_review',
 priority TEXT NOT NULL DEFAULT 'medium',acceptance TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,
 approved_version INTEGER,fact_gate TEXT NOT NULL DEFAULT 'blocked',is_mock INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}',UNIQUE(diagnosis_id));
CREATE TABLE task_events(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),from_status TEXT,to_status TEXT NOT NULL,
 reason TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE executions(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 summary TEXT NOT NULL,artifact_path TEXT,published_url TEXT,content_version TEXT,task_version INTEGER NOT NULL,
 created_at TEXT NOT NULL);
CREATE TABLE retests(
 id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 baseline_observation_id TEXT NOT NULL REFERENCES observations(id),
 followup_observation_id TEXT NOT NULL REFERENCES observations(id),summary TEXT,
 result TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(task_id,baseline_observation_id,followup_observation_id));
CREATE TABLE facts(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),subject TEXT,claim TEXT NOT NULL,
 source_url TEXT,source_note TEXT,status TEXT NOT NULL DEFAULT 'draft',valid_until TEXT,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE fact_candidates(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),subject TEXT,claim TEXT NOT NULL,
 source_path TEXT NOT NULL,source_excerpt TEXT NOT NULL,source_hash TEXT NOT NULL,
 line_start INTEGER NOT NULL,line_end INTEGER NOT NULL,source_kind TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending',created_at TEXT NOT NULL,reviewed_at TEXT,
 result_fact_id TEXT REFERENCES facts(id),extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(brand_id,source_path,source_hash));
CREATE TABLE assets(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),title TEXT NOT NULL,url TEXT,body TEXT,
 kind TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',updated_at TEXT NOT NULL,
 extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE import_quarantine(
 id TEXT PRIMARY KEY,source TEXT NOT NULL,record_type TEXT NOT NULL,external_id TEXT,
 payload TEXT NOT NULL,error TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(source,record_type,external_id));
CREATE TABLE sync_attempts(
 id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations(id),target TEXT NOT NULL,
 status TEXT NOT NULL,error TEXT,created_at TEXT NOT NULL);
CREATE TABLE strategy_runs(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),input_hash TEXT NOT NULL,
 prompt_version TEXT NOT NULL,model TEXT,status TEXT NOT NULL,output TEXT NOT NULL DEFAULT '{}',
 input_tokens INTEGER,output_tokens INTEGER,cost_usd REAL,error TEXT,created_at TEXT NOT NULL,
 UNIQUE(brand_id,input_hash,prompt_version,model));
CREATE TABLE strategy_ideas(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES strategy_runs(id),brand_id TEXT NOT NULL REFERENCES brands(id),
 title TEXT NOT NULL,action_type TEXT NOT NULL,priority TEXT NOT NULL DEFAULT 'medium',
 rationale TEXT NOT NULL,source_observation_ids TEXT NOT NULL DEFAULT '[]',related_asset_ids TEXT NOT NULL DEFAULT '[]',
 fact_ids TEXT NOT NULL DEFAULT '[]',dedupe_status TEXT NOT NULL DEFAULT 'unknown',content_brief TEXT NOT NULL DEFAULT '{}',
 review_state TEXT NOT NULL DEFAULT 'pending_review',task_id TEXT,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE material_imports(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),source TEXT NOT NULL,
 status TEXT NOT NULL,created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE asset_candidates(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),title TEXT NOT NULL,body TEXT NOT NULL,
 url TEXT,kind TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',source_path TEXT NOT NULL,
 source_hash TEXT NOT NULL,source_excerpt TEXT NOT NULL,created_at TEXT NOT NULL,
 result_asset_id TEXT REFERENCES assets(id),extra TEXT NOT NULL DEFAULT '{}',
 UNIQUE(brand_id,source_path,source_hash));
CREATE TABLE website_scans(
 id TEXT PRIMARY KEY,brand_id TEXT NOT NULL REFERENCES brands(id),url TEXT NOT NULL,
 scores TEXT NOT NULL DEFAULT '{}',findings TEXT NOT NULL DEFAULT '[]',pages TEXT NOT NULL DEFAULT '[]',
 errors TEXT NOT NULL DEFAULT '[]',pages_checked INTEGER NOT NULL DEFAULT 0,sitemap_urls INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE discovery_windows(
 id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 brand_id TEXT NOT NULL REFERENCES brands(id),geo_core_version TEXT,
 member_set_digest TEXT,alias_version TEXT,sampling_rule_version TEXT NOT NULL,
 start_at TEXT NOT NULL,end_at TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('planned','open','closed')),
 plan_status TEXT NOT NULL DEFAULT 'available',reason_code TEXT,
 plan_snapshot TEXT NOT NULL DEFAULT '{}',coverage_snapshot TEXT,coverage_digest TEXT,
 closed_at TEXT,created_at TEXT NOT NULL,
 UNIQUE(batch_id,brand_id),
 CHECK(end_at > start_at),
 CHECK(status != 'closed' OR (closed_at IS NOT NULL AND coverage_snapshot IS NOT NULL AND coverage_digest IS NOT NULL)));
CREATE INDEX discovery_windows_due ON discovery_windows(status,end_at);
CREATE TABLE discovery_slots(
 id TEXT PRIMARY KEY,window_id TEXT NOT NULL REFERENCES discovery_windows(id),slot_key TEXT NOT NULL,
 question_id TEXT NOT NULL,question_version TEXT NOT NULL,question_type TEXT NOT NULL,
 platform TEXT NOT NULL,sample_ordinal INTEGER NOT NULL DEFAULT 0,
 expected_channel TEXT,expected_config_fingerprint TEXT NOT NULL DEFAULT 'unknown',
 alias_version TEXT,status TEXT NOT NULL DEFAULT 'planned',reason_code TEXT,
 created_at TEXT NOT NULL,UNIQUE(window_id,slot_key));
CREATE INDEX discovery_slots_window ON discovery_slots(window_id,platform,question_id);
CREATE TABLE discovery_slot_attempts(
 id TEXT PRIMARY KEY,slot_id TEXT NOT NULL REFERENCES discovery_slots(id),
 job_id TEXT UNIQUE REFERENCES jobs(id),observation_id TEXT UNIQUE REFERENCES observations(id),
 attempt_ordinal INTEGER NOT NULL,actual_question_id TEXT,actual_question_version TEXT,
 actual_platform TEXT,actual_channel TEXT,actual_config_fingerprint TEXT,
 actual_alias_version TEXT,actual_release_version TEXT,status TEXT NOT NULL DEFAULT 'pending',
 reason_code TEXT,created_at TEXT NOT NULL,
 CHECK(job_id IS NOT NULL OR observation_id IS NOT NULL),
 UNIQUE(slot_id,attempt_ordinal));
CREATE INDEX discovery_attempts_slot ON discovery_slot_attempts(slot_id,attempt_ordinal);
CREATE TRIGGER discovery_window_identity_update
BEFORE UPDATE ON discovery_windows
WHEN OLD.id IS NOT NEW.id
  OR OLD.batch_id IS NOT NEW.batch_id
  OR OLD.brand_id IS NOT NEW.brand_id
  OR OLD.geo_core_version IS NOT NEW.geo_core_version
  OR OLD.member_set_digest IS NOT NEW.member_set_digest
  OR OLD.alias_version IS NOT NEW.alias_version
  OR OLD.sampling_rule_version IS NOT NEW.sampling_rule_version
  OR OLD.start_at IS NOT NEW.start_at
  OR OLD.end_at IS NOT NEW.end_at
  OR OLD.plan_snapshot IS NOT NEW.plan_snapshot
BEGIN SELECT RAISE(ABORT,'discovery window identity is immutable'); END;
CREATE TRIGGER discovery_slot_identity_update
BEFORE UPDATE ON discovery_slots
WHEN OLD.id IS NOT NEW.id
  OR OLD.window_id IS NOT NEW.window_id
  OR OLD.slot_key IS NOT NEW.slot_key
  OR OLD.question_id IS NOT NEW.question_id
  OR OLD.question_version IS NOT NEW.question_version
  OR OLD.question_type IS NOT NEW.question_type
  OR OLD.platform IS NOT NEW.platform
  OR OLD.sample_ordinal IS NOT NEW.sample_ordinal
  OR OLD.expected_channel IS NOT NEW.expected_channel
  OR OLD.expected_config_fingerprint IS NOT NEW.expected_config_fingerprint
  OR OLD.alias_version IS NOT NEW.alias_version
BEGIN SELECT RAISE(ABORT,'discovery slot identity is immutable'); END;
CREATE TRIGGER discovery_window_closed_update
BEFORE UPDATE ON discovery_windows WHEN OLD.status='closed'
BEGIN SELECT RAISE(ABORT,'closed discovery window is immutable'); END;
CREATE TRIGGER discovery_window_closed_delete
BEFORE DELETE ON discovery_windows WHEN OLD.status='closed'
BEGIN SELECT RAISE(ABORT,'closed discovery window is immutable'); END;
CREATE TRIGGER discovery_slot_closed_insert
BEFORE INSERT ON discovery_slots WHEN (SELECT status FROM discovery_windows WHERE id=NEW.window_id)='closed'
BEGIN SELECT RAISE(ABORT,'cannot add slot to closed discovery window'); END;
CREATE TRIGGER discovery_slot_closed_update
BEFORE UPDATE ON discovery_slots WHEN (SELECT status FROM discovery_windows WHERE id=OLD.window_id)='closed'
BEGIN SELECT RAISE(ABORT,'closed discovery slot is immutable'); END;
CREATE TRIGGER discovery_slot_closed_delete
BEFORE DELETE ON discovery_slots WHEN (SELECT status FROM discovery_windows WHERE id=OLD.window_id)='closed'
BEGIN SELECT RAISE(ABORT,'closed discovery slot is immutable'); END;
CREATE TRIGGER discovery_attempt_identity_insert
BEFORE INSERT ON discovery_slot_attempts
BEGIN
 SELECT CASE WHEN NEW.job_id IS NOT NULL AND NOT EXISTS(
  SELECT 1 FROM jobs j JOIN discovery_slots s ON s.id=NEW.slot_id
  JOIN discovery_windows w ON w.id=s.window_id
  WHERE j.id=NEW.job_id AND j.brand_id=w.brand_id AND j.question_id=s.question_id
   AND CAST(j.question_version AS TEXT)=s.question_version AND j.platform=s.platform)
 THEN RAISE(ABORT,'discovery job does not match slot identity') END;
 SELECT CASE WHEN NEW.observation_id IS NOT NULL AND NOT EXISTS(
  SELECT 1 FROM observations o JOIN discovery_slots s ON s.id=NEW.slot_id
  JOIN discovery_windows w ON w.id=s.window_id
  WHERE o.id=NEW.observation_id AND o.brand_id=w.brand_id
   AND o.question_id=s.question_id AND CAST(o.question_version AS TEXT)=s.question_version
   AND o.platform=s.platform)
 THEN RAISE(ABORT,'discovery observation does not match slot identity') END;
END;
CREATE TRIGGER discovery_attempt_identity_update
BEFORE UPDATE ON discovery_slot_attempts
BEGIN
 SELECT CASE WHEN NEW.job_id IS NOT NULL AND NOT EXISTS(
  SELECT 1 FROM jobs j JOIN discovery_slots s ON s.id=NEW.slot_id
  JOIN discovery_windows w ON w.id=s.window_id
  WHERE j.id=NEW.job_id AND j.brand_id=w.brand_id AND j.question_id=s.question_id
   AND CAST(j.question_version AS TEXT)=s.question_version AND j.platform=s.platform)
 THEN RAISE(ABORT,'discovery job does not match slot identity') END;
 SELECT CASE WHEN NEW.observation_id IS NOT NULL AND NOT EXISTS(
  SELECT 1 FROM observations o JOIN discovery_slots s ON s.id=NEW.slot_id
  JOIN discovery_windows w ON w.id=s.window_id
  WHERE o.id=NEW.observation_id AND o.brand_id=w.brand_id
   AND o.question_id=s.question_id AND CAST(o.question_version AS TEXT)=s.question_version
   AND o.platform=s.platform)
 THEN RAISE(ABORT,'discovery observation does not match slot identity') END;
END;
