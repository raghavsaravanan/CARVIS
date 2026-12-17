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
days, stored webhook results after 14 days and Idempotency-Key rows after 24 hours. One pass when it starts and one every hour,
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
account-deletion failure; incident communication to the pilot tester.
