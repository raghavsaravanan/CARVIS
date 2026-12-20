import assert from "node:assert/strict";
import test from "node:test";

import * as M from "../src/manager.js";

const shop = (role, extra = {}) => ({ id: "ws", kind: "shop", name: "Northline Auto", role, simulated: false, demonstration: false, ...extra });
const personal = { id: "p", kind: "personal", name: "Me", role: "owner", simulated: false, demonstration: false };
const demo = (role) => shop(role, { simulated: true, demonstration: true });
const fixture = (role) => shop(role, { simulated: true });

test("shop kinds and their labels: a simulated shop is always labelled", () => {
  assert.equal(M.shopKind(personal), "personal");
  assert.equal(M.shopKind(null), "personal");
  assert.equal(M.shopKind(shop("owner")), "real");
  assert.equal(M.shopKind(demo("owner")), "demonstration");
  assert.equal(M.shopKind(fixture("owner")), "fixture");
  assert.equal(M.shopLabel("real"), null);
  assert.equal(M.shopLabel("demonstration"), "Simulated shop · Demonstration");
  assert.equal(M.shopLabel("fixture"), "Simulated shop · Fixed members");
  assert.equal(M.isSimulated("demonstration") && M.isSimulated("fixture") && !M.isSimulated("real"), true);
});

test("only an owner or admin of a shop gets the dashboard; anyone else sees Not available", () => {
  for (const w of [shop("owner"), shop("admin"), demo("owner"), fixture("admin")]) {
    assert.deepEqual(M.dashboardAvailability(w), { available: true, message: null }, `${w.role}`);
  }
  for (const w of [shop("member"), demo("member"), personal, { ...personal, role: "admin" }, shop(undefined), shop("superuser")]) {
    const a = M.dashboardAvailability(w);
    assert.equal(a.available, false);
    assert.match(a.message, /^Not available\./);
  }
  assert.match(M.dashboardAvailability(personal).message, /personal workspace/, "a personal workspace says why");
  assert.match(M.dashboardAvailability(shop("member")).message, /Only an owner or manager/, "a technician is told why");
});

test("access from the role alone", () => {
  const owner = M.access("u1", "owner", "real");
  assert.equal(owner.canManageJobs && owner.canAcknowledge && owner.canListMembers && owner.canInvite, true);
  const admin = M.access("u1", "admin", "real");
  assert.equal(admin.canManageJobs && admin.canAcknowledge && admin.canInvite, true);
  assert.equal(admin.canListMembers, false);
  const member = M.access("u1", "member", "real");
  for (const gate of ["canUseDashboard", "canManageJobs", "canAcknowledge", "canListMembers", "canSeeInvitations", "canInvite"]) {
    assert.equal(member[gate], false, gate);
  }
  const personalOwner = M.access("u1", "owner", "personal");
  assert.equal(personalOwner.canUseDashboard || personalOwner.canManageJobs, false);
  assert.equal(M.access("u1", "owner", "fixture").canInvite, false, "a fixture shop has fixed members");
  assert.equal(M.access("u1", "owner", "demonstration").canInvite, true);
  assert.match(M.invitationsUnavailableReason("fixture"), /fixed members/);
  assert.match(M.invitationScope("demonstration", "Demo"), /never gives access to a real shop/);
});

test("assignee choices: an owner picks members; an admin only itself or nobody", () => {
  const members = [{ user_id: "u1", display_name: "George", email: "g@x" }, { user_id: "u2", display_name: null, email: "t@x" }];
  assert.deepEqual(M.assigneeChoices(M.access("u1", "owner", "real"), members).map((c) => [c.id, c.title]),
    [[null, "Unassigned"], ["u1", "You"], ["u2", "T"]]);
  assert.deepEqual(M.assigneeChoices(M.access("u1", "admin", "real"), null).map((c) => c.id), [null, "u1"]);
  assert.deepEqual(M.assigneeChoices(M.access("u1", "admin", "real"), members).map((c) => c.id), [null, "u1"]);
  assert.match(M.assigneeLimitNote(M.access("u1", "admin", "real")), /Only an owner/);
  assert.equal(M.assigneeLimitNote(M.access("u1", "owner", "real")), null);
  assert.equal(M.assigneeText(null, "u1", members), "Unassigned");
  assert.equal(M.assigneeText("u1", "u1", members), "You");
  assert.equal(M.assigneeText("u2", "u1", members), "T", "no display name: the email's local part, tidied");
  assert.equal(M.assigneeText("u9", "u1", null), "A technician");
});

const job = (id, status, extra = {}) => ({ id, status, title: "Brakes", reference: null, version: 1, ...extra });

test("jobs: groups, titles, status words and which can be changed", () => {
  const jobs = [job("a", "in_progress"), job("b", "scheduled"), job("c", "completed"), job("d", "cancelled"), job("e", "paused")];
  const g = M.jobGroups(jobs);
  assert.deepEqual([g.inProgress, g.upcoming, g.completed, g.cancelled].map((x) => x.map((j) => j.id)),
    [["a"], ["b"], ["c"], ["d", "e"]]);
  assert.equal(M.jobTitle(job("a", "scheduled", { reference: "1042" })), "RO 1042 · Brakes");
  assert.equal(M.statusTitle("paused"), "Status not shown");
  const owner = M.access("u1", "owner", "real");
  assert.equal(M.canChangeJob(owner, job("a", "in_progress")), true);
  assert.equal(M.canChangeJob(owner, job("a", "completed")), false);
  assert.equal(M.canChangeJob(M.access("u1", "member", "real"), job("a", "scheduled")), false);
  assert.deepEqual(M.jobsToScan(jobs).map((j) => j.id), ["a", "b"]);
  assert.equal(M.jobsToScan(Array.from({ length: 30 }, (_, i) => job(String(i), "scheduled"))).length, 20);
});

test("completion summaries and observations, with purged text shown neutrally", () => {
  assert.equal(M.summaryText(job("a", "in_progress", { completion_summary: "x" })), null);
  assert.equal(M.summaryText(job("a", "completed", { completion_summary: "Replaced pads" })), "Replaced pads");
  assert.match(M.summaryText(job("a", "completed", { completion_summary: null })), /No completion summary/);
  assert.equal(M.observationText({ text: "Rear pads worn", text_available: true }), "Rear pads worn");
  assert.equal(M.observationText({ text: null, text_available: false }), "Text no longer available");
  assert.equal(M.observationStatus({ acknowledged_by: null }), "Needs review");
  assert.equal(M.observationStatus({ acknowledged_by: "u1" }), "Acknowledged");
  assert.match(M.AUTHORIZATION_NOTE, /approves no additional work/);
});

test("the overview counts and lists unacknowledged observations oldest first", () => {
  const jobs = [job("a", "in_progress"), job("b", "scheduled"), job("c", "completed")];
  const o = M.overview(jobs, {
    a: [{ id: "o2", created_at: "2026-12-19T10:36:00Z", acknowledged_by: null },
      { id: "o1", created_at: "2026-12-19T10:04:00Z", acknowledged_by: null }],
    b: [{ id: "o3", created_at: "2026-12-19T09:00:00Z", acknowledged_by: "u1" }],
  });
  assert.deepEqual([o.inProgress, o.scheduled, o.completed], [1, 1, 1]);
  assert.deepEqual(o.attention.map((x) => x.observation.id), ["o1", "o2"]);
});

test("invitations and integrations claim nothing that does not happen", () => {
  assert.equal(M.invitationTitle("pending"), "Pending");
  assert.equal(M.invitationTitle("weird"), "Status not shown");
  assert.equal(M.canRevoke({ status: "pending" }), true);
  assert.equal(M.canRevoke({ status: "accepted" }), false);
  assert.match(M.integrationStatus({ id: "shop_system", status: "not_connected", simulated: true }), /simulated; nothing is sent/);
  assert.match(M.integrationStatus({ id: "carvis_brain", status: "synthetic", simulated: true }), /Not for repair/);
  assert.equal(M.integrationName({ id: "shop_system" }), "Tekmetric");
  const everything = [M.INTEGRATIONS_FOOTER, M.SIMULATED_NOTE,
    ...["available", "not_connected", "licence_required", "synthetic", "unavailable"].map((s) => M.integrationStatus({ status: s, simulated: false }))];
  for (const text of everything) assert.doesNotMatch(text, /\bsynced\b|notified|\bverified\b|was sent|has been sent|is connected/i, text);
});

test("every 401, 403, 404, 409 and 422 has visible copy and a next step", () => {
  const f = (kind, code = null, retryable = false) => ({ kind, code, retryable, details: {} });
  assert.deepEqual(M.problemFrom(f("unauthorized"), "assign").next, "signedOut");
  assert.match(M.problemFrom(f("forbidden"), "assign").message, /role/);
  assert.match(M.problemFrom(f("forbidden"), "members").message, /Only an owner/);
  assert.match(M.problemFrom(f("forbidden"), "invite").message, /Invitations here are not available/);
  assert.equal(M.problemFrom(f("notFound"), "readJob").next, "leave");
  assert.equal(M.problemFrom(f("notFound"), "revoke").next, "reload");
  assert.match(M.problemFrom(f("notFound"), "listJobs").message, /no longer available/);
  assert.equal(M.problemFrom(f("conflict", "job_version_conflict"), "assign").next, "reload");
  assert.equal(M.problemFrom(f("conflict", "job_state_conflict"), "cancel").next, "reload");
  assert.match(M.problemFrom(f("conflict", "invitation_unavailable"), "revoke").message, /already accepted/);
  assert.equal(M.problemFrom(f("conflict", "something_new"), "assign").next, "reload");
  assert.match(M.problemFrom(f("invalid", "assignee_invalid"), "assign").message, /not an active member/);
  assert.equal(M.problemFrom(f("invalid", "validation_failed"), "assign").next, "reload");
  for (const kind of ["unauthorized", "forbidden", "notFound", "conflict", "invalid", "rateLimited", "transport",
    "unavailable", "unsupportedClient", "malformed", undefined]) {
    for (const op of ["listJobs", "readJob", "assign", "cancel", "acknowledge", "members", "invitations", "invite", "revoke", "integrations"]) {
      const p = M.problemFrom(f(kind), op);
      assert.ok(typeof p.message === "string" && p.message.length > 10, `${kind} ${op}`);
      assert.ok(["reload", "leave", "retry", "signedOut", "none"].includes(p.next));
    }
  }
});

test("an invitation create is never offered a retry: it may have been made", () => {
  for (const failure of [{ kind: "transport", retryable: true },
    { kind: "unavailable", retryable: true }, { kind: "unavailable", retryable: false }]) {
    const p = M.problemFrom(failure, "invite");
    assert.equal(p, M.INVITATION_UNCERTAIN);
    assert.notEqual(p.next, "retry");
  }
  assert.equal(M.problemFrom({ kind: "transport", retryable: true }, "assign").next, "retry");
});

test("a rate-limited invitation create says none was made, and offers no retry", () => {
  // The server refuses before it inserts anything (backend/api_v1/shops.py, create_invitation: _admit, then the insert).
  const p = M.problemFrom({ kind: "rateLimited", status: 429, retryable: true }, "invite");
  assert.notEqual(p, M.INVITATION_UNCERTAIN);
  assert.match(p.message, /No invitation was made/);
  assert.doesNotMatch(p.message, /may have been/);
  assert.equal(p.next, "none");
  assert.equal(M.problemFrom({ kind: "rateLimited", retryable: true }, "assign").next, "retry");
});

test("write gate: one write at a time; late replies ignored; retry only the same write after a retryable failure", () => {
  const gate = new M.WriteGate();
  assert.equal(gate.begin("job:a"), true);
  assert.equal(gate.isSending, true);
  assert.equal(gate.begin("job:a"), false, "a second press does nothing");
  assert.equal(gate.begin("observation:b"), false, "nor any other write");
  assert.equal(gate.succeed("observation:b"), false, "a reply for another write is ignored");
  assert.equal(gate.isSending, true);
  assert.equal(gate.fail("job:a", { message: "offline", next: "retry" }), true);
  assert.equal(gate.isSending, false);
  assert.equal(gate.canRetry("job:a"), true);
  assert.equal(gate.canRetry("job:b"), false);
  assert.equal(gate.begin("job:a"), true);
  assert.equal(gate.canRetry("job:a"), false, "not while it is in flight");
  assert.equal(gate.fail("job:a", { message: "conflict", next: "reload" }), true);
  assert.equal(gate.canRetry("job:a"), false, "a non-retryable failure offers no retry");
  assert.equal(gate.begin("invite:ws"), true);
  gate.reset();
  assert.equal(gate.isSending, false);
  assert.equal(gate.succeed("invite:ws"), false, "a reply after a reset is ignored");
});
