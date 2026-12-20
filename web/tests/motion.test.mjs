import assert from "node:assert/strict";
import test from "node:test";

import { Motion, easeOutCubic, navDirection, rollValue, staggerDelay, viewKey } from "../src/motion.js";

test("a roll eases out and lands exactly on its value", () => {
  assert.equal(easeOutCubic(0), 0);
  assert.equal(easeOutCubic(1), 1);
  assert.ok(easeOutCubic(0.5) > 0.5, "ease-out: past halfway at half time");
  assert.equal(rollValue(0, 12, 0), 0);
  assert.equal(rollValue(0, 12, 1), 12);
  assert.equal(rollValue(5, 2, 2), 2);
  let previous = -1;
  for (let p = 0; p <= 1.001; p += 0.05) {
    const v = rollValue(0, 40, p);
    assert.ok(Number.isInteger(v) && v >= previous, `monotonic at ${p}`);
    previous = v;
  }
});

test("a stagger is capped, so a long list never waits long", () => {
  assert.equal(staggerDelay(0), 0);
  assert.equal(staggerDelay(2), 2 * Motion.stagger);
  assert.equal(staggerDelay(500), Motion.staggerCap);
  assert.equal(staggerDelay(-1), 0);
});

test("the view key changes with the phase, the shop and the route, not with data", () => {
  assert.equal(viewKey("signedOut"), "signedOut");
  assert.equal(viewKey("ready", "w1", { screen: "jobs" }), viewKey("ready", "w1", { screen: "jobs" }));
  assert.notEqual(viewKey("ready", "w1", { screen: "jobs" }), viewKey("ready", "w2", { screen: "jobs" }));
  assert.notEqual(viewKey("ready", "w1", { screen: "job", jobID: "a" }), viewKey("ready", "w1", { screen: "job", jobID: "b" }));
});

test("into a job is forward, out of it is back", () => {
  assert.equal(navDirection({ screen: "jobs" }, { screen: "job" }), "forward");
  assert.equal(navDirection({ screen: "job" }, { screen: "handoff" }), "forward");
  assert.equal(navDirection({ screen: "job" }, { screen: "overview" }), "back");
  assert.equal(navDirection({ screen: "team" }, { screen: "jobs" }), "same");
  assert.equal(navDirection(null, { screen: "jobs" }), "same");
});
