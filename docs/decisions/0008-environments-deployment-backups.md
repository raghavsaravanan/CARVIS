# 0008. Environments, deployment, backups and cost

- **Status:** proposed (approved in principle by the owner, 2026-12-11; roadmap D-5 and D-7; prices and plan limits to be re-verified; owner note below)
- **Date:** 2026-11-15
- **Resolves:** PRD §15.2 engineering gates; contract §10 device/deployment
- **Supersedes:** none

## Context

`render.yaml` uses the Free plan (cold starts) and there is one `/health` check, no staging, no
backup or restore procedure. Sized for one initial tester.

## Options considered

Render versus alternative hosts; Supabase Free versus Pro; PITR add-on versus daily backups plus an
independent dump; one environment versus staging plus production.

## Decision

Local, staging and production environments. One container image built once and promoted. Render paid
instance (2 GB for production until measured); Supabase Pro for production; nightly independent
encrypted `pg_dump` in a separate account with 14-day retention (owner, 2026-12-13); PITR off unless the owner approves
(D-5). Typed settings, boot refusal for missing credentials, `/healthz` and `/readyz`, structured
logs, a few counters, hosted uptime check, error tracker. Estimated $70–150/month before provider
usage. Details: [`../architecture/09-deployment-operations.md`](../architecture/09-deployment-operations.md).

## Consequences

Single-instance deploys cause brief downtime; no HA by design. Changing hosts affects configuration,
not architecture. Rollback: redeploy the previous image; database rollback follows the
expand/contract rules in ADR-0001.

## Verification

Gates G3–G7 and G13: staging live-call, timed restore, migration rollback, secret rotation, synthetic
alert, load-measured sizing.

## Owner note (2026-12-11)

Roadmap D-5, approved in principle. The owner's words: "Provider daily backups plus nightly encrypted external
dumps. No PITR for the initial pilot, subject to documented recovery objectives and successful restore
validation."

Roadmap D-7, approved in principle. The owner's words: "Proceed with deployment planning using the proposed
$70–150/month operating budget. Verify actual provider pricing and variable costs. No purchases or provisioning
without explicit authorization."

Owner, 2026-12-13: RPO 24 hours, RTO 2 hours and 14-day external backups accepted, subject to successful restore validation; staging
approved within $40 a month after the owner has seen the exact steps and prices.

Recorder's note: the record stays proposed until those conditions are met and the owner accepts it.
