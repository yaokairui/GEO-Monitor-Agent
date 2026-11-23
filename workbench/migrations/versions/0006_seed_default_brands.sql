-- Seed the three default brands.
--
-- Store.__init__() used to INSERT OR IGNORE these on every open. The seed is a
-- declared data migration now and only ever adds these three primary keys; it
-- never updates or deletes an existing brand, so an adopted database keeps its
-- own names and colours.
--
-- Declared data change (see MUTATIONS in runner.py): table brands, inserts only,
-- limited to the ids below.
INSERT INTO brands(id,name,color) VALUES('hongdetang','弘德堂','#3976e8')
    ON CONFLICT(id) DO NOTHING;
INSERT INTO brands(id,name,color) VALUES('hepu','赫璞 HEPU','#49a58b')
    ON CONFLICT(id) DO NOTHING;
INSERT INTO brands(id,name,color) VALUES('mediste','美华康辰','#926bd3')
    ON CONFLICT(id) DO NOTHING;
