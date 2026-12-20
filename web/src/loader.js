// The dashboard's reads, with one rule: a reply is used only if the view that asked for it is still the current one.
// Every change of view (another shop, another screen, sign-out) increments `state.view`; each read captures it before
// its first request and drops its reply, success or failure, when it no longer matches. So a slow reply from shop X
// never lands on shop Y's screen (with Y's controls acting on X's data), and a slow job read never switches the shop
// back after the manager chose another. Dependencies are injected so the rule is tested without a DOM.
//
// For the page's loading states, a read that finishes for the current view records it: `state.landed` is the view whose
// screen data has arrived (or failed), and `state.failed` the view whose read failed. Until `landed` equals `view` the
// screen shows its skeleton; a stale reply records nothing.

import { ApiFailure, Paths } from "./api.js";
import * as M from "./manager.js";

export const PAGE_LIMIT = 100;
export const MAX_PAGES = 5;

/**
 * `state` is the page state (it must hold `view`); `call(request)` sends one request; `render()` redraws;
 * `selectWorkspace(workspace)` opens a shop; `currentRoute()` is the route on screen.
 */
export function createLoader({ state, call, render, selectWorkspace, currentRoute }) {
  /** A new view: every read begun before it is now stale. */
  function bump() {
    state.view += 1;
    return state.view;
  }

  async function allPages(request) {
    const items = [];
    let cursor;
    for (let page = 0; page < MAX_PAGES; page += 1) {
      const result = await call({ ...request, query: { ...(request.query || {}), limit: PAGE_LIMIT, cursor } });
      items.push(...result.items);
      cursor = result.next_cursor;
      if (!cursor) return { items, truncated: false };
    }
    return { items, truncated: true };
  }

  function show(error, operation, retry = null) {
    if (!(error instanceof ApiFailure)) error = new ApiFailure({ kind: "malformed" });
    if (error.kind === "unauthorized") return; // already signed out, with its message
    state.problem = M.problemFrom(error, operation);
    state.retry = retry;
    state.failed = state.view;
  }

  /** The current view's data has arrived (or failed): its skeleton gives way. */
  function land(view) {
    if (view === state.view) state.landed = view;
  }

  /** The shop's jobs, vehicles (for their names) and, for an owner, members; then the current screen's data. */
  async function loadShop() {
    const view = state.view;
    const ws = state.workspace;
    state.problem = null;
    render();
    try {
      const [jobs, vehicles, members] = await Promise.all([
        allPages({ path: Paths.jobs(ws.id) }),
        allPages({ path: Paths.vehicles(), workspace: ws.id, query: { include_archived: "true" } }),
        state.acc.canListMembers ? allPages({ path: Paths.members(ws.id) }) : Promise.resolve(null),
      ]);
      if (view !== state.view) return;
      state.jobs = jobs.items;
      state.jobsTruncated = jobs.truncated;
      state.vehicles = new Map(vehicles.items.map((v) => [v.id, v]));
      state.members = members ? members.items : null;
    } catch (error) {
      if (view !== state.view) return;
      show(error, "listJobs", () => loadShop());
      land(view);
      return render();
    }
    await loadScreen();
  }

  /** The current screen's own data. */
  async function loadScreen() {
    const view = state.view;
    const route = currentRoute();
    const ws = state.workspace;
    if (!ws || state.phase !== "ready") return render();
    if (route.screen === "job" || route.screen === "handoff") return openJob(route.jobID);
    try {
      if (route.screen === "overview") {
        const scan = M.jobsToScan(state.jobs);
        const pages = await Promise.all(scan.map((j) => call({ path: Paths.observations(j.id), query: { limit: PAGE_LIMIT } })));
        if (view !== state.view) return;
        state.observations = Object.fromEntries(scan.map((j, i) => [j.id, pages[i].items]));
      } else if (route.screen === "team" && state.acc.canSeeInvitations) {
        const invitations = (await allPages({ path: Paths.invitations(ws.id) })).items;
        if (view !== state.view) return;
        state.invitations = invitations;
      } else if (route.screen === "integrations") {
        const integrations = (await call({ path: Paths.integrations(ws.id) })).items;
        if (view !== state.view) return;
        state.integrations = integrations;
      }
    } catch (error) {
      if (view !== state.view) return;
      const operation = { overview: "observations", team: "invitations", integrations: "integrations" }[route.screen];
      show(error, operation ?? "listJobs", () => loadScreen());
    }
    land(view);
    render();
  }

  /** A job by its ID: from a link it may belong to another of the caller's shops, which is then selected. */
  async function openJob(jobID) {
    const view = state.view;
    try {
      const job = await call({ path: Paths.job(jobID) });
      if (view !== state.view) return;
      if (job.workspace_id !== state.workspace.id) {
        const other = state.workspaces.find((w) => w.id === job.workspace_id);
        if (other && M.dashboardAvailability(other).available) return selectWorkspace(other);
        state.job = null;
        state.problem = { message: "This job is not in a shop you manage here. Open it in the CARVIS iPhone app.", next: "none" };
        state.failed = view;
        land(view);
        return render();
      }
      const observations = (await allPages({ path: Paths.observations(job.id) })).items;
      if (view !== state.view) return;
      state.job = job;
      state.jobObservations = observations;
    } catch (error) {
      if (view !== state.view) return;
      state.job = null;
      show(error, "readJob", () => openJob(jobID));
    }
    land(view);
    render();
  }

  return { bump, allPages, show, loadShop, loadScreen, openJob };
}
