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

Roadmap D-4, approved. The owner's words:

> Approve the proposed retention policy:
> - transcript text retained for 90 days, then metadata only;
> - no raw audio storage;
> - audit logs retained for one year;
> - deletion grace period of 30 days.
>
> Ensure external processor retention settings, privacy disclosures and deletion behavior are reconciled with this
> policy. Record D-4 as a B5 dependency.

Implementation note (B8a, 2026-12-13): turn text is cleared at 88 days, by the API process itself. The audit events' year is
not enforced yet; the rest of B8 does it before the first event is a year old.

Recorder's note (scope): only those four values are accepted; every other default in this record remains proposed. Reconciliation
work is assigned in [`12-m2-roadmap.md`](../architecture/12-m2-roadmap.md) (B5, B8, B10).
