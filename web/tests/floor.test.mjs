import assert from "node:assert/strict";
import test from "node:test";

import * as M from "../src/manager.js";

const ME = "me";
const members = [
  { user_id: ME, display_name: "George Mills", role: "owner" },
  { user_id: "sam", display_name: "Sam Patel", role: "admin" },
  { user_id: "tyler", display_name: "Tyler Brooks", role: "member" },
  { user_id: "maria", display_name: null, email: "maria.lopez@x.example", role: "member" },
  { user_id: "ana", display_name: "Ana Reyes", role: "member" },
];
const job = (id, status, assignee) => ({ id, status, assignee_user_id: assignee, title: id });

test("the floor: every technician, with the job they are on, working first", () => {
  const jobs = [job("a", "scheduled", "tyler"), job("b", "in_progress", "maria"), job("c", "in_progress", "tyler"),
    job("d", "completed", "ana"), job("e", "scheduled", "sam"), job("f", "cancelled", "ana")];
  const f = M.floor(jobs, members, ME);
  assert.deepEqual(f.map((p) => [p.name, p.state, p.job?.id ?? null, p.upcoming]), [
    ["Maria Lopez", "working", "b", 0],
    ["Tyler Brooks", "working", "c", 1],
    ["Sam Patel", "next", "e", 1],
    ["Ana Reyes", "free", null, 0],
  ]);
  assert.equal(f.some((p) => p.id === ME), false, "an owner with no open job is not on the floor");
});

test("the floor without a member list is whoever has an open job; nothing is invented", () => {
  const f = M.floor([job("a", "in_progress", "x"), job("b", "scheduled", ME), job("c", "scheduled", null)], null, ME);
  assert.deepEqual(f.map((p) => [p.name, p.state, p.you]), [["A technician", "working", false], ["You", "next", true]]);
  assert.deepEqual(M.floor([], null, ME), []);
  assert.deepEqual(M.floor(undefined, undefined, ME), []);
});

test("a row is tagged simulated only where it differs from its shop", () => {
  assert.equal(M.rowNeedsSimTag("demonstration", true), false, "the simulated shop is marked once, not per row");
  assert.equal(M.rowNeedsSimTag("fixture", true), false);
  assert.equal(M.rowNeedsSimTag("real", true), true, "a simulated job in a real shop keeps its tag");
  assert.equal(M.rowNeedsSimTag("real", false), false);
  assert.equal(M.rowNeedsSimTag("real", undefined), false);
});

test("the invitation's scope in one line", () => {
  assert.equal(M.invitationLine("real", "Northline Auto"), "One technician · Northline Auto only · Works once · Expires in 7 days");
  assert.equal(M.invitationLine("demonstration", "Northline Auto"),
    "One technician · Northline Auto only · Works once · Expires in 7 days · Simulated shop");
});
