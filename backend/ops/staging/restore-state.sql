-- What the restore suspends and must leave exactly as it found it (M2 B10): forced row security, the state of every
-- user trigger and the timing of every foreign key in the carvis schema. Sets the psql variable :state.
SELECT pg_catalog.json_build_object(
  'force', (SELECT pg_catalog.json_agg(pg_catalog.json_build_array(c.relname, c.relrowsecurity, c.relforcerowsecurity)
                                       ORDER BY c.relname)
            FROM pg_catalog.pg_class c WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND c.relkind = 'r'),
  'triggers', (SELECT pg_catalog.json_agg(pg_catalog.json_build_array(c.relname, t.tgname, t.tgenabled)
                                          ORDER BY c.relname, t.tgname)
               FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
               WHERE c.relnamespace = 'carvis'::pg_catalog.regnamespace AND NOT t.tgisinternal),
  'keys', (SELECT pg_catalog.json_agg(pg_catalog.json_build_array(c.relname, k.conname, k.condeferrable, k.condeferred)
                                      ORDER BY c.relname, k.conname)
           FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
           WHERE k.connamespace = 'carvis'::pg_catalog.regnamespace AND k.contype = 'f'))::text AS state \gset
