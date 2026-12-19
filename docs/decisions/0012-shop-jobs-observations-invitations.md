# 0012. Shop jobs, observations and invitations

- **Status:** proposed
- **Date:** 2026-12-19
- **Resolves:** V1 contract D-06 and D-07 as revised by the owner on 2026-12-19 (contract revision 1.8); roadmap
  [15](../architecture/15-m4-m5-roadmap.md) package M4-8
- **Supersedes:** none

## Context

The approved design adds a job workflow to V1. A technician starts a job on a confirmed vehicle, records
observations and completes it. A manager reviews the observations, invites technicians and creates a shop.

Today:
- shops are created only by `carvis_loader` (synthetic) or by an operator;
- no runtime role inserts, updates or deletes a membership;
- a manager can list members and promote an owner (B8c).

Constraints that stay:
- authority comes from the verified principal and membership (ADR-0002, ADR-0003);
- RLS is the second layer;
- synthetic and real never meet (D-20);
- a manager never reads a technician's conversations;
- no AI output becomes a job record without the technician's action;
- no external write is claimed unless it happened.

## Options considered

1. **Jobs inside conversations** (a conversation title or tag). This needs no new table, but a job outlives a call,
   has its own assignee and status, and must be visible to a manager who may not see conversations. Rejected.
2. **A synchronized copy of an external shop system.** There is no authorized provider (Tekmetric is
   approval-gated), and it would add a connector framework. Rejected for V1.
3. **Three small CARVIS-owned tables plus invitations, all workspace-scoped, under the existing RLS pattern.**
   Chosen.

## Decision

**Tables** (all with `workspace_id`; shop workspaces only; RLS by membership, as for vehicles):

- **`jobs`**:
  - `id`, `workspace_id`, `vehicle_id`, `vehicle_snapshot_id` (NULL until started; must be a snapshot of that vehicle
    in that workspace);
  - `title` (1–120 characters), `reference` (an optional repair-order number, at most 40 characters), `assignee_user_id`
    (nullable; an active member);
  - `status` (`scheduled`, `in_progress`, `completed`, `cancelled`), `created_by`, `created_at`, `started_at`,
    `completed_at`, `version`;
  - `external_sync` (`none` or `simulated`; `simulated` only in a synthetic workspace, enforced by a check against the
    workspace marker).
- **`job_events`**: an append-only activity log:
  - `job_id`, `kind` (`created`, `assigned`, `started`, `observation_sent`, `observation_acknowledged`, `completed`,
    `reopened`, `cancelled`), `actor_user_id`, `at`, `observation_id?`;
  - no free text.
- **`observations`**:
  - `job_id`, `author_user_id`, `text` (1–500 characters, typed or edited by the technician), `created_at`;
  - `acknowledged_by`, `acknowledged_at`;
  - an acknowledgment never authorizes work; the API has no field for that.
- **`invitations`**:
  - `workspace_id`, `role` (`member` only in V1), `token_hash` (SHA-256 of a 32-byte random token; the token is shown
    once), `created_by`, `created_at`, `expires_at` (7 days), `revoked_at`, `accepted_by`, `accepted_at`.

**Who may do what** (server checks; RLS mirrors them):

| Action | Technician (`member`) | Manager (`owner`, `admin`) |
| --- | --- | --- |
| Read jobs | Assigned to them | All in the shop |
| Create, assign, cancel a job | No | Yes |
| Start a job | Their own, with a snapshot they confirmed for that vehicle | Their own |
| Send an observation | On their in-progress job | Their own in-progress job |
| Acknowledge an observation | No | Yes |
| Complete or reopen a job | Their own, with explicit confirmation | Yes |
| Read conversations of others | No | No |
| Create, list or revoke an invitation | No | Yes |
| Accept an invitation | Any authenticated active user, once | Same |
| Create a shop | Any active user, at most 3 shops created per user | Same |

**Privileged writes.** Two `SECURITY DEFINER` functions, under the existing function-privilege rules (pinned
`search_path`, allow-listed ACL to `carvis_app`, catalog check):
- `create_shop(name)` makes a real (`synthetic = false`) shop with the caller as owner;
- `accept_invitation(token_hash)` adds the caller as `member` in one transaction:
  - it locks the invitation and refuses an expired, revoked or used one, or a caller who is already a member;
  - it does this under the existing `memberships_active_owner` trigger.

Synthetic shops, their memberships, jobs and fixtures still come only from `carvis_loader`. Invitations never apply
to a synthetic shop: creating one and `accept_invitation` both refuse it.

**Retention.** Job, event and observation rows are shop work records.
- They stay with the shop, and leave with it.
- When an account is purged (ADR-0009), its `author_user_id`, `actor_user_id` and `assignee_user_id` point to the
  emptied user row, as memberships do.
- **Open for the owner:** whether observation text is kept for the shop's lifetime (proposed) or 1 year.

**Explicitly not chosen:**
- conversation-to-job links visible to managers;
- shared transcripts;
- push notifications (APNs needs the paid Apple account);
- external writes;
- roles beyond `owner`, `admin`, `member`;
- invitations by email delivery (the manager shares the link).

## Consequences

- **API, additive under `/v1`:**
  - `POST /v1/workspaces`;
  - `GET/POST /v1/workspaces/{id}/jobs`;
  - `GET/PATCH /v1/jobs/{id}` (assign, cancel), `POST /v1/jobs/{id}/start`, `/complete`, `/reopen`;
  - `GET/POST /v1/jobs/{id}/observations`, `POST /v1/observations/{id}/acknowledge`;
  - `GET /v1/vehicles/{id}/jobs` (service history);
  - `GET/POST /v1/workspaces/{id}/invitations`, `DELETE /v1/invitations/{id}`, `POST /v1/invitations/accept`;
  - `GET /v1/workspaces/{id}/integrations`.
- **Writes:** `Idempotency-Key` on creates; `version` on job changes.
- **Membership removal** is still not introduced (the E-12 obligation stays open for the package that adds it).
- **Rollback:** the migration's downgrade drops the four tables and two functions; no existing table changes, so a
  revert loses only job data.

## Verification

All on real PostgreSQL, in the class B tests:
- authorization negatives for each row of the table above, across two shops and a personal workspace;
- a technician cannot read an unassigned job, and a manager cannot read a conversation;
- start refuses a stale or foreign snapshot;
- `external_sync = 'simulated'` is refused in a real workspace;
- `accept_invitation` refuses expired, revoked, reused and synthetic-shop tokens, and is safe under two concurrent
  accepts;
- `create_shop` limit;
- the catalog check over the new functions;
- migration up, down and up;
- a mutation check on every new guard.
