# Staging runbook: backup, restore, retention alert and the live voice test tooling

M2 B10 preparation. Nothing here has run against Supabase, Render, R2, Qdrant Cloud or Vapi; every step that does needs
the owner's approval of the staging plan (`checkpoints/m2-b10-2026-12-13/staging-plan.md`, outside the repository). The
tooling is tested on real PostgreSQL 16 (CI) and 17 (local), with the real `age` and `rclone` in a local rehearsal.

Files: `backend/ops/staging/` (scripts, SQL, `Dockerfile`, `render.yaml`, call page), `backend/vapi/recorder.py`,
`backend/staging_synthetic.py`, and `backend/vapi_assistant.py --staging`.

## The cron job: retention alert and nightly backup

One Render cron job, every hour, built from `backend/ops/staging/Dockerfile` (PostgreSQL 17 client tools, `age`,
`rclone`; no secret in the image). Its settings and those of the web service are in `backend/ops/staging/render.yaml`;
the root `render.yaml` describes the legacy service and is unchanged.

- **Retention alert** (`retention-check.sh`), every hour: exits 1 unless the database holds a `retention_purge` audit
  event with count 0 from the last three hours. A complete purge pass always ends with one, so a pass that stops, hangs
  or fails raises it ([09](../architecture/09-deployment-operations.md), "Retention"). Render sends its failure e-mail.
  It also fails when the database cannot be read, including with a login that cannot bypass row security.
- **Backup** (`backup.sh`), at `BACKUP_HOUR_UTC` (09): `pg_dump` of the `carvis` and `carvis_migrations` schemas in
  custom format, checked for the version table and the CARVIS tables, encrypted with `age` to `AGE_RECIPIENT`, and copied
  with `rclone` to `BACKUP_TARGET`. The plain dump exists only in a private temporary directory that is removed on every
  exit. The bucket deletes files after 14 days.
- Both use `BACKUP_DATABASE_URL`, the read-only `backup_reader` login (`pg_read_all_data`, `BYPASSRLS`, plan step A6).
  It is also the alert's reader, so the alert needs no role of its own.
- Outside `CARVIS_ENV=local` every database address must be a `postgresql://` URL whose query names
  `sslmode=verify-full` exactly once, as the API's rule requires. The query must be written plainly (no `%`, space, `#`
  or `service`), so that libpq reads it exactly as the check does; percent-encoding in the user name or password is
  fine. A certificate path with a space is refused: use a path without one. No script prints an address.
- One failure never skips the other step; the job exits 1 if either failed. Act on a failure e-mail the same day: one
  backup a day meets the 24-hour objective only while it succeeds.
- **Suspending staging** means suspending the cron job too: without the API no pass runs, and the alert would fire every
  hour.

## Restore

Into a new, empty database: a second Supabase project for the timed drill (plan step A10), or a local `postgres:17`
container. No superuser right is needed; on Supabase the migration login is `postgres`.

1. **Decrypt** on the Mac, where the private key is: `age --decrypt -i ~/carvis-staging-secrets/backup-key.txt -o
   carvis-….dump carvis-….dump.age`. Delete the plain file when done.
2. **Migrate** the new database to the dump's revision, as in plan step A5: `python -m alembic -c migrations/alembic.ini
   upgrade <revision>`. The migrations create the roles, tables, policies and grants; the restore loads only rows.
3. **Restore**, with the PostgreSQL 17 client tools (the cron image has them):
   `RESTORE_DATABASE_URL='<migration login URL, sslmode=verify-full>' sh backend/ops/staging/restore.sh carvis-….dump`.
   It refuses a dump at another revision and a database that holds data, and prints the rows per table.
4. **Logins**: create `api_staging` and `backup_reader` and grant the runtime login (plan step A6).
5. **Check**: `/readyz` answers ready; compare the printed counts with the source; delete the plain dump.

**How it works.** One transaction, as `carvis_owner`, the owner of every table: user triggers off (so no trigger
rewrites an ID, a time or a state), forced row security off (so the owner sees and loads every row), foreign keys
deferred (`conversations` and `turns` reference each other); the rows the migrations add themselves (`brain_scopes`,
`vocabulary`) are replaced by the dump's; every row loaded; each table's count checked against the dump; transaction
stamps set to 0 (below); then every trigger, row-security flag and key timing set back and compared with the state
before. Any failure rolls back all of it, and the load is written out in full before the transaction starts.

**Transaction stamps (`xid8`).** `vehicles.archived_xact`, `conversations.ended_xact` and `turns.created_xact` mean
"written by the current transaction": they are compared with `pg_current_xact_id()` for equality only (B4, B6 round 1,
F-1 class, E-11). A logical restore into a new cluster restarts the transaction counter, so a restored stamp could equal
the ID of a later transaction and let it pass a guard meant for the transaction that wrote it. The restore therefore
sets every non-null stamp to 0, which is never a transaction's ID. They carry no other meaning, so nothing is lost.

**Measured locally** (PostgreSQL 17.12, the cron image, real `age` and `rclone`, a small database): new database,
migrations and restore in 3 seconds; every row equal, stamps 0, catalog equal to a fresh migration. The Supabase drill
and its two-hour target are not measured yet.

**Not solved: users after a project change.** `users` keeps the identity provider's issuer and subject. A new Supabase
project has a new issuer, so restored users no longer match their sign-ins and their data is unreachable until they are
linked again. Harmless in staging. Before production: restore production from Supabase's own backup into the same
project (issuer unchanged), and design the re-link for the nightly-dump path.

## Source removal

Staging holds only synthetic sources. Before the first real source is registered anywhere, these rules apply
([07](../architecture/07-brain.md), "Changing evidence"):

- **Backups.** `CARVIS_BACKUP_DAYS` on the operators' Mac is at least the life of every backup of the database (the
  bucket's 14 days today; a PITR window counts too). `brain erase` deletes a register file only that many days, plus one,
  after the `end_rights`. A backup kept longer brings the text back past that point.
- **After any restore, run `brain replay` before the API serves again,** also when no update is missing: the restored
  rows may hold text of a document whose right has since ended, and `replay` erases it again. `brain check` reports text
  that stayed.
- **Copies outside the database and the register** are deleted by hand when the right ends: the B7b drafts, the
  registration file, the original and its page files, and the file at any parser service (LlamaParse keeps uploads for
  its own retention), and calls the voice provider stored that spoke from it (B5e). The Brain writes no search point (13
  §2). `source_rights.reference` names the agreement without repeating the document's title, because
  it is not erased. The legacy ingest path never takes a registered real source.
- **Not erased:** dead tuples and write-ahead log until vacuum and recycling, and physical backups for their retention.

## Search store: invented records for call 3

`QDRANT_URL=… QDRANT_API_KEY=… python -m staging_synthetic --collection carvis_specs_v2_staging` (from `backend/`)
writes two invented engine-oil capacities for an invented 2030 Carvis Testbed, in the staging shop
`shop_staging_synthetic`, marked reviewed with a label that says they are invented, and then runs the activation
acceptance check (two answers, another year, a value not on file). It writes only to a collection named
`carvis_specs_v2_staging…` that is not behind an alias and holds nothing but synthetic records. `migrate_v2 activate`
refuses any collection that holds one.

## Live voice test tooling (plan part B)

- **Assistant** (step B3): `python backend/vapi_assistant.py --staging --public-url https://<staging> --credential-id
  <Vapi credential ID> [--max-minutes 5]` with `VAPI_PRIVATE_KEY` of the staging organization. Creates, never updates.
  Only `lookup_spec` and `set_work_context` (and ending the call), the version 2 prompt (`vapi/assistant_prompt_v2.md`),
  the webhook credential by reference (no secret in the assistant), recording, video, packet capture, logs and transcript
  off, and a call limit of 1 to 8 minutes. It prints the settings and sends them after a typed `yes`.
- **Vapi's call record** (`vapi/client.py`, gate G-V2): the server now permits Vapi's descriptive fields, permits a field
  naming another assistant, version, squad, workflow, phone leg or customer only when null, and refuses a call whose
  `artifactPlan` turns any recording, log or transcript switch on, or leaves one out (Vapi's default is on). Call 1
  confirms the real shape.
- **Recorder** (step B4, calls 1 and 2): start command `cd backend && uvicorn vapi.recorder:app --host 0.0.0.0 --port
  $PORT`, with `VAPI_WEBHOOK_SECRET`, optionally `RECORDER_HMAC_SECRET` (the HMAC credential's secret, for G-V1) and,
  for call 2, `RECORDER_PLAN=delay:20,error,ok`. It answers `/readyz`, gives every tool call a fixed non-answer, and writes
  one JSON line per request to the log with shapes only (`backend/vapi/recorder.py` lists exactly what).
- **Call page**: `python backend/ops/staging/call_page.py --api https://<staging>`, then open
  http://127.0.0.1:8765/. It asks for the test user's access token and keeps it in that process; the page talks to Vapi
  with the public key typed into it, and to staging only through six forwarded `/v1` requests (create and confirm the
  invented vehicle, open a conversation, start, bind and end a call). Before step B4 pin the Vapi web SDK version and add
  its integrity hash [?].
- Turning version 2 on for staging (`settings.py`) is B5e's change, not this tooling's.
