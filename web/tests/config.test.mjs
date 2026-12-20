import assert from "node:assert/strict";
import test from "node:test";

import { acceptedBaseURL, looksSecret, resolveConfig } from "../src/config.js";

const good = { apiBaseURL: "https://api.example.com/", supabaseURL: "https://p.supabase.co", supabasePublishableKey: "sb_publishable_x" };

test("a complete public configuration is accepted and normalized", () => {
  const r = resolveConfig(good, null);
  assert.equal(r.ok, true);
  assert.equal(r.config.apiBaseURL, "https://api.example.com");
  assert.ok(Object.isFrozen(r.config));
});

test("the local override wins key by key", () => {
  const r = resolveConfig({ ...good, apiBaseURL: "http://localhost:8000" }, { apiBaseURL: "https://other.example.com" });
  assert.equal(r.config.apiBaseURL, "https://other.example.com");
  assert.equal(r.config.supabaseURL, "https://p.supabase.co");
});

test("missing values stop the dashboard with every problem named", () => {
  const r = resolveConfig({ apiBaseURL: "", supabaseURL: "", supabasePublishableKey: "" }, null);
  assert.equal(r.ok, false);
  assert.equal(r.problems.length, 3);
});

test("only https, or http on a loopback host, without credentials, query or fragment", () => {
  assert.equal(acceptedBaseURL("http://localhost:8000"), "http://localhost:8000");
  assert.equal(acceptedBaseURL("http://127.0.0.1:8000/"), "http://127.0.0.1:8000");
  for (const bad of ["http://api.example.com", "ftp://x.example", "https://u:p@x.example", "https://x.example?k=1",
    "https://x.example#a", "javascript:alert(1)", "", null, "not a url"]) {
    assert.equal(acceptedBaseURL(bad), null, String(bad));
  }
});

test("a secret or service-role key is refused", () => {
  const payload = Buffer.from(JSON.stringify({ role: "service_role" })).toString("base64url");
  const serviceJWT = `eyJhbGciOiJIUzI1NiJ9.${payload}.sig`;
  const anonJWT = `eyJhbGciOiJIUzI1NiJ9.${Buffer.from(JSON.stringify({ role: "anon" })).toString("base64url")}.sig`;
  assert.equal(looksSecret("sb_secret_abc"), true);
  assert.equal(looksSecret(serviceJWT), true);
  assert.equal(looksSecret(anonJWT), false);
  assert.equal(looksSecret("sb_publishable_abc"), false);
  for (const key of ["sb_secret_abc", serviceJWT]) {
    const r = resolveConfig({ ...good, supabasePublishableKey: key }, null);
    assert.equal(r.ok, false);
    assert.ok(r.problems.some((p) => p.includes("secret")));
  }
});
