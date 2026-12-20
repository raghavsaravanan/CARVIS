import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { connectSourcesProblem, pinnedConnectSources } from "../src/config.js";

const hosted = Object.freeze({ apiBaseURL: "https://api.carvis.example", supabaseURL: "https://ref.supabase.co",
  supabasePublishableKey: "sb_publishable_x" });
const pinned = "default-src 'none'; script-src 'self'; connect-src 'self' https://api.carvis.example https://ref.supabase.co";

// The policy as checked in (the local-development policy).
const checkedIn = (() => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const match = html.match(/<meta http-equiv="Content-Security-Policy" content="([^"]+)">/);
  assert.ok(match, "index.html has its Content-Security-Policy meta element");
  return match[1];
})();

test("the pinned connect-src is 'self' plus the configured API and Supabase origins, nothing else", () => {
  assert.equal(pinnedConnectSources(hosted), "connect-src 'self' https://api.carvis.example https://ref.supabase.co");
  assert.equal(pinnedConnectSources({ ...hosted, apiBaseURL: "https://api.carvis.example/base" }),
    "connect-src 'self' https://api.carvis.example https://ref.supabase.co");
});

test("a hosted page starts only with a policy pinned to its configuration", () => {
  assert.equal(connectSourcesProblem([pinned], hosted, "manager.carvis.example"), null);
  // Order, case and repeated spaces do not matter; a second, wider policy does not either (policies intersect).
  assert.equal(connectSourcesProblem(["CONNECT-SRC  https://REF.supabase.co 'SELF' https://api.carvis.example",
    "connect-src https:"], hosted, "manager.carvis.example"), null);
});

test("a hosted page refuses the checked-in local policy and every policy that is not exactly pinned", () => {
  for (const policies of [
    [checkedIn],
    [],
    ["default-src 'self'"],
    ["connect-src 'self' https:"],
    ["connect-src 'self' https://api.carvis.example https://ref.supabase.co http://localhost:*"],
    ["connect-src 'self' https://api.carvis.example https://ref.supabase.co https://evil.example"],
    ["connect-src 'self' https://api.carvis.example https://*.supabase.co"],
    ["connect-src 'self' https://api.carvis.example"],
    ["connect-src 'self' https://other.carvis.example https://ref.supabase.co"],
    ["connect-src *"],
  ]) {
    const problem = connectSourcesProblem(policies, hosted, "manager.carvis.example");
    assert.match(problem ?? "", /Content-Security-Policy/, JSON.stringify(policies));
    assert.match(problem, /connect-src 'self' https:\/\/api\.carvis\.example https:\/\/ref\.supabase\.co/);
  }
});

test("a page served from a loopback host keeps the local-development policy", () => {
  const local = { ...hosted, apiBaseURL: "http://localhost:8000" };
  for (const host of ["localhost", "127.0.0.1", "[::1]"]) {
    assert.equal(connectSourcesProblem([checkedIn], local, host), null, host);
  }
  assert.notEqual(connectSourcesProblem([checkedIn], local, "localhost.carvis.example"), null);
});

test("the checked-in policy keeps its other directives strict", () => {
  for (const directive of ["default-src 'none'", "script-src 'self'", "style-src 'self'", "font-src 'self'",
    "base-uri 'none'", "form-action 'none'", "object-src 'none'"]) {
    assert.ok(checkedIn.split(";").map((d) => d.trim()).includes(directive), directive);
  }
  assert.doesNotMatch(checkedIn, /unsafe-inline|unsafe-eval/);
});
