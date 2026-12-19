# 0012. Shop work orders (jobs), observations and invitations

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

**Name.** The table is `work_orders`, not `jobs`: `carvis.jobs` is reserved for the background job queue, which
ADR-0009 purges 30 days after completion ([03](../architecture/03-data-model.md)). The API and the app say "job".

**Tables.** All are workspace-scoped and use the existing RLS pattern, by membership, as for vehicles.

- **`work_orders`**:
  - `id`, `workspace_id`, `vehicle_id`, `vehicle_snapshot_id` (NULL until started);
  - `title` (1–120 characters), `reference` (an optional repair-order number, at most 40 characters);
  - `assignee_user_id` (nullable; an active member);
  - `status` (`scheduled`, `in_progress`, `completed`, `cancelled`), `created_by`, `created_at`, `started_at`,
    `completed_at`, `version`.
- **`work_order_events`**: an append-only activity log:
  - `workspace_id`, `work_order_id`, `kind` (`created`, `assigned`, `started`, `observation_sent`,
    `observation_acknowledged`, `completed`, `reopened`, `cancelled`), `actor_user_id`, `at`, `observation_id?`;
  - no free text.
- **`observations`**:
  - `workspace_id`, `work_order_id`, `author_user_id`, `text` (1–500 characters, typed or edited by the technician),
    `created_at`;
  - `acknowledged_by`, `acknowledged_at`;
  - the technician sends each one explicitly. The path takes no conversation or turn ID.
  - An acknowledgment never authorizes work; the API has no field for that.
- **`invitations`**:
  - `workspace_id`, `role` (`member` only in V1), `token_hash` (the server's SHA-256 of a 32-byte random token; the
    token is returned once and never stored);
  - `created_by`, `created_at`, `expires_at` (7 days), `revoked_at`, `accepted_by`, `accepted_at`;
  - `carvis_app` has no SELECT on `token_hash`.

**Database guarantees:**
- composite foreign keys `(workspace_id, vehicle_id)` and `(workspace_id, vehicle_snapshot_id)` to their tables, and
  `(workspace_id, work_order_id)` from events and observations;
- a trigger that refuses a personal workspace and a snapshot of another vehicle. A personal-workspace reference would
  otherwise block `purge_account` (RESTRICT keys);
- an invitation to a personal workspace is refused when it is created.

**Simulated, not stored.** A work order in a synthetic workspace is simulated. The read says so, from
`workspaces.synthetic`. No column claims a sync, and V1 makes no external write.

**Who may do what** (server checks; RLS mirrors them):

| Action | Technician (`member`) | Manager (`owner`, `admin`) |
| --- | --- | --- |
| Read work orders | Assigned to them | All in the shop |
| Create, assign, cancel | No | Yes |
| Start | Their own, with a snapshot of that vehicle | Their own |
| Send an observation | On their in-progress work order | Same |
| Acknowledge an observation | No | Yes |
| Complete or reopen | Their own, with explicit confirmation | Yes |
| Read conversations of others | No | No |
| Create, list or revoke an invitation | No | Yes |
| Accept an invitation | Any authenticated active user, once | Same |
| Create a shop | Any active user (rate-limited like conversation starts) | Same |

**Synthetic shops.** These come only from `carvis_loader`: the shop, its memberships, and its first fictional
vehicles and work orders. Inside one, `carvis_app` may do every work-order action in the table above. Its vehicles
are fictional by the existing D-20 constraints. Invitations never apply to a synthetic shop: creating one and
`accept_invitation` both refuse it.

**Privileged writes.** Two `SECURITY DEFINER` functions, under the existing function-privilege rules (pinned
`search_path`, allow-listed ACL to `carvis_app`, catalog check). Neither takes a user argument; the caller comes from
the request context.
- `create_shop(name)` makes a real (`synthetic = false`) shop with the caller as owner. It adds the new ID to the
  transaction's `app.workspace_ids`, as `request_account_deletion` does, so the deferred `shop_owner_presence`
  check can see the shop at commit on PostgreSQL 17.
- `accept_invitation(token)` hashes the token itself and adds the caller as `member` in one transaction:
  - it locks the invitation, then the shop;
  - it refuses an expired, revoked or used invitation, or a caller who is already a member;
  - the existing `memberships_active_owner` trigger still applies.
- The definer's owner role gets only the SELECT policies those triggers need, listed in `db/catalog.py`.

**Idempotency.** Creates take an `Idempotency-Key`, except invitation creation: a replay would store the token in
`idempotency_keys.response`.

**Retention and deletion** (ADR-0009, B8c):
- Work orders and their events are shop work records. They stay with the shop and leave with it.
- When an account is purged, its user references point to the emptied user row, as memberships do.
- A work order assigned to a member whose account is deleting stays assigned; at the purge it becomes unassigned.
- Observation text follows feedback: it is removed when its author's account is purged. The row and its events stay.
  Keeping the text for the shop's lifetime instead is an open owner choice.

**Explicitly not chosen:**
- conversation-to-job links visible to managers;
- shared transcripts;
- push notifications (APNs needs the paid Apple account);
- external writes and sync status;
- roles beyond `owner`, `admin`, `member`;
- invitations by email delivery (the manager shares the link);
- membership removal (the E-12 obligation stays open for the package that adds it).

## Consequences

- **API, additive under `/v1`:**
  - `POST /v1/workspaces`;
  - `GET/POST /v1/workspaces/{id}/jobs`;
  - `GET/PATCH /v1/jobs/{id}` (assign, cancel), `POST /v1/jobs/{id}/start`, `/complete`, `/reopen`;
  - `GET/POST /v1/jobs/{id}/observations`, `POST /v1/observations/{id}/acknowledge`;
  - `GET /v1/vehicles/{id}/jobs` (service history);
  - `GET/POST /v1/workspaces/{id}/invitations`, `DELETE /v1/invitations/{id}`, `POST /v1/invitations/accept`;
  - `GET /v1/workspaces/{id}/integrations`.
- **Writes:** `version` on work-order changes.
- **Documents to update with the implementation:**
  - 03: the field dictionary and "Ownership and deletion";
  - 04: Authorization rule 4 and "Retention purge", which say no runtime role creates a shop;
  - 05: the endpoints.
- **Rollback:** the migration's downgrade drops the four tables and two functions. No existing table changes, so a
  revert loses only work-order data.

## Verification

All on real PostgreSQL, in the class B tests:
- authorization negatives for each row of the table above, across two shops and a personal workspace;
- a technician cannot read an unassigned job, and a manager cannot read a conversation;
- start refuses a stale or foreign snapshot;
- a work order cannot reference a personal workspace or another vehicle's snapshot;
- an invitation token is never stored or returned twice;
- `accept_invitation` refuses expired, revoked, reused and synthetic-shop tokens, and is safe under two concurrent
  accepts;
- `create_shop` commits on PostgreSQL 17 with the deferred owner check;
- the catalog check over the new functions;
- migration up, down and up;
- a mutation check on every new guard.
