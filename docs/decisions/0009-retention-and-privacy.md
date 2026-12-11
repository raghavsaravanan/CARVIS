# 0009. Retention and privacy

- **Status:** accepted for the roadmap D-4 retention values only (owner, 2026-12-11); the record's other defaults remain proposed
- **Date:** 2026-11-15
- **Resolves:** contract D-12
- **Supersedes:** none

## Context

Retention of history, transcripts, feedback and raw audio is undefined; traces may contain questions
and vehicle context (audit blocker 9, 10 [A]).

## Options considered

Keep everything; metadata only; time-boxed text then metadata.

## Decision (proposed defaults)

No raw audio stored by CARVIS; Vapi recording/transcript storage set to the minimum. Turn text kept
90 days, then nulled while metadata and outcome remain. Feedback kept until the user deletes it or the
account. Audit events kept one year, anonymized on account deletion. Account deletion: soft-delete,
30-day grace, then purge of the personal workspace; shop workspaces transferred or refused. Export
endpoint returns the user's data. Webhook dedupe rows purged after 14 days, jobs after 30.
Transcripts, tokens and secrets are never written to logs.

## Consequences

Scheduled retention jobs, an export endpoint, data-processing agreements with vendors (owner action).
Rollback: lengthen retention by configuration; shortening requires a purge run.

## Verification

Deletion and export verified in staging (G8); log-capture test; retention job tests against seeded
data.

## Owner note (2026-12-11)

Roadmap D-4, owner's words: "Approved: transcript text retained for 90 days, then metadata only; no
raw audio storage; audit logs retained for one year; deletion grace period of 30 days. Ensure external
processor retention settings, privacy disclosures and deletion behavior are reconciled with this
policy. Record D-4 as a B5 dependency."

Accepted (D-4 only): transcript text kept 90 days, then metadata only; no raw audio stored; audit
events kept one year; account deletion grace of 30 days. Still proposed (not decided by the owner):
feedback kept until the user deletes it or the account, audit anonymization on account deletion,
shop-workspace transfer or refusal, the export endpoint, webhook dedupe rows purged after 14 days and
jobs after 30.

Reconciliation checklist (this note changes no provider setting; each item lands with its package):

- [ ] **B5:** Vapi recording off (no raw audio), transcript and call-log storage at the minimum or
  Zero-Data-Retention, and Vapi's retention of call records (and of its transcriber, model and voice
  sub-processors) compared with the 90-day limit; observed under gate G-V4 in the D-9 staging call.
- [ ] **B5:** turn text stored only in `turns`, never in logs, and nulled after 90 days while
  metadata and outcome remain.
- [ ] **B10:** Supabase backup and log retention, the nightly dump's retention (ADR-0008) and the
  error tracker's retention and scrubbing (no transcripts) set and documented against this policy.
- [ ] **B8:** deletion behaviour: soft delete, 30-day grace, purge, audit anonymization and one-year
  audit expiry, plus deletion or expiry of provider-side call records; verified in staging (G8).
- [ ] **B8:** privacy disclosure text stating these periods, the processors involved and how long
  purged data persists in backups, ready for the iOS surface (M4) before field use.
