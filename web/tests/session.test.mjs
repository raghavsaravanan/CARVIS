import assert from "node:assert/strict";
import test from "node:test";

import { SESSION_KEY } from "../src/auth.js";
import { Session, SessionEnded } from "../src/session.js";
import { CONFIG, MemoryStorage, scriptedFetch } from "./helpers.mjs";

const tokens = (access, refresh = "r-" + access, expiresIn = 3600) =>
  [200, { access_token: access, refresh_token: refresh, expires_in: expiresIn }];

function make(replies, now = () => 1_000_000) {
  const storage = new MemoryStorage();
  const fetchFn = scriptedFetch(replies);
  return { storage, fetchFn, session: new Session({ config: CONFIG, fetchFn, storage, now }) };
}

test("sign-in keeps the session in the tab's storage only, and nothing else is stored", async () => {
  const { session, storage, fetchFn } = make([[200, {}], tokens("a1")]);
  await session.sendCode("m@example.com");
  const challenge = JSON.parse(fetchFn.seen[0].init.body).code_challenge;
  assert.match(challenge, /^[A-Za-z0-9_-]{43}$/);
  assert.equal(storage.length, 0, "the verifier is never stored");
  await session.verify("m@example.com", "123456");
  assert.equal(session.signedIn, true);
  assert.deepEqual(storage.keys(), [SESSION_KEY]);
  assert.equal(await session.accessToken(), "a1");
});

test("a failed code request or verification stores nothing", async () => {
  const { session, storage } = make([[429, {}], [400, {}]]);
  await assert.rejects(session.sendCode("m@example.com"), { kind: "rateLimited" });
  await assert.rejects(session.verify("m@example.com", "000000"), { kind: "rejected" });
  assert.equal(storage.length, 0);
  await assert.rejects(session.accessToken(), SessionEnded);
});

test("refresh a minute before expiry, once for concurrent requests", async () => {
  let now = 1_000_000;
  const { session, fetchFn } = make([tokens("a1", "r1", 100), tokens("a2", "r2")], () => now);
  await session.verify("m@example.com", "123456");
  now += 41_000; // 59 s left
  const [x, y] = await Promise.all([session.accessToken(), session.accessToken()]);
  assert.equal(x, "a2");
  assert.equal(y, "a2");
  assert.equal(fetchFn.seen.length, 2, "one verify, one refresh");
  assert.deepEqual(JSON.parse(fetchFn.seen[1].init.body), { refresh_token: "r1" });
  assert.equal(await session.accessToken(), "a2");
});

test("a rejected refresh ends the session and clears the tab", async () => {
  let now = 0;
  const { session, storage } = make([tokens("a1", "r1", 30), [400, {}]], () => now);
  await session.verify("m@example.com", "123456");
  await assert.rejects(session.accessToken(), SessionEnded);
  assert.equal(storage.length, 0);
});

test("an unreachable issuer keeps the session for a later try", async () => {
  const { session, storage } = make([tokens("a1", "r1", 30), new Error("offline"), [503, {}]]);
  await session.verify("m@example.com", "123456");
  await assert.rejects(session.accessToken(), { kind: "unavailable" });
  await assert.rejects(session.accessToken(), { kind: "unavailable" });
  assert.equal(session.signedIn, true);
  assert.equal(storage.length, 1);
});

test("sign-out clears everything first, then tells the issuer with the old token", async () => {
  const { session, storage, fetchFn } = make([tokens("a1"), new Error("offline")]);
  await session.verify("m@example.com", "123456");
  storage.setItem("carvis.web.workspace", "ws");
  await session.signOut();
  assert.equal(storage.length, 0);
  assert.equal(fetchFn.seen[1].init.headers.Authorization, "Bearer a1");
  await assert.rejects(session.accessToken(), SessionEnded);
});

test("a refresh that answers after sign-out never brings the session back", async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const storage = new MemoryStorage();
  const replies = [tokens("a1", "r1", 30)];
  const fetchFn = async (url, init) => {
    if (url.includes("grant_type=refresh_token")) {
      await gate;
      return { status: 200, text: async () => JSON.stringify({ access_token: "late", refresh_token: "r", expires_in: 3600 }) };
    }
    if (url.endsWith("/logout")) return { status: 204, text: async () => "" };
    const [status, body] = replies.shift();
    return { status, text: async () => JSON.stringify(body) };
  };
  const session = new Session({ config: CONFIG, fetchFn, storage, now: () => 0 });
  await session.verify("m@example.com", "123456");
  const pending = session.accessToken();
  await session.signOut();
  release();
  await assert.rejects(pending, SessionEnded);
  assert.equal(storage.length, 0);
  assert.equal(session.signedIn, false);
});
