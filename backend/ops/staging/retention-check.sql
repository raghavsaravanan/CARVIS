-- The retention alert (M2 B10; doc 09, "Retention"). A complete purge pass always ends with one retention_purge audit
-- event whose count is 0, so its absence for three hours means that the passes stopped, hang or fail.
-- Row security is off for this read: a login that cannot bypass it fails here instead of seeing no event.
SET row_security = off;
SELECT CASE WHEN EXISTS (
    SELECT 1 FROM carvis.audit_events
    WHERE action = 'retention_purge' AND row_count = 0 AND created_at > pg_catalog.now() - interval '3 hours')
  THEN 'ok' ELSE 'stalled' END;
