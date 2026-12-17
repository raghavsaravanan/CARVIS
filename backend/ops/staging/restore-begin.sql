-- First part of the restore transaction (M2 B10; see restore.sh). Runs as carvis_owner, the owner of every table.
SET LOCAL ROLE carvis_owner;
\ir restore-state.sql
\set state_before :state
SELECT pg_catalog.set_config('carvis_restore.state', :'state_before', true);
DO $restore$
DECLARE
  t record;
  held boolean;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_class c WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace
             AND c.relkind = 'r' AND c.relowner <> 'carvis_owner'::pg_catalog.regrole) THEN
    RAISE EXCEPTION 'restore refused: a carvis table is not owned by carvis_owner';
  END IF;
  -- Rows go in as they were: no trigger rewrites an ID, a time or a state, and row security neither hides nor refuses.
  -- The two tables that reference each other (conversations and turns) load in either order.
  FOR t IN SELECT c.relname FROM pg_catalog.pg_class c
           WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND c.relkind = 'r' ORDER BY c.relname LOOP
    EXECUTE pg_catalog.format('ALTER TABLE carvis.%I DISABLE TRIGGER USER, NO FORCE ROW LEVEL SECURITY', t.relname);
  END LOOP;
  FOR t IN SELECT c.relname, k.conname FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
           WHERE k.connamespace = 'carvis'::pg_catalog.regnamespace AND k.contype = 'f' ORDER BY 1, 2 LOOP
    EXECUTE pg_catalog.format('ALTER TABLE carvis.%I ALTER CONSTRAINT %I DEFERRABLE INITIALLY DEFERRED',
                              t.relname, t.conname);
  END LOOP;
  -- Only a database that the migrations have just made: nothing but the rows they add themselves.
  FOR t IN SELECT c.relname FROM pg_catalog.pg_class c
           WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND c.relkind = 'r'
             AND c.relname NOT IN ('brain_scopes', 'vocabulary') ORDER BY c.relname LOOP
    EXECUTE pg_catalog.format('SELECT EXISTS (SELECT 1 FROM carvis.%I)', t.relname) INTO held;
    IF held THEN
      RAISE EXCEPTION 'restore refused: the database already holds data';
    END IF;
  END LOOP;
  -- The migrations' own rows are in the dump too.
  DELETE FROM carvis.brain_scopes;
  DELETE FROM carvis.vocabulary;
END
$restore$;
SET CONSTRAINTS ALL DEFERRED;
