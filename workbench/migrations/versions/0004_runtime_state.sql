-- runtime_state used to be created lazily by Runtime.__init__().
--
-- It is part of the managed schema now: preflight and migration can rely on it
-- existing, and Runtime must never create tables.
CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
