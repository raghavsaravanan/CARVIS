# Backend configuration reference

How the FastAPI backend is configured and how it behaves at startup, at its request boundary and
against PostgreSQL. Installation, the local run command and dependency locking are in the
[root README](../../README.md#development-setup); design and rationale are in
[`architecture.md`](architecture.md).

## Local environment file

`backend/setup.sh` loads `backend/.env` with python-dotenv's `load_dotenv(override=False)`, as the
API does, and never sources the file as shell. As a result:

- a variable present in the environment takes precedence even when it is empty;
- `${VAR}` references resolve the same way;
- `PYTHON_DOTENV_DISABLED` is honoured.

Surrounding whitespace is trimmed; internal whitespace is kept. The script uses `.venv/bin/python`
(or `CARVIS_SETUP_PYTHON`). It exits with status 2 if it cannot read `.env` safely, for example when
python-dotenv is not installed or a value spans several lines.

Keep provider credentials in the local `backend/.env`; never commit secrets, source manuals,
captured images, parse caches, Qdrant data, or review exports.

## Environment and startup guards

`CARVIS_ENV` is `local`, `staging` or `production`; when unset the API assumes `production`, and any
other value, or `local` on Render, refuses to start. Outside `local` the API also refuses to start
without `VAPI_WEBHOOK_SECRET`. `/vapi-tool` rejects every request whose `X-Vapi-Secret` header does not
exactly match the configured secret (surrounding whitespace in the variable is ignored), so to
exercise the webhook locally set it (any value, matching the assistant's tool headers) together with
`CARVIS_ENV=local`. With `CARVIS_ENV=local` alone the rest of the API runs without a secret.

**Legacy routes work only with `CARVIS_ENV=local`.** In every other environment `/vision-query` and every
`/conversation/sessions…` route answer 404 `{"detail": "Not Found"}` before the request is read, and `/vapi-tool`
answers the same after its secret check. No setting turns them on elsewhere: they have no user
authentication, and the legacy collection holds quarantined records. They stay off until the app uses `/v1`.
The current iPhone app therefore needs a local server. The log line at startup says `legacy_routes=on` or `off`.

Outside `local` the API also refuses to start unless `CARVIS_DEFAULT_SHOP_ID` (the shop of every legacy
lookup; a `shop_id` in a request is ignored, except on the operator's `/upload`) and `CARVIS_QDRANT_COLLECTION` are set, and, when
both `SPACETIMEDB_URI` and `SPACETIMEDB_TOKEN` are set (telemetry on), `SPACETIMEDB_DB_NAME`. The old fallbacks `shop_demo`,
`george_specs` and `hackutd` apply only with `CARVIS_ENV=local`. To keep a deployment's current
behavior, set these variables to the values it was implicitly using.

## Provider credentials and other variables

The variables that the sections below do not cover. Credentials belong in the local `backend/.env` only; none is
needed by the tests or CI.

| Variable | Read by | Meaning |
| --- | --- | --- |
| `VISION_PROVIDER` | API (`/vision-query`, camera photos) | `nemotron` (default); any other value uses OpenAI. Optional visual context only, never vehicle or repair-fact proof. |
| `NVIDIA_API_KEY` | API | The vision key when `VISION_PROVIDER=nemotron`; missing, the vision call answers `not_configured`. |
| `OPENAI_API_KEY` | API | The vision key for any other `VISION_PROVIDER`. |
| `VISION_MODEL` | API | The model of a non-Nemotron provider (default `gpt-5.5`). |
| `NEMOTRON_MAX_TOKENS` | API | The vision answer's token limit (default 2048). |
| `QDRANT_URL`, `QDRANT_API_KEY` | API, `qdrant_v2`, `staging_synthetic` | A remote Qdrant; set both or neither (local storage otherwise). On Render both are required. |
| `CARVIS_INGEST_COLLECTION` | legacy ingestion (`qdrant_v2`) | The unaliased staging collection that `/upload` writes pending records to (default `carvis_specs_v2`). |
| `CARVIS_PARSER_VERSION` | legacy ingestion (`ingest.py`) | The LlamaParse version of `/upload` parsing (default `latest`); part of the parse-cache key. Brain ingestion takes `--parser-version` instead. |
| `RENDER` | API, webhook auth | Set by Render; with `CARVIS_ENV=local` the API refuses to start. |
| `VAPI_PRIVATE_KEY` | `vapi_assistant.py` (operator) | The Vapi API key for creating or updating an assistant; not needed for `--dry-run`. Never read by the API. |
| `VAPI_ASSISTANT_ID` | `vapi_assistant.py` | The assistant to update; must be unset with `--staging`, which only creates one. |
| `VAPI_CREDENTIAL_ID` | `vapi_assistant.py --staging` | The dashboard credential that holds the webhook secret (or `--credential-id`), so no secret is written into the assistant. |
| `RECORDER_HMAC_SECRET` | `vapi/recorder.py` (staging voice test) | Which HMAC forms of a signature header match, for the recorded test calls. |
| `RECORDER_PLAN` | `vapi/recorder.py` | Steps for successive tool calls: `ok`, `error` or `delay:N` (N from 0 to 60). |
| `STAGING_ACCESS_TOKEN` | `ops/staging/call_page.py` | The test user's access token for the local call page; prompted for when unset. |
| `CARVIS_TEST_FAIL_AT` | migrations 0004, 0008, 0013 (tests) | With `CARVIS_ENV=local` only: fail a migration at the named step, to test its rollback. |

The B7f switch is documented by its own package.

## Operator upload endpoint

`/upload` is an operator-only endpoint. It rejects every request (401) that does not carry exactly one
`X-Carvis-Operator-Token` header exactly matching `CARVIS_OPERATOR_TOKEN` (surrounding whitespace in the variable is
ignored); when the variable is unset or blank every upload is rejected, though the API still starts.
Accepted files must begin with the `%PDF-` magic and be at most 50 MiB (larger bodies get 413 and stop
streaming at the cap). These checks run before ingestion is scheduled, so a rejected request never
reaches LlamaParse.

## Request limits and error messages

Every other route caps its request body while it streams, and answers 413 `{"detail": …}` with
`Connection: close` above the cap:

| Route | Body cap |
| --- | --- |
| `/vision-query` and camera photos | 8 MiB image plus 64 KiB of form fields |
| `/vapi-tool` | 4 MiB |
| Every other route | 64 KiB |

Unexpected failures return a fixed message, such as `Specification lookup is temporarily
unavailable.`, never exception text; the reason is logged on the server.

## Logging

Carvis's own logs are JSON lines by default; set `CARVIS_LOG_FORMAT=text` for the human-readable
format. Structured log fields pass an explicit allowlist (`FIELD_POLICY` in `backend/log_config.py`),
so request paths log codes, counts, type names, known vocabularies and salted fingerprints of
caller-supplied IDs, never the mechanic's questions, transcripts, answers, images, model output,
phone-supplied reasons, caller-chosen IDs or exception messages. Uvicorn's own access and error lines
(and the httpx and openai libraries' loggers) stay outside that policy; B1 did not change them. Limits are listed in
[`architecture.md`](architecture.md#api-contracts).

## PostgreSQL foundation, health and request IDs (M2 B1)

- `GET /healthz` answers 200 `{"status": "ok"}` and consults nothing. `GET /health` is unchanged.
- `GET /readyz` answers 200 `{"status": "ready"}` only when PostgreSQL is reachable and the recorded
  Alembic revision is this build's head; otherwise 503 `{"status": "not_ready", "reason": …}` with
  `starting`, `database_unconfigured`, `database_misconfigured`, `database_unreachable` or
  `migrations_pending`. The probe has a hard 2-second deadline, opens one connection at a time, resolves host names on one
  dedicated thread (never more than one lookup outstanding), tries hosts in order and every address
  of each, resolving a host only after the earlier ones have failed, all within that deadline, and
  concurrent requests share it. A first host name whose lookup stalls makes the probe report
  `database_unreachable` even if a later host is healthy (accepted B1 limit).
- `CARVIS_DATABASE_URL` (optional in B1, transitional): the API's PostgreSQL URL. `postgresql://`,
  `postgres://` and `postgresql+psycopg://` are accepted and use the psycopg 3 driver; anything else
  refuses boot outside `local` (in `local` it boots and `/readyz` reports `database_misconfigured`).
  Unset means `/readyz` reports `database_unconfigured`. The value is never logged.
- `CARVIS_MIGRATION_DATABASE_URL`: the privileged login that runs migrations (separate from the API's
  URL; there is no fallback). PostgreSQL 16 or later. From `backend/`:

  ```bash
  CARVIS_MIGRATION_DATABASE_URL=postgresql://… ../.venv/bin/python -m alembic -c migrations/alembic.ini upgrade head
  ../.venv/bin/python -m db.history   # fails unless the chain is linear with one head
  ```

  The login needs `CREATE` on the database and `CREATEROLE` (or superuser). Nothing runs migrations
  automatically on deploy.
- **Verified TLS outside `local` (M2 B10).** For every database URL the effective `sslmode` (URL parameter, else
  `PGSSLMODE`) must be `verify-full`. The one exception: every target is this machine, that is, a Unix socket or a
  numeric loopback address. A host name, `localhost` included, counts as this machine only with its own loopback
  `hostaddr`. Where TLS is required, `gssencmode` (else `PGGSSENCMODE`) may only be unset or `disable`, and CARVIS
  connects with `disable`. Otherwise the API refuses to boot, and the migrations, `db.runtime_login`,
  `db.retention` and `brain.entries` refuse to connect; the error names the setting and the rule, never a value. These commands
  read `CARVIS_ENV` too, and unset means production.
- `verify-full` needs the root certificate of the server's CA: give its file in `sslrootcert` (or `PGSSLROOTCERT`);
  without one libpq refuses to connect. For example:
  `postgresql://…@db.example.com/postgres?sslmode=verify-full&sslrootcert=/etc/carvis/db-ca.crt`.
- Every response carries exactly one `X-Request-ID`: a caller's value if it is a single UUID
  (normalized to 32 lowercase hex), otherwise a new one.
- Real-PostgreSQL tests (`backend/tests/test_b1_migrations.py`) need a throwaway PostgreSQL 16+ server's
  superuser URL in `CARVIS_TEST_POSTGRES_URL`; they create and drop databases and cluster-wide roles,
  so never point it at a real server. Without it they skip (CI sets `CARVIS_REQUIRE_POSTGRES=1`, which
  makes them fail instead). For example:
  `docker run -d --rm -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=scratch postgres:16` and
  `CARVIS_TEST_POSTGRES_URL=postgresql://postgres:scratch@127.0.0.1:55432/postgres`.

## Loading evidence (M2 B7b-1)

- `CARVIS_LOADER_DATABASE_URL`: an operator's login, for `brain.entries` only. No server reads it, and a server's login
  must not be a member of `carvis_loader` (`db.runtime_login` and `/readyz` refuse one). Created once by the owner:
  `CREATE ROLE <login> LOGIN …; GRANT carvis_loader TO <login> WITH INHERIT FALSE, SET TRUE`. From `backend/`:

  ```bash
  ../.venv/bin/python -m brain.entries workspace sim.json --new --name Simulation --owner <user ID>   # writes the file
  ../.venv/bin/python -m brain.entries build brain/fixtures/sim-one.draft.json sim-one.json --scope <scope ID>
  ../.venv/bin/python -m brain.entries build brain/fixtures/sim-one-2.draft.json sim-one-2.json --scope <scope ID> --document sim-one.json
  CARVIS_LOADER_DATABASE_URL=postgresql://… ../.venv/bin/python -m brain.entries workspace sim.json   # creates it
  CARVIS_LOADER_DATABASE_URL=postgresql://… ../.venv/bin/python -m brain.entries load sim-one.json
  ```

  Keep the workspace and entry files: they hold the IDs, and running the last two commands again restores missing rows
  and changes nothing else. `build` and `--new` never overwrite a file. Only synthetic sources are accepted.

## Loading a fixture shop's jobs (M4-8c)

A fixture shop (synthetic, not a demonstration shop) gets its first fictional vehicles, jobs, observations and events
from `brain/fixtures/simmotors-shop.jobs.json`, with the same operator login (migration `0023_fixture_jobs`). Make the
shop with `workspace … --new --owner <manager> --member <technician>` as above, then from `backend/`:

```bash
CARVIS_LOADER_DATABASE_URL=postgresql://… ../.venv/bin/python -m brain.entries jobs brain/fixtures/simmotors-shop.jobs.json --workspace <workspace ID> --manager <owner or admin user ID> --technician <member user ID>
```

The manager creates every job and acknowledges; the technician is assigned, starts, observes and completes. The file
holds no IDs and no people: the row IDs come from the shop's ID and the file's names, so running it again restores
missing rows with the same IDs and changes nothing else. A real shop, a demonstration shop and a personal workspace are
refused, and so is a file that breaks a rule, with nothing written.

## Ingesting a document (M2 B7b-2)

`python -m brain.ingestion` turns an original into a draft for `brain.entries build`; it needs no database. From `backend/`:

```bash
../.venv/bin/python -m brain.ingestion register manual.pdf manual.source.json --media-type application/pdf \
  --document document.json --rights rights.json --vehicle vehicle.json        # first: before the original goes anywhere
../.venv/bin/python -m brain.ingestion parse manual.source.json manual.pdf manual.pages.json --parser transcript   # local
../.venv/bin/python -m brain.ingestion extract manual.source.json manual.pages.json manual.draft.json --label 1 --report report.txt
```

- `--parser llamaparse` sends the original to LlamaParse. It needs `LLAMA_CLOUD_API_KEY` in the environment (never in a
  file of the repository), a pinned `--parser-version` (never `latest`), and rights with both `allow_cloud_parse` and
  `allow_external_model`; otherwise it refuses before anything is sent. **No live LlamaParse run has been made or approved
  for the Brain path**: the adapter is tested only with a hand-written synthetic response
  (`backend/tests/fixtures/ingest/README.md`). The first live run needs the owner's approval.
- `transcript` reads an operator's exact Markdown transcription, each page after a line `<!-- page N -->`.
- Only synthetic sources can be registered until real rights bases exist (M3). Every output file is new; the commands
  print numbers and rules, never content.

## Deciding about evidence (M2 B7a-2, B7c)

- `CARVIS_OPERATOR_DATABASE_URL`: a reviewer's or publisher's own login (doc 04, "Deciding about evidence"), for
  `brain.updates` and the read-only coverage report `brain.coverage` (`python -m brain.coverage [--json]`, doc 07
  "Coverage manifest and audit report") only. No server reads it. It must be a direct connection or a session-mode
  pooler: the lock that lets one command write at a time belongs to the session.
- `CARVIS_BRAIN_REGISTER`: the absolute path of the register folder, which holds every entry file and update file that
  was ever sent, in order. Keep it on storage that is backed up apart from the database: after a restore it is what
  `replay` adds back. Never edit it by hand. A command that loads also needs `CARVIS_LOADER_DATABASE_URL`.

From `backend/` (the accepted protocol, doc 13, sections 6 and 7):

```bash
../.venv/bin/python -m brain.updates load sim-one.json            # instead of brain.entries load: registers the file
../.venv/bin/python -m brain.updates review                       # what waits for a decision
../.venv/bin/python -m brain.updates prepare decisions.json update.json
../.venv/bin/python -m brain.updates open                         # stops technical answers
../.venv/bin/python -m brain.updates apply update.json            # waits 30 s, prints CARVIS_BRAIN_PIN=…
../.venv/bin/python -m brain.updates finish --pin <head>          # once every running copy shows that pin
../.venv/bin/python -m brain.updates check                        # changes nothing; exit 1 names what differs
../.venv/bin/python -m brain.updates replay                       # after a restore or a command that died
../.venv/bin/python -m brain.updates recover given-up.json --pin-removed   # only when replay cannot
```

All operators use the register through one system account, because its files are readable by that account only.
`publish` needs a different login from the one that verified. One `recover` names every record, so it is limited to
about 30,000 records by the 4 MB size of an update.

## The Brain's switch (M2 B7f)

- `CARVIS_BRAIN_PIN`: the head that the app's answers expect (doc 13, section 1). **Unset or blank is off, the default:**
  every question of a synthetic workspace is then answered `brain_unavailable`. Otherwise it must be the 64 lowercase
  hexadecimal digits that `brain.updates pin` or `apply` shows; any other value refuses boot in every environment, so a
  mistyped pin never looks like a switch that is off. Removing it is the rollback: no technical answers, never an answer
  without the gate.
- The pin activates nothing live by itself: the Brain answers only on version 2 of `/vapi-tool`, which no setting enables
  before B5e. Setting it on any deployed environment is the B7f activation and needs the owner's explicit approval.
- The release gate's local runs (regression, protocol cases, adversarial questions, the safety oracle at scale, latency
  under synthetic load) are `scripts/b7f-acceptance.sh LOG_DIR`, on a disposable PostgreSQL container of their own.

## VIN decoding (M2 B3b)

- `CARVIS_VIN_DECODER`: `vpic` (default; NHTSA vPIC, owner-approved 2026-11-25) or `none` (decode answers 503
  `decoder_unavailable`, not retryable).
- `CARVIS_VPIC_BASE_URL`: default `https://vpic.nhtsa.dot.gov/api`. Outside `local` it must be exactly that URL, so
  VINs can only go to NHTSA; any other value refuses boot, as does an unknown `CARVIS_VIN_DECODER` value. In
  `local` it may point at a test server (`http(s)://`), but never with credentials, a port, a query or a fragment.
- The test suite pins `CARVIS_VIN_DECODER=none`, and an autouse guard fails any test that builds a decoder able to
  reach NHTSA.
- No credential is needed (vPIC is a free public API). The VIN is sent only to NHTSA and is never logged; responses
  are not stored.

## Vapi ingress version (M2 B5c)

- `CARVIS_VAPI_INGRESS`: `legacy` (default), the only value this build accepts. Any other value, `v2` included, refuses
  boot in every environment until the live validation (B5e). In `legacy`, `POST /v1/conversations/{id}/calls` and
  `POST /v1/calls/{id}/bind` answer 503; `/vapi-tool` is unchanged.
- `VAPI_WEBHOOK_SECRET_PREVIOUS` (optional, M2 B5d): a second secret that version 2 of `/vapi-tool` also accepts, for a
  rotation. `legacy` never reads it.

## Feedback comment (M2 B8b)

- `CARVIS_FEEDBACK_COMMENTS`: `off` (default) or `on`: whether `POST /v1/turns/{id}/feedback` accepts an optional
  `comment`. Any other value refuses boot outside `local` and means `off` in `local`. `GET /v1/me` reports it as
  `features.feedback_comment`, so the app can hide the field. While it is `off`, a valid comment is 422
  `feedback_comment_disabled` and nothing is stored.
- Turning it off does not remove comments already stored; the retention purge sets each one to NULL at 88 days
  ([09](../architecture/09-deployment-operations.md), "Retention").

## Voice sessions (VC-2, ADR-0013)

- `CARVIS_VOICE_SESSIONS`: `off` (default) or `on`: whether the voice-session routes exist
  (`POST /v1/conversations/{id}/voice-sessions`, `POST /v1/voice-sessions/{id}/utterances` and `/end`, and
  `POST /v1/turns/{id}/delivery` since VC-4a; see
  [05](../architecture/05-api-v1.md)). While it is `off` they answer 404. Any other value refuses boot outside `local`
  and means `off` in `local`. It contacts no provider: utterances are classified by the fixture intent model and
  technical ones run the typed-question transaction, so answers still need `CARVIS_BRAIN_PIN` and a synthetic
  workspace. Turning it off is the rollback ([16](../architecture/16-voice-migration.md) §6). Since VC-4a (migration
  `0024_voice_sessions`, which `on` needs) every routing audit event is stored in `carvis.audit_events` without text,
  so the audit no longer requires it `off` outside `local`; it stays `off` by default, and turning it on anywhere real
  remains the owner's decision (no provider, device or paid service is involved). Turning it off leaves the stored
  sessions to End and the retention purge, and the recorded warning states on their turns.
- `CARVIS_SPEECH_SIGNING_KEY`: a secret (VC-3, ADR-0013 M6). The Ed25519 private key that signs speech tickets, as the
  base64 (standard or URL alphabet, padding optional) of its 32-byte seed; generate one with
  `python -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"`. The public half and its key id go
  to the app in the voice-session start response (`speech_key`). A value that is not such a key refuses boot in every
  environment. Unset in `local` (and in tests): an ephemeral key is generated at boot, so tickets from an earlier
  process no longer verify. Unset outside `local`: boot is refused while `CARVIS_VOICE_SESSIONS` is `on`; while it is
  `off` nothing changes. A Release app trusts only the public key bundled in its `Info.plist`
  (`CarvisSpeechPublicKey`), so rotating the key needs an app build with the new public key. Never log or commit it.

## Account purge (M2 B8c)

- `CARVIS_IDENTITY_ADMIN_KEY`: optional, a secret. The identity provider's admin key, used only by the hourly account
  pass to delete the sign-in record of an account whose deletion date has passed. There is no URL setting: the address
  is derived from the verified issuer, `<CARVIS_AUTH_ISSUER>/admin/users/`, and only `DELETE` of one user is sent. It
  needs the issuer settings, one token of printable characters, and outside `local` an `https` issuer without
  credentials or query; an unusable value refuses boot outside `local` and is ignored in `local`. Unset outside `local`:
  each due account fails loudly (`account_purge_failed`, stage `identity_unconfigured`) and stays. Why this key and how
  its use is narrowed: [09](../architecture/09-deployment-operations.md), "Account purge".

## Runtime roles, runtime login and JWT verification (M2 B2a)

- Migration `0003_runtime_roles` adds `carvis_bootstrap` and `carvis_provisioner` (`NOLOGIN`), revokes
  `EXECUTE` on new functions from `PUBLIC` for `carvis_owner` and `carvis_provisioner` (global default
  privileges), and revokes everything on the CARVIS schemas and their objects (tables, sequences,
  routines and types) from `PUBLIC` and, where they exist, from `anon`, `authenticated` and
  `service_role`. CARVIS schemas must not define range types: PostgreSQL makes their constructor
  functions owned by the bootstrap superuser with `PUBLIC` `EXECUTE`, which the migration cannot
  revoke, so it refuses to proceed. It first rechecks the B1 roles and refuses to continue
  (changing nothing) if any has gained an attribute, membership, setting, owned object or privilege
  that 0002 did not give it. A non-superuser `CREATEROLE` migration login keeps PostgreSQL 16's
  automatic ADMIN-only membership in the roles it creates; that is migration-administrator authority,
  never a runtime privilege (doc 04, "Function ownership and migration membership").
- The deployment's runtime login holds no privileges of its own: it is a member of `carvis_app` and
  `carvis_bootstrap` with `INHERIT FALSE, SET TRUE` and of nothing else. The owner grants this once per
  database, at provisioning, with the migration login (never on deploy):

  ```bash
  CARVIS_MIGRATION_DATABASE_URL=postgresql://… ../.venv/bin/python -m db.runtime_login grant <login>
  CARVIS_MIGRATION_DATABASE_URL=postgresql://… ../.venv/bin/python -m db.runtime_login check <login>
  ```

  Both refuse an unsafe login (superuser, `BYPASSRLS`, `CREATEROLE`, `CREATEDB`, replication, owning
  any object or the database, holding any ACL or default ACL, role settings, other memberships or
  members) and name the failed conditions only. One member is accepted: the migration login, with the
  automatic ADMIN-only membership it has when it created the runtime login itself, as on Supabase (doc 04,
  "Roles"). The login's credential is created by the deployment and never enters the repository.
  A downgrade past 0003 drops the runtime roles and with them this membership: after any downgrade and
  re-upgrade, run `grant` again, then `check`.
- Migrations never grant a role to, or revoke it from, `CURRENT_USER`: Supabase's `supautils` crashes the
  server on that form. They name the migration login explicitly; `test_migrations_no_current_user_grant`
  enforces it.
- `/readyz` now reads the version table as `carvis_app` (`SET LOCAL ROLE`). Outside `local` it also
  runs the same runtime-login check on the connected login, so a superuser, `BYPASSRLS` or otherwise
  unsafe login, or one that may not switch to `carvis_app`, reports `database_misconfigured`. Runtime
  roles that do not exist yet report `migrations_pending`. The response shape and reason set are
  unchanged.
- `CARVIS_DATABASE_URL` must describe the connection explicitly: libpq service files (`service`,
  `servicefile`, `PGSERVICE`, `PGSERVICEFILE`) are refused, and the effective host, `hostaddr` and port
  counts (from the URL, else `PGHOST`/`PGHOSTADDR`/`PGPORT`) must follow libpq's rule: hosts and
  addresses match when both are given, and there is one port or one per target. A URL
  that breaks either rule is invalid: boot refused outside `local`, `database_misconfigured` in
  `local`.
- Issuer settings for JWT verification (ADR-0002), optional and transitional: `CARVIS_AUTH_ISSUER`,
  `CARVIS_AUTH_AUDIENCE`, `CARVIS_AUTH_JWKS_URL`. All unset means authentication is unconfigured; a
  partial set, or a JWKS URL that is not `https://`, refuses boot outside `local`. The verifier
  (`backend/auth/`) accepts only ES256/RS256 tokens of at most 1 hour with 30 s leeway and the
  Supabase `authenticated` role; B2c wires it to the `/v1` routes (below). Supabase
  compatibility (issuer URL, audience, JWKS path, claims) is untested; tests use a fake JWKS.
- The request-path async engine (`db.engine.create_async_app_engine`) bounds each new connection,
  name resolution included, by one 2-second deadline, and resolves names on its own small thread pool
  shared by concurrent pool fills. Nothing uses it yet (B2b).

## Identity tables and provisioning (M2 B2b-1)

- Migration `0004_identity` adds `carvis.users`, `carvis.workspaces` and `carvis.memberships`, each
  with row-level security enabled and forced. `carvis_app` and `carvis_worker` may only read them,
  and only the rows their transaction context (`app.user_id`, `app.workspace_ids`) allows; with no
  context they see nothing.
- `carvis.ensure_principal(issuer, subject, email)` is the only runtime path that creates identity
  rows. It is a `SECURITY DEFINER` function owned by `carvis_provisioner` and executable only by
  `carvis_bootstrap`. It finds or creates the user, their personal workspace and their owner
  membership, and returns `(user_id, status)`. It requires `READ COMMITTED`. The provisioner's policies
  confine each read and insert to the principal the `app.bootstrap_*` settings name at that
  statement. The function body sets those settings from its arguments and clears them on return, so
  confinement of a whole call to one principal rests on that (reviewed and tested) body, not on the
  policies alone.
- `db.catalog.violations()` is the reusable catalog check: forced RLS, role attributes, no `PUBLIC`
  or issuer grants, allow-listed definer routines, exact table privileges without grant options, and
  for the CARVIS runtime roles no ownership of any object (database and schemas included), no
  `CREATE` on the database or the CARVIS schemas and no grant options. The migration runs it
  as a post-condition, and later packages extend it.
- Downgrading `0004` refuses while any identity table has rows.
- `/v1` reads them from B2c, through the B2b-2 session context.

## Request session context (M2 B2b-2)

- `db.context` runs each request as two transactions on the runtime login. `provision()` runs a bootstrap
  transaction as `carvis_bootstrap` in READ COMMITTED and returns `(user_id, status)` from
  `ensure_principal`. `tenant_session()` then runs the unit of work as `carvis_app`, with `app.user_id` set and
  `app.workspace_ids` derived from the caller's memberships under row-level security before the first query; the
  workspace set is also on the session for the caller.
- An `after_begin` listener on the request session class installs the context and refuses any transaction that
  has none, before sending anything. A non-active user is refused before a tenant transaction starts. Savepoints
  keep the outer context. Only transaction-scoped settings are used, so nothing survives commit, rollback,
  cancellation or the connection's return to the pool.
- The listener sends only a fixed list of statements, with every type, function and table schema-qualified, so a
  connection's `search_path` cannot redirect them; tests compare the SQL the driver receives with that list.
- The `/v1` routes use it from B2c.

## Versioned API `/v1` (M2 B2c)

Contract: [`05-api-v1.md`](../architecture/05-api-v1.md); an endpoint freezes when the iOS
checks decode its shared fixtures. Implemented: `GET /v1/me`, `GET /v1/workspaces`.

- **Configuration.** `/v1` answers 503 `service_unavailable` until both the issuer settings
  (`CARVIS_AUTH_ISSUER`, `CARVIS_AUTH_AUDIENCE`, `CARVIS_AUTH_JWKS_URL`) and `CARVIS_DATABASE_URL` are set
  (ADR-0002 transitional rule); legacy routes are unaffected. Nothing connects at boot. Outside `local`,
  the first `/v1` request runs the runtime-login check (`python -m db.runtime_login check`'s conditions) and
  `/v1` stays at 503 while the login is unsafe or the runtime roles are missing.
- **Authentication.** Exactly one `Authorization: Bearer <JWT>` header. No bearer credential ⇒ 401 with
  `WWW-Authenticate: Bearer`; any unacceptable credential or a non-active user ⇒ 401 with
  `WWW-Authenticate: Bearer error="invalid_token"`. No usable issuer keys ⇒ 503 (a token naming a key
  the issuer does not publish is 401 while cached keys are usable).
- **Database.** Each request is one bootstrap transaction and one tenant transaction (B2b-2). From the
  login check on, a request has 5 s; a timeout, lock wait or any database error is 503.
- **Errors.** Every application-produced `/v1` error is `{"error": {"code", "message", "request_id",
  "retryable"}}`, with `request_id` equal to `X-Request-ID`; messages are fixed per code. Every `/v1`
  response carries `Cache-Control: no-store`, and `Connection: close` when it is sent before an announced
  request body was read to the end (A6). A response the ASGI server generates before the app runs
  (Uvicorn's plain-text 400) cannot carry the envelope or these headers. Legacy routes keep their shapes.
- **Logs.** Refusals are logged as `v1_request_refused` with a code and a reason code; unexpected errors as
  `v1_unhandled_error` with the exception type name. Tokens, emails, messages and input are never logged.
- **Contract snapshot.** `backend/tests/fixtures/openapi-v1.json` is the `/v1` OpenAPI contract; the test
  fails on any difference. After an intended, additive change, regenerate it with
  `CARVIS_UPDATE_OPENAPI_SNAPSHOT=1 .venv/bin/python -m pytest backend/tests/test_b2c_v1_api.py -k snapshot`.

## Cross-origin access for the manager web dashboard (M4-13)

`CARVIS_WEB_ORIGINS` lets the manager web dashboard ([`web/`](../../web/README.md)) call `/v1` from a browser. It is
a comma-separated list of exact origins and is **empty by default**: then no cross-origin header is ever added and a
browser preflight reaches the application as before (405), so the API is unchanged until it is set.

- **Form.** Each origin is `https://host[:port]`, exactly as a browser sends it (no path, query, fragment,
  credentials or trailing slash). Leave out a default port: a browser never sends `:443` for `https://` or `:80`
  for `http://`, so `https://host:443` could never match and refuses boot with its own message. `http://` is accepted only for a loopback host (`localhost`, `127.0.0.1`, `[::1]`)
  with `CARVIS_ENV=local`. A wildcard, `null` or anything else refuses boot in every environment: `main` reads the setting
  when it is imported, so `uvicorn main:app` exits before serving. The message names the setting, never the value. Example for local work: `CARVIS_WEB_ORIGINS=http://localhost:8787`.
- **Effect** (`backend/web_origins.py`, the outermost middleware):
  - only `/v1` paths; the legacy routes, `/healthz` and `/readyz` never answer cross-origin;
  - a request whose single `Origin` is listed gets `Access-Control-Allow-Origin: <that origin>`,
    `Access-Control-Expose-Headers: X-Request-ID, Idempotency-Replayed` and `Vary: Origin`; any other origin, a
    repeated `Origin` or none gets nothing added;
  - a listed origin's preflight is answered 204 with methods `GET, POST, PATCH, DELETE`, headers `Authorization,
    Content-Type, Idempotency-Key, X-Workspace-Id, X-Request-ID` and a 600 s max age;
  - never `Access-Control-Allow-Credentials` and never `*`: the dashboard sends a bearer token, never a cookie.
- **Authorization is unchanged.** CORS only lets a listed page read responses; every request still needs a valid
  bearer token, and the role checks and row-level security decide as for the iPhone app.
- **Tests:** `backend/tests/test_m4_13_web_origins.py`.
