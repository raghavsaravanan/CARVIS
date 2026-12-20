import assert from "node:assert/strict";
import test from "node:test";

import { createLoader } from "../src/loader.js";
import * as M from "../src/manager.js";

const X = "11111111-1111-1111-1111-111111111111";
const Y = "22222222-2222-2222-2222-222222222222";
const JOB_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
const shop = (id, name) => ({ id, kind: "shop", name, role: "owner", simulated: false, demonstration: false });

/** A page with two shops on X, and a `call` whose replies are released by hand, per path. */
function page(route) {
  const state = {
    view: 0, phase: "ready", workspace: shop(X, "Shop X"), workspaces: [shop(X, "Shop X"), shop(Y, "Shop Y")],
    acc: M.access("me", "owner", "real"), jobs: [], invitations: null, integrations: null, observations: {},
    job: null, jobObservations: null, problem: null, retry: null,
  };
  const waiting = [];
  const call = (request) => new Promise((resolve, reject) => waiting.push({ path: request.path, resolve, reject }));
  const selected = [];
  const loader = createLoader({ state, call, render: () => {}, currentRoute: () => route.current,
    selectWorkspace: (w) => selected.push(w.id) });
  /** The manager switches to shop Y, as app.js does: a new view first. */
  const switchToY = () => {
    loader.bump();
    Object.assign(state, { workspace: shop(Y, "Shop Y"), invitations: null, integrations: null, job: null });
  };
  const reply = async (path, body) => {
    const i = waiting.findIndex((w) => w.path === path);
    assert.notEqual(i, -1, `a request for ${path}`);
    waiting.splice(i, 1)[0].resolve(body);
    await new Promise((r) => setImmediate(r));
  };
  const fail = async (path) => {
    const i = waiting.findIndex((w) => w.path === path);
    waiting.splice(i, 1)[0].reject(Object.assign(new Error("x"), { kind: "unavailable", retryable: true }));
    await new Promise((r) => setImmediate(r));
  };
  return { state, loader, switchToY, reply, fail, selected, waiting };
}

const invitation = (ws) => ({ id: "inv-" + ws, workspace_id: ws, status: "pending" });

test("scenario A: shop X's slow invitations never land on shop Y's Team screen", async () => {
  const route = { current: { screen: "team" } };
  const p = page(route);
  const loading = p.loader.loadScreen();
  p.switchToY();
  await p.reply(`/v1/workspaces/${X}/invitations`, { items: [invitation(X)], next_cursor: null });
  await loading;
  assert.equal(p.state.invitations, null, "X's invitations are dropped");
  const loadingY = p.loader.loadScreen();
  await p.reply(`/v1/workspaces/${Y}/invitations`, { items: [invitation(Y)], next_cursor: null });
  await loadingY;
  assert.deepEqual(p.state.invitations.map((i) => i.workspace_id), [Y]);
});

test("a stale failure shows no problem on the new view", async () => {
  const p = page({ current: { screen: "team" } });
  const loading = p.loader.loadScreen();
  p.switchToY();
  await p.fail(`/v1/workspaces/${X}/invitations`);
  await loading;
  assert.equal(p.state.problem, null);
  assert.equal(p.state.retry, null);
});

test("integrations: a slow reply for X is dropped after switching to Y", async () => {
  const p = page({ current: { screen: "integrations" } });
  const loading = p.loader.loadScreen();
  p.switchToY();
  await p.reply(`/v1/workspaces/${X}/integrations`, { items: [{ id: "shop_system", status: "not_connected", simulated: false }] });
  await loading;
  assert.equal(p.state.integrations, null);
});

test("a screen change also drops the old screen's reply", async () => {
  const route = { current: { screen: "integrations" } };
  const p = page(route);
  const loading = p.loader.loadScreen();
  p.loader.bump(); // hashchange
  route.current = { screen: "team" };
  await p.reply(`/v1/workspaces/${X}/integrations`, { items: [] });
  await loading;
  assert.equal(p.state.integrations, null);
});

test("scenario B: a slow job read never switches back to the shop the manager left", async () => {
  const p = page({ current: { screen: "job", jobID: JOB_A } });
  p.state.workspace = shop(Y, "Shop Y"); // the link opened while Y was open; the job is in X
  const loading = p.loader.loadScreen();
  p.loader.bump(); // the manager chose another shop (or screen) meanwhile
  await p.reply(`/v1/jobs/${JOB_A}`, { id: JOB_A, workspace_id: X });
  await loading;
  assert.deepEqual(p.selected, [], "no selectWorkspace from a stale reply");
  assert.equal(p.state.job, null);
});

test("scenario B, current: a job link from another of the manager's shops opens that shop", async () => {
  const p = page({ current: { screen: "job", jobID: JOB_A } });
  p.state.workspace = shop(Y, "Shop Y");
  const loading = p.loader.loadScreen();
  await p.reply(`/v1/jobs/${JOB_A}`, { id: JOB_A, workspace_id: X });
  await loading;
  assert.deepEqual(p.selected, [X]);
});

test("a job read whose observations answer after a switch sets nothing", async () => {
  const p = page({ current: { screen: "job", jobID: JOB_A } });
  const loading = p.loader.loadScreen();
  await p.reply(`/v1/jobs/${JOB_A}`, { id: JOB_A, workspace_id: X });
  p.switchToY();
  await p.reply(`/v1/jobs/${JOB_A}/observations`, { items: [{ id: "o1" }], next_cursor: null });
  await loading;
  assert.equal(p.state.job, null);
  assert.equal(p.state.jobObservations, null);
});

test("shop data: X's jobs never replace Y's", async () => {
  const p = page({ current: { screen: "jobs" } });
  const loading = p.loader.loadShop();
  p.switchToY();
  await p.reply(`/v1/workspaces/${X}/jobs`, { items: [{ id: "x-job" }], next_cursor: null });
  await p.reply("/v1/vehicles", { items: [], next_cursor: null });
  await p.reply(`/v1/workspaces/${X}/members`, { items: [], next_cursor: null });
  await loading;
  assert.deepEqual(p.state.jobs, []);
});

test("loading states: a view's skeleton gives way only when its own read lands; a stale reply records nothing", async () => {
  const route = { current: { screen: "team" } };
  const p = page(route);
  const loading = p.loader.loadScreen();
  assert.notEqual(p.state.landed, p.state.view, "loading: not landed");
  p.switchToY();
  await p.reply(`/v1/workspaces/${X}/invitations`, { items: [invitation(X)], next_cursor: null });
  await loading;
  assert.notEqual(p.state.landed, p.state.view, "X's late reply does not end Y's loading");
  const loadingY = p.loader.loadScreen();
  await p.fail(`/v1/workspaces/${Y}/invitations`);
  await loadingY;
  assert.equal(p.state.landed, p.state.view, "a failure lands too, so the error shows instead of a skeleton");
  assert.equal(p.state.failed, p.state.view, "and it is recorded as this view's failed read");
});
