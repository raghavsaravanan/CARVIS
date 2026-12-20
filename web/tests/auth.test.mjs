import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import {
  APP_CALLBACK, SESSION_KEY, base64URL, codeChallenge, codeRequest, isPlausibleEmail, loadSession, needsRefresh,
  newVerifier, normalizedCode, refreshRequest, saveSession, sessionFrom, signInText, signOutRequest, verifyRequest,
} from "../src/auth.js";
import { CONFIG, MemoryStorage } from "./helpers.mjs";

test("the code request matches the app's: no sign-up, a PKCE challenge, the app's callback", () => {
  const { url, init } = codeRequest(CONFIG, "m@example.com", "chal");
  assert.equal(url, `${CONFIG.supabaseURL}/auth/v1/otp?redirect_to=${encodeURIComponent(APP_CALLBACK)}`);
  assert.equal(init.method, "POST");
  assert.equal(init.headers.apikey, CONFIG.supabasePublishableKey);
  assert.equal(init.credentials, "omit");
  assert.deepEqual(JSON.parse(init.body),
    { email: "m@example.com", create_user: false, code_challenge: "chal", code_challenge_method: "s256" });
});

test("verify, refresh and sign-out requests", () => {
  assert.deepEqual(JSON.parse(verifyRequest(CONFIG, "m@example.com", "123456").init.body),
    { type: "email", email: "m@example.com", token: "123456" });
  const refresh = refreshRequest(CONFIG, "r1");
  assert.equal(refresh.url, `${CONFIG.supabaseURL}/auth/v1/token?grant_type=refresh_token`);
  assert.deepEqual(JSON.parse(refresh.init.body), { refresh_token: "r1" });
  const out = signOutRequest(CONFIG, "a1");
  assert.equal(out.init.headers.Authorization, "Bearer a1");
  assert.equal(out.url, `${CONFIG.supabaseURL}/auth/v1/logout`);
});

test("no token ever goes into a URL", () => {
  for (const { url } of [refreshRequest(CONFIG, "secret-refresh"), signOutRequest(CONFIG, "secret-access"),
    verifyRequest(CONFIG, "m@example.com", "123456")]) {
    assert.ok(!url.includes("secret") && !url.includes("123456") && !url.includes("m@example.com"));
  }
});

test("token responses become a session; anything else is a failure by status", () => {
  const s = sessionFrom(200, JSON.stringify({ access_token: "a", refresh_token: "r", expires_in: 3600 }), 1000);
  assert.deepEqual(s, { accessToken: "a", refreshToken: "r", expiresAt: 1000 + 3_600_000 });
  assert.throws(() => sessionFrom(400, "{}", 0), { kind: "rejected" });
  assert.throws(() => sessionFrom(429, "{}", 0), { kind: "rateLimited" });
  assert.throws(() => sessionFrom(503, "{}", 0), { kind: "unavailable" });
  assert.throws(() => sessionFrom(200, "nope", 0), { kind: "malformed" });
  assert.throws(() => sessionFrom(200, JSON.stringify({ access_token: "", refresh_token: "r", expires_in: 1 }), 0),
    { kind: "malformed" });
  assert.throws(() => sessionFrom(200, JSON.stringify({ access_token: "a", refresh_token: "r", expires_in: 0 }), 0),
    { kind: "malformed" });
});

test("refresh a minute early", () => {
  assert.equal(needsRefresh({ expiresAt: 100_000 }, 39_999), false);
  assert.equal(needsRefresh({ expiresAt: 100_000 }, 40_001), true);
});

test("PKCE: RFC 7636 appendix B vector and a fresh 43-character verifier", async () => {
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  assert.equal(await codeChallenge(verifier), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  const fresh = newVerifier();
  assert.match(fresh, /^[A-Za-z0-9_-]{43}$/);
  assert.notEqual(fresh, newVerifier());
  assert.equal(base64URL(createHash("sha256").update("x").digest()), createHash("sha256").update("x").digest("base64url"));
});

test("input rules as the app's", () => {
  assert.equal(isPlausibleEmail(" m@example.com "), true);
  for (const bad of ["m@", "@example.com", "m@example", "m@@example.com", "m @example.com", "m@.example.com", "m@example."]) {
    assert.equal(isPlausibleEmail(bad), false, bad);
  }
  assert.equal(normalizedCode(" 123 456 "), "123456");
  assert.equal(normalizedCode("12345678"), "12345678");
  for (const bad of ["12345", "123456789", "12345a", "１２３４５６"]) assert.equal(normalizedCode(bad), null, bad);
});

test("sign-in copy by failure", () => {
  assert.match(signInText({ kind: "rejected" }, true), /cannot sign in/);
  assert.match(signInText({ kind: "rejected" }, false), /code did not work/);
  assert.match(signInText({ kind: "rateLimited" }, false), /Too many/);
  assert.match(signInText(null, true), /unavailable/);
});

test("the stored session: saved, read back, and anything malformed is dropped", () => {
  const storage = new MemoryStorage();
  assert.equal(loadSession(storage), null);
  saveSession(storage, { accessToken: "a", refreshToken: "r", expiresAt: 5, extra: "dropped" });
  assert.deepEqual(loadSession(storage), { accessToken: "a", refreshToken: "r", expiresAt: 5 });
  assert.deepEqual(Object.keys(JSON.parse(storage.getItem(SESSION_KEY))).sort(), ["accessToken", "expiresAt", "refreshToken"]);
  storage.setItem(SESSION_KEY, "{not json");
  assert.equal(loadSession(storage), null);
  assert.equal(storage.getItem(SESSION_KEY), null);
  storage.setItem(SESSION_KEY, JSON.stringify({ accessToken: "a", refreshToken: "", expiresAt: 5 }));
  assert.equal(loadSession(storage), null);
});
