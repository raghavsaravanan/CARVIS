import assert from "node:assert/strict";
import test from "node:test";

import { ApiFailure, Paths, buildRequest, failureFrom, isSafeID, isValidKey, send } from "../src/api.js";
import { CONFIG, ID, scriptedFetch } from "./helpers.mjs";

const BASE = CONFIG.apiBaseURL;

test("a read: bearer token, no body, no workspace header, no cookies", () => {
  const { url, init } = buildRequest(BASE, { path: Paths.jobs(ID), query: { limit: 100, cursor: undefined } }, "tok");
  assert.equal(url, `${BASE}/v1/workspaces/${ID}/jobs?limit=100`);
  assert.equal(init.method, "GET");
  assert.deepEqual(init.headers, { Authorization: "Bearer tok", Accept: "application/json" });
  assert.equal(init.body, undefined);
  assert.equal(init.credentials, "omit");
  assert.equal(init.cache, "no-store");
});

test("the token goes only into Authorization", () => {
  const { url, init } = buildRequest(BASE, { method: "PATCH", path: Paths.job(ID), body: { version: 3, assignee_user_id: null } }, "sekrit");
  assert.ok(!url.includes("sekrit"));
  assert.ok(!init.body.includes("sekrit"));
  assert.equal(init.headers.Authorization, "Bearer sekrit");
  assert.equal(init.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(init.body), { version: 3, assignee_user_id: null });
});

test("the vehicle list names its workspace in X-Workspace-Id", () => {
  const { init } = buildRequest(BASE, { path: Paths.vehicles(), workspace: ID, query: { include_archived: "true" } }, "t");
  assert.equal(init.headers["X-Workspace-Id"], ID);
});

test("an Idempotency-Key is sent only when given, and only a valid one", () => {
  const { init } = buildRequest(BASE, { method: "POST", path: Paths.jobs(ID), body: {}, idempotencyKey: "k-1" }, "t");
  assert.equal(init.headers["Idempotency-Key"], "k-1");
  assert.throws(() => buildRequest(BASE, { method: "POST", path: Paths.jobs(ID), body: {}, idempotencyKey: "bad key" }, "t"),
    ApiFailure);
  assert.equal(isValidKey("a".repeat(128)), true);
  assert.equal(isValidKey("a".repeat(129)), false);
});

test("IDs that could change the path are refused before anything is sent", () => {
  for (const bad of ["../me", "a/b", "a?b", "", "x".repeat(129), "a b", "%2e%2e", null]) {
    assert.equal(isSafeID(bad), false, String(bad));
    assert.throws(() => Paths.job(bad), { kind: "malformed" });
  }
  assert.throws(() => buildRequest(BASE, { path: "/v1/../admin" }, "t"), ApiFailure);
  assert.throws(() => buildRequest(BASE, { path: "/legacy" }, "t"), ApiFailure);
  assert.throws(() => buildRequest(BASE, { path: "/v1/me?x=1" }, "t"), ApiFailure);
  assert.throws(() => buildRequest(BASE, { path: "/v1/me" }, ""), { kind: "unauthorized" });
});

test("every 401, 403, 404, 409 and 422 becomes its own failure with the envelope's code", () => {
  const envelope = (code, extra = {}) => JSON.stringify({ error: { code, message: "m", request_id: "r", retryable: false, ...extra } });
  assert.equal(failureFrom(401, envelope("unauthorized")).kind, "unauthorized");
  assert.equal(failureFrom(403, envelope("forbidden")).kind, "forbidden");
  assert.equal(failureFrom(404, envelope("not_found")).kind, "notFound");
  const conflict = failureFrom(409, envelope("invitation_unavailable", { details: { reason: "used" } }));
  assert.deepEqual([conflict.kind, conflict.code, conflict.details.reason], ["conflict", "invitation_unavailable", "used"]);
  assert.deepEqual([failureFrom(422, envelope("assignee_invalid")).kind, failureFrom(422, envelope("assignee_invalid")).code],
    ["invalid", "assignee_invalid"]);
  assert.equal(failureFrom(426, "").kind, "unsupportedClient");
  assert.equal(failureFrom(429, "").retryable, true);
  assert.equal(failureFrom(503, "").retryable, true);
  assert.equal(failureFrom(500, envelope("server_error")).retryable, false);
  assert.equal(failureFrom(413, "").kind, "invalid");
  assert.equal(failureFrom(502, "<html>").kind, "unavailable");
});

test("send: one request, decoded; a failure is thrown, never retried", async () => {
  const ok = scriptedFetch([[200, { id: ID }]]);
  assert.deepEqual(await send(ok, BASE, { path: Paths.job(ID) }, "t"), { id: ID });
  const fail = scriptedFetch([[503, { error: { code: "service_unavailable", retryable: true } }], [200, {}]]);
  await assert.rejects(send(fail, BASE, { method: "POST", path: Paths.acknowledge(ID) }, "t"), { kind: "unavailable", retryable: true });
  assert.equal(fail.seen.length, 1);
  const offline = scriptedFetch([new Error("offline"), [200, {}]]);
  await assert.rejects(send(offline, BASE, { method: "PATCH", path: Paths.job(ID), body: {} }, "t"), { kind: "transport" });
  assert.equal(offline.seen.length, 1);
  const unauthorized = scriptedFetch([[401, {}], [200, {}]]);
  await assert.rejects(send(unauthorized, BASE, { path: Paths.me() }, "t"), { kind: "unauthorized" });
  assert.equal(unauthorized.seen.length, 1);
  assert.equal(await send(scriptedFetch([[204, ""]]), BASE, { method: "DELETE", path: Paths.invitation(ID) }, "t"), null);
  await assert.rejects(send(scriptedFetch([[200, "not json"]]), BASE, { path: Paths.me() }, "t"), { kind: "malformed" });
});
