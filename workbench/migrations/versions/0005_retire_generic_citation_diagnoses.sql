-- Retire the old generic citation-gap diagnosis.
--
-- Store.__init__() used to run this UPDATE on every open, which made a read path
-- silently rewrite business rows. It is a declared data migration now: at most
-- diagnoses.status may change, and only for rows matching the predicate below.
-- Raw observations and evidence are untouched.
--
-- Declared data change (see MUTATIONS in runner.py): table diagnoses, column
-- status, rows with kind = 'insufficient_evidence' and status = 'open'.
UPDATE diagnoses
   SET status = 'superseded'
 WHERE kind = 'insufficient_evidence'
   AND status = 'open';
