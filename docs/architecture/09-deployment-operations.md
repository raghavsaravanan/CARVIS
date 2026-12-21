# 09 — Deployment, operations, privacy and recovery

Sized for one initial tester; shaped so that growth means resizing and adding replicas, not
redesign. Prices and plan limits below are **order-of-magnitude [W]** from vendor documentation and
third-party summaries; verify on the vendors' pricing pages before ADR-0008 is accepted.

## Vendor facts used [W]

- Supabase Free: no automatic backups or PITR, projects pause after about a week of inactivity, two
  active projects ⇒ unsuitable for production. Pro: daily backups with 7-day retention; PITR is a
  paid add-on (listed around $100/month per 7 days of retention, outside the spend cap) and replaces
  daily backups when enabled; paid projects are not paused.
- Render Free web services sleep after about 15 minutes idle (about a minute to wake) ⇒ unusable for
  voice, and today's `render.yaml` uses `plan: free`. Starter is about $7/month with 512 MB RAM;
  background workers start at Starter; a workspace plan fee may apply.
- Memory [V + ?]: the API loads fastembed `TextEmbedding` at startup (`backend/main.py:1105`).
  512 MB may be insufficient; budget a 2 GB instance for production until measured (gate G13).

## Environments

| Env | Compute | Database | Qdrant (prototype's path, until B7f) | Vapi |
| --- | --- | --- | --- | --- |
| local | docker-compose PostgreSQL and Qdrant | local | local | mocks |
| staging | Render paid instance (not Free) | Supabase project (Free tolerated: pause and no backups) or Pro | separate collection or cluster | separate assistant and credential |
| production | Render 2 GB instance, one replica, `/readyz` health check | Supabase **Pro** | Qdrant Cloud, separate from staging | production assistant and credential |

Estimated monthly cost before Vapi/LLM usage: about $70–150 (production compute ≈ $25–32,
Supabase Pro ≈ $25 plus compute if needed, Qdrant ≈ $0–30, staging ≈ $7–25). PITR would add about $100.

## Build and configuration

One container image built once and promoted staging → production. `uv` lockfile, pinned Python 3.12,
runtime and dev dependencies split (pytest out of runtime). A typed `Settings` object validates every
required variable per environment at startup; staging and production refuse to boot without the Vapi
credential. Secrets live in Render environment groups; nothing in the repository (the CI scan stays).
`scripts/doctor.sh` performs a preflight (versions, variables present, database and Qdrant reachable).

**Database TLS (B10).** Outside local the API, the migrations, `db.runtime_login`, `db.retention` and `brain.entries` connect to
another machine only with `sslmode=verify-full`, so the certificate and the host name are checked, and without GSS
encryption. Only a Unix socket or a numeric loopback address is exempt. Settings and the root certificate:
[`configuration.md`](../backend/configuration.md#postgresql-foundation-health-and-request-ids-m2-b1).

## Backups and recovery

- Supabase daily backups (RPO up to 24 h) **plus** a nightly independent `pg_dump` (encrypted, stored
  in a separate account or bucket, 14-day retention, owner, 2026-12-13) to remove single-vendor dependence.
- PITR add-on: off for the initial pilot (owner D-5, approved in principle 2026-12-11, subject to documented
  recovery objectives and successful restore validation): history and feedback are low-loss data,
  and Brain updates that a restore loses are applied again from the operators' register ([13](13-evidence-protocol.md) §7).
- Mandatory before the pilot: a timed restore into staging (gate G4) and the Brain restore drill
  (gate G14).
- The register ([13](13-evidence-protocol.md) §1: every update and entry file): private, backed up, outside the database
  and outside Git. If it is lost together with a restore that lost updates, technical answers stay off.
- Qdrant: weekly snapshot while the prototype's path serves from it (until B7f). No V1 answer needs it.
- Targets for the pilot (owner, 2026-12-13): RPO ≤ 24 h (≤ minutes only if PITR is approved), RTO ≤ 2 h.
- **Deleted data in backups** (owner, 2026-12-18, condition 9). Purged accounts, cleared text and deleted rows persist
  in backups until those expire: at most 14 days in the nightly dump and 7 days in Supabase's daily backups (Pro). After
  a restore, accounts that were due are due again and the next pass purges them without help (the providers answer "not
  found", which counts as done); a deletion **requested** after the restored backup is lost, which the restore runbook
  (B10) must say, so the user can be asked to request it again.

## Observability

Structured JSON logs with `request_id`, `call_id`, generation; counters and histograms for ask
latency, refusal reasons, webhook 401 and duplicates, bind failures, technical answers off
(no pin, or the newest head is not the pin); a hosted uptime check on `/readyz`; an error tracker (vendor to confirm); alerts to one
channel. Transcripts, tokens and secrets are never logged (CI log-capture test). OpenTelemetry is
deferred.

## Abuse controls and degradation

Per-user and per-IP rate limits on `/v1`, strict limits on the operator route `/upload`; body caps (8 MiB images,
50 MiB PDFs with `%PDF-` magic check); bounded in-process maps. Qdrant down ⇒ explicit "cannot verify
right now" refusal on the prototype's path (until B7f), no effect on V1 answers; PostgreSQL down ⇒ 503 retryable and technical refusal; Vapi errors ⇒ the existing
tool error shape; no pin, another head than the pin or an open update window ⇒ `brain_unavailable`.

## Retention

The API process clears expired data itself (B8a; B8b added the last three kinds): turn text and feedback comments at 88
days, stored webhook results after 14 days and Idempotency-Key rows after 24 hours; VC-4a adds a turn's
`resolved_question` (with the other turn text) and `voice_sessions` rows 23 hours after their last utterance. One pass when it starts and one every hour,
whenever `CARVIS_DATABASE_URL` is valid. There is no worker or scheduler. A pass runs `carvis.purge_expired()` in
committed batches (at most 1000 rows of each kind) until one returns 0. It never delays or stops the start of the server. (B5e adds the v2 mode, and
with it the rule that a v2 server does not start before its first pass has succeeded.)

- **What is seen.** Each batch adds a `retention_purge` audit event, so each complete pass adds one with a count of 0.
  The alert (B10) fires when there is no such event for three hours; a pass that hangs or fails fires it too. It is the
  hourly staging cron job's `retention-check.sh` ([staging runbook](../backend/staging-runbook.md)). The log
  entry `retention_purge` has `outcome` `complete` (with the number of rows cleared or deleted), `failed` (with the error's type) or
  `not_shipped` (the database is older than `0013_retention`). Neither has content.
- **By hand.** `python -m db.retention` runs one pass with the same code and needs only `CARVIS_DATABASE_URL` and the server's
  `CARVIS_ENV` (unset means production). It prints the number of rows cleared, or ends with a non-zero exit code.
- **Limits.** Text and comments go at 88 days, so a server may be down, or its passes may fail, for up to two days
  before the 90 days of D-4 are passed. A server that is switched off for longer clears nothing: run the command. Backups keep cleared
  text until they expire themselves (B10).

## Account purge

After each retention pass the API process runs the account pass (B8c, `db/accounts.py`), with its own log entry and
outcome; a failure of one never stops the other.

1. `carvis.forget_identities()`: issuer and subject of accounts purged more than 24 hours ago are overwritten.
2. For each account that is due (deletion date more than an hour past), in ID order, once: Vapi deletes its record of each
   of the account's calls (`DELETE https://api.vapi.ai/call/<id>`); the identity provider deletes the sign-in record
   (`DELETE <issuer>/admin/users/<subject>`); then `carvis.purge_account()` deletes our rows in one transaction. Our rows go
   **last**, because they hold the only IDs the providers know. A 2xx, or a 404 whose body is the provider's own "not
   found" (`error_code: user_not_found`; Vapi: `statusCode: 404`), counts as gone; a bare 404, a refusal, a timeout (10 s)
   or an error fails that account, which stays for the next pass, and the pass goes on with the next. No database
   connection is held while a provider is asked; each database step is its own short transaction; a pass stops after 30
   minutes. Two servers: `FOR UPDATE` lets one purge and the other return false. The provider answer shapes are
   assumptions until live validation (identity: B10; Vapi: B5e) **[?]**; wrong means a failed account, never a false
   "deleted".
3. Without an identity key a due account fails loudly and stays, except in `local`, where that step is skipped. Without a
   Vapi client an account with a Vapi call fails likewise.

- **What is seen.** Log entry `account_purge` with `outcome` `complete` (with `rows`, the accounts purged), `failed` or
  `not_shipped` (the database is older than `0019_account_deletion`); `account_purge_failed` per account with `stage`
  (`vapi`, `identity`, `identity_subject`, `identity_unconfigured`, `purge`); `identity_key_refused` and
  `vapi_key_refused` when a provider answers 401 or 403. No user ID, e-mail or subject is logged. **Not yet alerted:**
  the hourly retention alert reads audit events, and this pass writes none; an alert on outcome `failed` in three
  passes (the design's) is open for B10, until then an operator reads the log.
- **By hand.** `python -m db.accounts` runs one pass with the server's settings (`CARVIS_DATABASE_URL`, `CARVIS_ENV`, the
  issuer settings and `CARVIS_IDENTITY_ADMIN_KEY`), without Vapi, so an account with a Vapi call fails there. It prints the
  counts and exits non-zero if an account failed.
- **The deletion credential (owner, 2026-12-18, condition 8: the narrowest available privileges).** A database role
  limited to the provider's `auth.users` rows would be narrowest, but on hosted Supabase it cannot exist: a grant on the
  `auth` schema to a custom role "has no effect", the `postgres` role holds usage on it without the grant option and is
  not a superuser, and Supabase directs deletion to `auth.admin.deleteUser()`
  ([Supabase KB](https://supabase.com/kb/troubleshooting/permission-errors-when-granting-custom-roles-access-to-the-auth-schema)).
  A function owned by `postgres` in our schema was rejected: it breaks the definer-owner model ("Function ownership"
  in [04](04-identity-tenancy-rls.md)), is unsupported and cannot be verified in CI. Supabase's secret keys cannot be
  scoped (each acts as `service_role`, full access); its guidance is a separate secret key per backend component
  ([API keys](https://supabase.com/docs/guides/api/api-keys)). So CARVIS uses **a dedicated secret key for this pass
  only** (`CARVIS_IDENTITY_ADMIN_KEY`, a Render secret, never in the app), and narrows its use in code: only `DELETE` of
  `<issuer>/admin/users/<subject>`, with the address derived from the verified issuer (`https` outside local); only for
  an account that `account_due` returned, whose issuer equals the configured one and whose subject is a UUID; the key is
  held only by the eraser, sent with `trust_env=False` and without following redirects, and never logged. A legacy JWT
  service key goes in `apikey` and `Authorization`; a newer `sb_secret_` key only in `apikey` **[?]** until B10. The key
  can still read and delete every sign-in record; rotate it as the other secrets and revoke it if the server is
  compromised.

## Export

`GET /v1/me/export` (B8d) writes the document to an unnamed temporary file, so the server's temporary directory needs room for
the largest compressed export; the file is gone when the answer is sent or the process ends. While a document is built, for at most
5 minutes, it holds one of the API's database connections; it holds none while it is sent. The log entry `account_export` has the
size and the time. A failure is `v1_request_refused` with reason `export_failed`; `export_busy` means that another export was running.

## Privacy

No raw audio stored by CARVIS; Vapi recording and transcript settings reviewed and set to the minimum
the retention decision allows; PII minimization; export and deletion endpoints; data-processing
agreements with the identity, database, Vapi and LLM vendors (owner action); no real customer data,
manuals or transcripts in the repository.

**Pseudonymized records** (owner, 2026-12-18, condition 9; B8c). After an account's purge these stay, holding random
identifiers (UUIDs), dates and roles, and nothing that names the person: the emptied `users` row (status `deleted`,
`created_at`, `updated_at`; the sign-in issuer and subject are overwritten 24 hours after the purge), the personal
workspace's row (named `Personal`), the memberships, and the security log (`audit_events`, one year, no content), which
names the account only by its ID. They are kept because the security log and other members' records refer to them and
cannot be rewritten. A shop's vehicles and snapshots stay with the shop, also those the person confirmed. The full list
per column: [03](03-data-model.md) "Ownership and deletion" and `backend/tests/test_b8c_register.py`.

**Disclosure text for the app** (shown by M4 before `DELETE /v1/me` and in the privacy notice):

> CARVIS stores your profile (e-mail and name), your vehicles, and your conversations: the questions you ask and the
> answers you get, for at most 90 days, then only their date and outcome. Feedback comments are kept for at most 90 days.
> No audio is recorded. A security log without content is kept for one year.
>
> When you delete your account you have 30 days to change your mind by signing in and choosing Restore. After that
> your data is removed here, at the sign-in service and at the voice service. Your sign-in identifier is removed one day
> later. A few records with random numbers and dates stay (your former account, your personal workspace and your
> memberships), which no longer lead to you. Backups keep deleted data for up to 14 more days. Vehicles of a shop stay
> with the shop. If you are the only owner of a shop where others work, name another owner first.
>
> We use these services: Supabase (sign-in and database), Vapi and the speech and language services behind it (voice),
> and Render (hosting).

## Known limitations (documented, accepted for V1)

Single instance ⇒ brief downtime on deploy; camera long-poll requests are process-local and drop on
deploy; no HA or multi-region; Supabase maintenance windows [?]; provider timeouts degrade to refusals.

## Runbooks to write in M2 (PR B10)

Written for staging: nightly encrypted dump, restore from it without superuser rights (including the `xid8` stamps),
retention alert ([staging runbook](../backend/staging-runbook.md)). Still to write, and for the dump restore the
Brain steps and the user re-link after it:

Webhook credential, operator token and operator database login rotation; an update window; restore from Supabase backup and
from the nightly dump (the Brain pin is removed first, then [13](13-evidence-protocol.md) §7: `check`, `replay`, `recover`);
failover (restart the API before the next window); loss of the register; withdrawal of safety-critical evidence as an
incident (tried out before real technician use, ADR-0011); Qdrant outage and alias rollback (until B7f);
account-deletion failure (`account_purge` outcome `failed`, alert open for B10: read the `stage`, fix the provider or key, rerun `python -m db.accounts`);
incident communication to the pilot tester.
