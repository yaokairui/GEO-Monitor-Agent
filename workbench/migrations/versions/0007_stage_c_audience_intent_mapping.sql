-- 0007: Stage C domain tables (TargetAudience, UserIntent and versioned mapping).
--
-- Pure DDL: no existing business row is inserted, updated or deleted, so no
-- MUTATIONS declaration is required. 0001-0006 are left untouched.
--
-- Contract decisions (see the Stage C OpenSpec design):
--   * 04's user_intent_questions example lacked question_version; 07 and the
--     OpenAPI contract require it, so this table is versioned.
--   * 04's target_audiences lacked source_kind/source_note; 06 requires both,
--     and evidence_status is added so a business hypothesis is never shown as
--     verified research.
--   * `questions` has only PRIMARY KEY(id), NOT UNIQUE(brand_id,id). A composite
--     FK to questions is therefore impossible. Cross-brand and version
--     existence are enforced by real triggers instead of service-only checks.

CREATE TABLE target_audiences (
  id TEXT PRIMARY KEY,
  brand_id TEXT NOT NULL REFERENCES brands(id) ON DELETE RESTRICT,
  code TEXT NOT NULL,
  name TEXT NOT NULL CHECK (length(trim(name)) > 0),
  description TEXT NOT NULL DEFAULT '',
  scenarios_json TEXT NOT NULL DEFAULT '[]',
  needs_json TEXT NOT NULL DEFAULT '[]',
  pain_points_json TEXT NOT NULL DEFAULT '[]',
  decision_factors_json TEXT NOT NULL DEFAULT '[]',
  evidence_summary_json TEXT NOT NULL DEFAULT '{}',
  source_kind TEXT NOT NULL CHECK (source_kind IN ('interview','analytics','business_hypothesis','other')),
  source_note TEXT,
  evidence_status TEXT NOT NULL DEFAULT 'hypothesis' CHECK (evidence_status IN ('hypothesis','verified')),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','archived')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  archived_at TEXT,
  row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
  UNIQUE (brand_id, id),
  UNIQUE (brand_id, code),
  CHECK (NOT (source_kind IN ('business_hypothesis','other') AND evidence_status = 'verified')),
  CHECK (NOT (evidence_status = 'verified' AND (source_note IS NULL OR length(trim(source_note)) = 0))),
  CHECK ((status = 'archived') = (archived_at IS NOT NULL))
);
CREATE INDEX stage_c_audiences_brand_status ON target_audiences(brand_id, status, updated_at);

CREATE TABLE user_intents (
  id TEXT PRIMARY KEY,
  brand_id TEXT NOT NULL REFERENCES brands(id) ON DELETE RESTRICT,
  code TEXT NOT NULL,
  name TEXT NOT NULL CHECK (length(trim(name)) > 0),
  category TEXT NOT NULL DEFAULT 'uncategorized',
  description TEXT NOT NULL DEFAULT '',
  user_job TEXT NOT NULL CHECK (length(trim(user_job)) > 0),
  situation TEXT,
  desired_outcome TEXT NOT NULL CHECK (length(trim(desired_outcome)) > 0),
  context_json TEXT NOT NULL DEFAULT '{}',
  success_criteria_json TEXT NOT NULL DEFAULT '{}',
  priority INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','paused','archived')),
  source_type TEXT NOT NULL DEFAULT 'operator',
  source_snapshot_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  archived_at TEXT,
  row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
  UNIQUE (brand_id, id),
  UNIQUE (brand_id, code),
  CHECK ((status = 'archived') = (archived_at IS NOT NULL))
);
CREATE INDEX stage_c_intents_brand_status ON user_intents(brand_id, status, category);

-- Both sides are new tables with UNIQUE(brand_id,id), so composite foreign keys
-- make a cross-brand link structurally impossible.
CREATE TABLE intent_audience_links (
  brand_id TEXT NOT NULL,
  intent_id TEXT NOT NULL,
  audience_id TEXT NOT NULL,
  relevance TEXT NOT NULL DEFAULT 'secondary' CHECK (relevance IN ('primary','secondary','possible')),
  rationale TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (intent_id, audience_id),
  FOREIGN KEY (brand_id, intent_id) REFERENCES user_intents(brand_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (brand_id, audience_id) REFERENCES target_audiences(brand_id, id) ON DELETE RESTRICT
);
CREATE INDEX stage_c_ial_brand_audience ON intent_audience_links(brand_id, audience_id, intent_id);

-- Versioned coverage mapping. The composite FK to user_intents is safe; the
-- questions side is guarded by triggers because no UNIQUE(brand_id,id) exists.
-- question_versions DOES have PRIMARY KEY(question_id,version), so the version
-- identity is protected by a real composite ON DELETE RESTRICT foreign key:
-- deleting a referenced historical version can never leave a dangling mapping.
CREATE TABLE user_intent_questions (
  brand_id TEXT NOT NULL,
  intent_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  question_version INTEGER NOT NULL CHECK (question_version >= 1),
  relation_type TEXT NOT NULL CHECK (relation_type IN ('primary','supporting','exploratory')),
  coverage_note TEXT NOT NULL DEFAULT '',
  mapping_status TEXT NOT NULL DEFAULT 'active' CHECK (mapping_status IN ('active','needs_review')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  review_required_at TEXT,
  PRIMARY KEY (intent_id, question_id),
  FOREIGN KEY (brand_id, intent_id) REFERENCES user_intents(brand_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (question_id, question_version)
    REFERENCES question_versions(question_id, version) ON DELETE RESTRICT
);
CREATE INDEX stage_c_uiq_brand_question ON user_intent_questions(brand_id, question_id);

CREATE TRIGGER stage_c_uiq_insert_guard
BEFORE INSERT ON user_intent_questions
BEGIN
  SELECT RAISE(ABORT, 'stage c: question brand mismatch or question missing')
  WHERE NOT EXISTS (
    SELECT 1 FROM questions q
    WHERE q.id = NEW.question_id AND q.brand_id = NEW.brand_id
  );
  SELECT RAISE(ABORT, 'stage c: question version does not exist')
  WHERE NOT EXISTS (
    SELECT 1 FROM question_versions v
    WHERE v.question_id = NEW.question_id AND v.version = NEW.question_version
  );
END;

CREATE TRIGGER stage_c_uiq_update_guard
BEFORE UPDATE OF brand_id, question_id, question_version ON user_intent_questions
BEGIN
  SELECT RAISE(ABORT, 'stage c: question brand mismatch or question missing')
  WHERE NOT EXISTS (
    SELECT 1 FROM questions q
    WHERE q.id = NEW.question_id AND q.brand_id = NEW.brand_id
  );
  SELECT RAISE(ABORT, 'stage c: question version does not exist')
  WHERE NOT EXISTS (
    SELECT 1 FROM question_versions v
    WHERE v.question_id = NEW.question_id AND v.version = NEW.question_version
  );
END;

-- A new Question Version never rewrites existing mappings and never touches
-- Discovery / jobs / observations. It only asks for a human coverage review.
-- updated_at MUST be maintained here too, otherwise a state transition would
-- leave the row claiming it was last touched at creation time.
CREATE TRIGGER stage_c_uiq_needs_review_on_new_version
AFTER INSERT ON question_versions
BEGIN
  UPDATE user_intent_questions
     SET mapping_status = 'needs_review',
         review_required_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'),
         updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
   WHERE question_id = NEW.question_id
     AND question_version < NEW.version
     AND mapping_status = 'active';
END;
