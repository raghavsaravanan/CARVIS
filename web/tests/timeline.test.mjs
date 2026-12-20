import assert from "node:assert/strict";
import test from "node:test";

import * as M from "../src/manager.js";

const ME = "me";
const TYLER = "tyler";
const members = [{ user_id: ME, display_name: "George", role: "owner" }, { user_id: TYLER, display_name: "Tyler", role: "member" }];
const job = (extra = {}) => ({ id: "j1", title: "Front brake service", reference: "1042", status: "in_progress",
  created_at: "2026-12-19T09:00:00Z", started_at: "2026-12-19T10:04:00Z", completed_at: null, completion_summary: null,
  assignee_user_id: TYLER, ...extra });
const obs = (id, at, extra = {}) => ({ id, author_user_id: TYLER, text: `Observation ${id}`, text_available: true,
  created_at: at, acknowledged_by: null, acknowledged_at: null, ...extra });

test("the timeline is the job's own times and its observations, oldest first", () => {
  const items = M.jobTimeline(job(), [obs("b", "2026-12-19T10:50:00Z"), obs("a", "2026-12-19T10:36:00Z",
    { acknowledged_by: ME, acknowledged_at: "2026-12-19T10:40:00Z" })], ME, members);
  assert.deepEqual(items.map((i) => i.id), ["created", "started", "observation-a", "acknowledged-a", "observation-b"]);
  const [created, started, a, ack, b] = items;
  assert.equal(created.title, "Job created");
  assert.equal(started.title, "Job started");
  assert.equal(a.title, "Observation a");
  assert.equal(a.detail, "Tyler recorded an observation.");
  assert.equal(a.accent, null, "an acknowledged observation needs no review");
  assert.equal(a.observation.id, "a");
  assert.equal(ack.title, "Manager review");
  assert.equal(ack.detail, "Acknowledged by you. Additional work not authorized.");
  assert.equal(ack.at, "2026-12-19T10:40:00Z");
  assert.equal(b.accent, "Needs manager review");
});

test("a scheduled job has only its creation; a completed one ends with the summary", () => {
  assert.deepEqual(M.jobTimeline(job({ status: "scheduled", started_at: null }), [], ME, members).map((i) => i.id), ["created"]);
  const done = M.jobTimeline(job({ status: "completed", completed_at: "2026-12-19T12:00:00Z", completion_summary: "Replaced pads." }),
    [], ME, members);
  assert.deepEqual(done.map((i) => i.id), ["created", "started", "completed"]);
  assert.equal(done[2].detail, "Replaced pads.");
  const noSummary = M.jobTimeline(job({ status: "completed", completed_at: "2026-12-19T12:00:00Z" }), [], ME, members);
  assert.match(noSummary[2].detail, /No completion summary/);
  // A reopened job (in progress again) shows no completion, even if a stale time were present.
  assert.equal(M.jobTimeline(job({ completed_at: "2026-12-19T12:00:00Z" }), [], ME, members).some((i) => i.kind === "completed"), false);
});

test("nothing is guessed: unreadable text, unknown people and unreadable times", () => {
  const items = M.jobTimeline(job(), [obs("x", "garbage", { text: null, text_available: false, author_user_id: "stranger" })], ME, null);
  const x = items.find((i) => i.id === "observation-x");
  assert.equal(x.title, "Text no longer available");
  assert.equal(x.detail, "A technician recorded an observation.");
  assert.equal(items.at(-1).id, "observation-x", "an unreadable time sorts last");
  // Equal times keep the built order (creation before start, observation before its acknowledgement).
  const same = "2026-12-19T10:00:00Z";
  const tie = M.jobTimeline(job({ created_at: same, started_at: same }),
    [obs("t", same, { acknowledged_by: ME, acknowledged_at: same })], ME, members);
  assert.deepEqual(tie.map((i) => i.id), ["created", "started", "observation-t", "acknowledged-t"]);
});

test("the team table's access column, from the role alone", () => {
  assert.equal(M.accessTitle("owner"), "Shop administration");
  assert.equal(M.accessTitle("admin"), "Shop management");
  assert.equal(M.accessTitle("member"), "Assigned work");
  assert.equal(M.accessTitle(undefined), "Assigned work");
});
