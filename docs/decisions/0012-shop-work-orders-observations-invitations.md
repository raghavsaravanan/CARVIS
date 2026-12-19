# 0012. Shop work orders (jobs), observations and invitations

- **Status:** accepted by the owner on 2026-12-19, with the owner's decisions below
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

## Owner decisions (2026-12-19)

The owner accepted this record's architectural direction and decided, verbatim:

> Ensure the implementation supports our approved voice-first journey, including technician-initiated job drafts,
> voice-confirmed observations and job completion summaries, and an isolated demonstration of shop onboarding and
> invitations. Approve observation-text removal when its author's account is purged. […] Preserve all evidence
> verification, tenant isolation, privacy and synthetic-data boundaries. Do not claim external synchronization that
> has not occurred. Continue autonomously, favoring the simplest correct implementation and the complete end-to-end
> product experience.

The Decision below includes them: voice-first drafts, technician-initiated jobs, completion summaries, simulated
shops for the onboarding demonstration, and the removal of observation and summary text at the author's purge.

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
    `completed_at`, `version`;
  - `completion_summary` (NULL, or 1–1000 characters), `completed_by`: the summary of the work done, confirmed by
    the person who completes the job.
- **`work_order_events`**: an append-only activity log:
  - `workspace_id`, `work_order_id`, `kind` (`created`, `assigned`, `started`, `observation_sent`,
    `observation_acknowledged`, `completed`, `reopened`, `cancelled`), `actor_user_id`, `at`, `observation_id?`;
  - no free text.
- **`observations`**:
  - `workspace_id`, `work_order_id`, `author_user_id`, `text` (1–500 characters, dictated, typed or edited by the
    technician and sent only on their confirmation; NULL only after the author's purge, read as
    `text_available: false`), `created_at`;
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

**Voice-first drafts.** CARVIS drafts three things from the technician's speech:
- the title of a job the technician starts;
- an observation;
- a completion summary.

The rules for a draft:
- **Device only.** A draft exists only on the device. Nothing is stored or sent until the technician confirms it,
  by voice ("Send it", "Confirm") or by tap.
- **Voice confirmation counts only in its window.** The read-back must be on screen, in a listening window the
  technician opened, with a visible listening state. Speech outside that window confirms nothing, so a colleague's
  "Confirm" cannot send a draft the technician is not reviewing. Tap is always available.
- **Exact read-back.** Before confirming, the app shows and reads back the exact text that will be stored. Any edit
  needs a new confirmation.
- **Before live voice (B5e).** Drafting uses on-device speech recognition only (`requiresOnDeviceRecognition`).
  - Where that is unsupported, the app falls back to typing.
  - Capture runs in the foreground only, never while a call or `VoiceSessionController` holds the audio session, and
    is released before a call starts.
  - No audio and no transcript is stored or sent. Only the confirmed text reaches the server, through the
    technician's own request.
- **Server.** The server stores no draft and records no drafting provenance beyond the actor.
- **Managers** never see a draft.
- **Not inside a live call.** Drafting inside a live CARVIS call is out of M4-8 to M4-10. It would cross the
  protected voice boundary (`AGENTS.md`), so it needs its own scoped change.
- **Nothing automatic.** No draft becomes a job, an observation or a summary without that confirmation, and none is
  ever sent automatically.

**Technician-initiated jobs.** A technician may create a job only for themselves:
- on an active vehicle of the shop;
- the server sets `assignee_user_id` to the caller and ignores any other assignee;
- the job is `scheduled` and lists for managers like any other, who may reassign or cancel it;
- the technician may cancel a job they created while it is still `scheduled` and assigned to them (a draft confirmed
  by mistake).

**Database enforcement of these rules:**
- **Creating a job.** RLS `WITH CHECK` admits an insert from a manager, or from a member only when
  `assignee_user_id = created_by = app.user_id` and `status = 'scheduled'`.
- **Updating a job.** Column-level UPDATE grants keep a technician's start, complete or cancel from changing `title`,
  `reference` or `assignee_user_id`. The server sets `completed_by` from the principal.
- **Reopening.** Reopen clears `completion_summary` and `completed_by`.

**Simulated, not stored.** A work order in a synthetic workspace is simulated. The read says so, from
`workspaces.synthetic`. No column claims a sync, and V1 makes no external write.

**Who may do what** (server checks; RLS mirrors them):

| Action | Technician (`member`) | Manager (`owner`, `admin`) |
| --- | --- | --- |
| Read work orders | Assigned to them | All in the shop |
| Create | Only for themselves (a confirmed draft) | Yes |
| Assign, cancel | No | Yes |
| Start | Their own, with a snapshot of that vehicle | Their own |
| Send an observation | On their in-progress work order | Same |
| Acknowledge an observation | No | Yes |
| Complete (with an optional confirmed summary) or reopen | Their own, with explicit confirmation | Yes |
| Read conversations of others | No | No |
| Create, list or revoke an invitation | No | Yes |
| Accept an invitation | Any authenticated active user, once | Same |
| Create a shop, real or simulated | Any active user (rate-limited like conversation starts; at most 3 simulated shops owned) | Same |

**Synthetic shops.** There are two kinds. Both are `synthetic = true`, read as simulated, and never become real.
Inside either kind, `carvis_app` may do every work-order action in the table above. Their vehicles are fictional
under the existing D-20 constraints.
- **Fixture shops** come only from `carvis_loader`: the shop, its memberships, and its first fictional vehicles and
  work orders. Their membership is fixture-controlled. Creating an invitation and `accept_invitation` both refuse a
  fixture shop.
- **Demonstration shops** let a user rehearse shop onboarding in isolation:
  - a user creates one with `create_shop(name, simulated => true)` and becomes its owner;
  - inside it, invitations work end to end: create, share, accept, revoke;
  - an invitation admits only to its own shop, so a demonstration invitation can never grant access to a real shop;
  - nothing in a demonstration shop is copied into a real workspace.
  - The marker that tells the two kinds apart is `workspaces.demonstration`:
    - it is `boolean NOT NULL DEFAULT false`, with `CHECK (NOT demonstration OR synthetic)`;
    - only `create_shop` sets it;
    - it is added to the `workspaces_synthetic_immutable` trigger, so it never changes after insert.
  - M4-8 narrows the `carvis_loader` read and insert policies on workspaces, memberships and brain_scopes to
    `synthetic AND NOT demonstration`, so the loader never reaches a user's demonstration shop.
  - A demonstration shop has no Brain scope (ADR-0011 is unchanged). A question asked there is refused and labelled
    simulated, and coverage is empty. The Stage S question journey runs in the fixture shop.
  - The limit of 3 owned demonstration shops is counted under the caller's account lock, so concurrent creates cannot
    exceed it.

**Privileged writes.** Two `SECURITY DEFINER` functions, under the existing function-privilege rules (pinned
`search_path`, allow-listed ACL to `carvis_app`, catalog check). Neither takes a user argument; the caller comes from
the request context.
- `create_shop(name, simulated)` makes a shop with the caller as owner. It is real (`synthetic = false`), or, when
  `simulated`, a demonstration shop (`synthetic = true`, `demonstration = true`). It adds the new ID to the
  transaction's `app.workspace_ids`, as `request_account_deletion` does, so the deferred `shop_owner_presence`
  check can see the shop at commit on PostgreSQL 17.
- `accept_invitation(token)` hashes the token itself and adds the caller as `member` in one transaction:
  - it locks the invitation, then the shop;
  - it refuses an expired, revoked or used invitation, a fixture shop, or a caller who is already a member;
  - the existing `memberships_active_owner` trigger still applies.
- The definer's owner role gets only the SELECT policies those triggers need, listed in `db/catalog.py`.

**Idempotency.** Creates take an `Idempotency-Key`, except invitation creation: a replay would store the token in
`idempotency_keys.response`.

**Retention and deletion** (ADR-0009, B8c):
- Work orders and their events are shop work records. They stay with the shop and leave with it.
- When an account is purged, its user references point to the emptied user row, as memberships do.
- A work order assigned to a member whose account is deleting stays assigned; at the purge it becomes unassigned.
- Observation text follows feedback: it is removed when its author's account is purged. The row and its events stay.
  The owner approved this on 2026-12-19.
- A completion summary follows the same rule: its text is removed when the account of `completed_by` is purged.
- How the purge does it: unlike feedback, whose rows are deleted whole, these rows stay. `purge_account` sets the
  text to NULL through new `carvis_maintenance` UPDATE policies:
  - observations whose author is due: `WITH CHECK (text IS NULL)`;
  - work orders whose `completed_by` is due: `WITH CHECK (completion_summary IS NULL)`;
  - work orders whose assignee is due: `WITH CHECK (assignee_user_id IS NULL)`.
- A job's `title` and `reference` are shop work records, like a repair-order number. They stay with the shop when
  their creator is purged.
- Account deletion and demonstration shops:
  - a demonstration shop whose only owner is purged stays until retention removes empty shops;
  - one that has another active member blocks its sole owner's deletion with CV001 (`request_account_deletion`
    rule 1), as a real shop does, until ownership moves.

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
  - `POST /v1/workspaces` (`{name, simulated}`);
  - `GET/POST /v1/workspaces/{id}/jobs`;
  - `GET/PATCH /v1/jobs/{id}` (assign, cancel), `POST /v1/jobs/{id}/start`, `/complete` (`{confirmed: true, summary?}`),
    `/reopen`;
  - `GET/POST /v1/jobs/{id}/observations`, `POST /v1/observations/{id}/acknowledge`;
  - `GET /v1/vehicles/{id}/jobs` (service history);
  - `GET/POST /v1/workspaces/{id}/invitations`, `DELETE /v1/invitations/{id}`, `POST /v1/invitations/accept`;
  - `GET /v1/workspaces/{id}/integrations`.
- **Writes:** `version` on work-order changes.
- **Documents to update with the implementation:**
  - 03: the field dictionary and "Ownership and deletion";
  - 04: Authorization rule 4 and "Retention purge", which say no runtime role creates a shop;
  - 05: the endpoints.
- **Rollback:**
  - the migration's downgrade drops the four tables, the two functions and the `demonstration` column;
  - the only change to an existing table is that one column, which defaults to false;
  - a revert loses only work-order, invitation and demonstration-shop data.

## Verification

All on real PostgreSQL, in the class B tests:
- authorization negatives for each row of the table above, across two shops and a personal workspace;
- a technician cannot read an unassigned job, and a manager cannot read a conversation;
- a technician-created job is always assigned to its creator, whatever the request says;
- completion without confirmation is refused; observation and summary text is removed at the author's purge, and the
  rows stay;
- a demonstration invitation admits only to its own shop; fixture shops refuse invitations; no simulated record
  reaches a real workspace;
- start refuses a stale or foreign snapshot;
- a work order cannot reference a personal workspace or another vehicle's snapshot;
- an invitation token is never stored or returned twice;
- `accept_invitation` refuses expired, revoked, reused and synthetic-shop tokens, and is safe under two concurrent
  accepts;
- `create_shop` commits on PostgreSQL 17 with the deferred owner check;
- the catalog check over the new functions;
- migration up, down and up;
- a mutation check on every new guard.
