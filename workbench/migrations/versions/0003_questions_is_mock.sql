-- Versioned compatibility migration for questions.is_mock.
--
-- Earlier builds added the column out of band inside Store.__init__() and then
-- backfilled it from questions.extra. A database created by 0002 does not have
-- the column yet, and an adopted legacy database may or may not have it, so this
-- migration is the only place the column and the backfill are defined.
--
-- Declared data change (see MUTATIONS in runner.py): table questions, column
-- is_mock, rows whose extra JSON carries is_mock = 1. Every other column and
-- every other row must be byte-identical after this migration.
ALTER TABLE questions ADD COLUMN is_mock INTEGER NOT NULL DEFAULT 0;
UPDATE questions
   SET is_mock = 1
 WHERE is_mock = 0
   AND json_valid(extra)
   AND json_extract(extra, '$.is_mock') = 1;
