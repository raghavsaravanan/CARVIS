-- Last part of the restore transaction (M2 B10; see restore.sh). Any failure here rolls everything back.
SET CONSTRAINTS ALL IMMEDIATE;
SELECT pg_catalog.set_config('carvis_restore.expected', :'expected', true);
DO $restore$
DECLARE
  t record;
  n bigint;
  saved json := pg_catalog.current_setting('carvis_restore.state')::json;
  item json;
BEGIN
  -- Every table holds exactly the rows of the dump.
  FOR t IN SELECT c.relname FROM pg_catalog.pg_class c
           WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND c.relkind = 'r' ORDER BY c.relname LOOP
    EXECUTE pg_catalog.format('SELECT count(*) FROM carvis.%I', t.relname) INTO n;
    IF n IS DISTINCT FROM COALESCE((pg_catalog.current_setting('carvis_restore.expected')::json ->> t.relname)::bigint, 0)
    THEN
      RAISE EXCEPTION 'restore failed: carvis.% does not hold the rows of the dump', t.relname;
    END IF;
  END LOOP;
  -- Transaction stamps (xid8) mean "written by the current transaction". A new cluster counts its transactions from
  -- the start, so a restored stamp could equal a later transaction's ID. 0 is never a transaction's ID.
  FOR t IN SELECT c.relname, a.attname FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
           WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND c.relkind = 'r' AND a.attnum > 0
             AND NOT a.attisdropped AND a.atttypid = 'pg_catalog.xid8'::pg_catalog.regtype ORDER BY 1, 2 LOOP
    EXECUTE pg_catalog.format('UPDATE carvis.%I SET %I = ''0'' WHERE %I IS NOT NULL', t.relname, t.attname, t.attname);
  END LOOP;
  FOR item IN SELECT * FROM pg_catalog.json_array_elements(saved -> 'keys') LOOP
    EXECUTE pg_catalog.format('ALTER TABLE carvis.%I ALTER CONSTRAINT %I %s', item ->> 0, item ->> 1,
      CASE WHEN NOT (item ->> 2)::boolean THEN 'NOT DEFERRABLE'
           WHEN (item ->> 3)::boolean THEN 'DEFERRABLE INITIALLY DEFERRED'
           ELSE 'DEFERRABLE INITIALLY IMMEDIATE' END);
  END LOOP;
  FOR item IN SELECT * FROM pg_catalog.json_array_elements(saved -> 'triggers') LOOP
    EXECUTE pg_catalog.format('ALTER TABLE carvis.%I %s TRIGGER %I', item ->> 0,
      CASE item ->> 2 WHEN 'O' THEN 'ENABLE' WHEN 'A' THEN 'ENABLE ALWAYS' WHEN 'R' THEN 'ENABLE REPLICA'
                      ELSE 'DISABLE' END, item ->> 1);
  END LOOP;
  FOR item IN SELECT * FROM pg_catalog.json_array_elements(saved -> 'force') LOOP
    IF (item ->> 2)::boolean THEN
      EXECUTE pg_catalog.format('ALTER TABLE carvis.%I FORCE ROW LEVEL SECURITY', item ->> 0);
    END IF;
  END LOOP;
END
$restore$;
\ir restore-state.sql
SELECT :'state' = :'state_before' AS restore_state_same \gset
\if :restore_state_same
\else
DO $restore$ BEGIN RAISE EXCEPTION 'restore failed: row security, triggers or keys differ from before'; END $restore$;
\endif
\if :{?fail_at}
DO $restore$ BEGIN RAISE EXCEPTION 'restore: forced failure (test)'; END $restore$;
\endif
