import assert from "node:assert/strict";
import test from "node:test";

import { appJobLink, parseRoute, routeHash, webJobLink } from "../src/links.js";
import { ID } from "./helpers.mjs";

test("the app link is the custom scheme and the job ID, nothing else", () => {
  assert.equal(appJobLink(ID), `carvis://job/${ID}`);
  for (const bad of ["../x", "a?token=1", "a#b", "", "m@example.com", null, "x".repeat(129)]) {
    assert.equal(appJobLink(bad), null, String(bad));
  }
});

test("the web link carries the ID in the fragment only", () => {
  assert.equal(webJobLink("http://localhost:8787", ID), `http://localhost:8787/#/jobs/${ID}`);
  assert.equal(webJobLink("https://manager.example.com", ID), `https://manager.example.com/#/jobs/${ID}`);
  for (const origin of ["https://u:p@x.example", "https://x.example/path", "javascript:x", "https://x.example?t=1", null]) {
    assert.equal(webJobLink(origin, ID), null, String(origin));
  }
  assert.equal(webJobLink("https://x.example", "a?token=1"), null);
});

test("a link never holds anything but its prefix and the ID", () => {
  for (const id of [ID, "abc_DEF-123"]) {
    assert.equal(appJobLink(id).slice("carvis://job/".length), id);
    assert.equal(webJobLink("https://x.example", id).slice("https://x.example/#/jobs/".length), id);
  }
});

test("routes from the fragment", () => {
  assert.deepEqual(parseRoute(""), { screen: "overview" });
  assert.deepEqual(parseRoute("#/team"), { screen: "team" });
  assert.deepEqual(parseRoute(`#/jobs/${ID}`), { screen: "job", jobID: ID });
  assert.deepEqual(parseRoute(`#/jobs/${ID}/iphone`), { screen: "handoff", jobID: ID });
  for (const odd of ["#/jobs/../me", "#/jobs/a?b", "#/nope", "#/jobs/x/y/z", "#/team/x", "#/jobs/"]) {
    assert.deepEqual(parseRoute(odd), { screen: "overview" }, odd);
  }
  for (const route of [{ screen: "jobs" }, { screen: "job", jobID: ID }, { screen: "handoff", jobID: ID }]) {
    assert.deepEqual(parseRoute(routeHash(route)), route);
  }
  assert.equal(routeHash({ screen: "job", jobID: "../x" }), "#/overview");
});
