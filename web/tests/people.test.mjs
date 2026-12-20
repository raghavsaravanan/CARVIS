import assert from "node:assert/strict";
import test from "node:test";

import * as M from "../src/manager.js";
import { ICONS } from "../src/icons.js";

test("a person is shown by display name, else the email's local part tidied, never the address itself", () => {
  assert.equal(M.memberName({ display_name: "George", email: "g@x.example" }), "George");
  assert.equal(M.memberName({ display_name: null, email: "tyler.brooks@x.example" }), "Tyler Brooks");
  assert.equal(M.memberName({ display_name: "", email: "MARIA_LOPEZ+shop@x.example" }), "Maria Lopez");
  assert.equal(M.memberName({ display_name: null, email: "..@x" }), "A technician");
  assert.equal(M.memberName({}), "A technician");
  assert.equal(M.nameFromEmail(42), null);
});

test("initials", () => {
  assert.equal(M.initials("Tyler Brooks"), "TB");
  assert.equal(M.initials("George"), "G");
  assert.equal(M.initials("  maría  de la cruz "), "MC");
  assert.equal(M.initials(""), "?");
  assert.equal(M.initials(null), "?");
});

test("the Jobs filters: counts, order and contents", () => {
  const jobs = [{ id: "a", status: "completed" }, { id: "b", status: "in_progress" }, { id: "c", status: "scheduled" },
    { id: "d", status: "cancelled" }, { id: "e", status: "in_progress" }];
  assert.deepEqual(M.filterCounts(jobs), { all: 5, inProgress: 2, upcoming: 1, completed: 1, cancelled: 1 });
  assert.deepEqual(M.filteredJobs(jobs, "all").map((j) => j.id), ["b", "e", "c", "a", "d"]);
  assert.deepEqual(M.filteredJobs(jobs, "inProgress").map((j) => j.id), ["b", "e"]);
  assert.deepEqual(M.filteredJobs(jobs, "nonsense").map((j) => j.id), ["b", "e", "c", "a", "d"]);
  assert.deepEqual(M.JOB_FILTERS.map((f) => f.id), ["all", "inProgress", "upcoming", "completed", "cancelled"]);
  assert.equal(M.statusTone("in_progress"), "live");
  assert.equal(M.statusTone("whatever"), "off");
});

test("every icon is drawable shapes only", () => {
  for (const [name, shapes] of Object.entries(ICONS)) {
    assert.ok(shapes.length > 0, name);
    for (const s of shapes) {
      if (typeof s === "string") assert.match(s, /^[MmLlHhVvCcSsQqTtAaZz0-9.,\s-]+$/, `${name}: path data only`);
      else assert.ok(Array.isArray(s.circle) || Array.isArray(s.rect), name);
    }
  }
});
