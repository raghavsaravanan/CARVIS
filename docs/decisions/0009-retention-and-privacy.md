# 0009. Retention and privacy

- **Status:** accepted (owner: the four D-4 values on 2026-12-11, the other defaults on 2026-12-13 on condition of a safe ownership transfer; its definition below is proposed)
- **Date:** 2026-11-15
- **Resolves:** contract D-12
- **Supersedes:** none

## Context

Retention of history, transcripts, feedback and raw audio is undefined; traces may contain questions
and vehicle context (audit blocker 9, 10 [A]).

## Options considered

Keep everything; metadata only; time-boxed text then metadata.

## Decision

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

Implementation note (B8b, 2026-12-17): the same purge sets a feedback comment to NULL at 88 days (the category stays),
deletes stored webhook results after 14 days and Idempotency-Key rows after 24 hours (the contract's minimum; no
document names another). There is no `jobs` table, so "jobs after 30 days" has nothing to purge.

Implementation note (B8c, 2026-12-18): account deletion follows the owner's approval of 2026-12-18 (conditions 7–9).
A request starts 30 days (720 hours) of grace; restore is possible until the date. An hour after it, the API process
deletes Vapi's call records and the identity provider's sign-in record, then the user's rows in one transaction.
*Pseudonymized records* stay: the emptied user row (ID, status, dates; issuer and subject overwritten 24 hours after the
purge), the personal workspace's row, the memberships and the security log's references to the ID; none names the
person. A shop's vehicles and snapshots stay with the shop. *Backups* keep purged data until they expire: 14 days for
the nightly dump, 7 days for Supabase's daily backups. *The deletion credential* is a dedicated identity-provider secret
key used only by the deletion pass and narrowed in code, because hosted Supabase offers no narrower one (a database role
limited to `auth.users` is not possible there). Details: [09](../architecture/09-deployment-operations.md) "Account purge"
and "Privacy"; [03](../architecture/03-data-model.md) "Ownership and deletion". The shop rule of the design replaces the
proposed text of the owner note of 2026-12-13 below: no offer and acceptance, no closing of a shop; an owner names
another owner, and a returning member becomes owner only of a shop without another active owner.

Reconciliation
work is assigned in [`12-m2-roadmap.md`](../architecture/12-m2-roadmap.md) (B5, B8, B10).

## Owner note (2026-12-13)

The remaining defaults are accepted (a feedback's optional comment text keeps its own limit of 90 days, owner, 2026-12-12), with the condition: "define a safe ownership-transfer path for users who are the sole owner of a
workspace." Proposed definition, **not yet accepted**; the owner confirms it with B8's design:

1. The only owner of a shop workspace with other active members offers ownership to one of them. Only that member can accept, signed in,
   within 7 days. Acceptance changes both roles in one transaction and is audited. A shop never has no owner.
2. Until then account deletion is refused and says why. An operator or the server never picks a new owner.
3. If nobody accepts, the owner can close the shop instead, so nobody is kept from deleting an account. The members are told, and the owner can still hand
   it over to a member during the 30-day grace period. Otherwise the shop is purged with the account.
4. A shop without other active members is deleted with the account after a clear confirmation.
