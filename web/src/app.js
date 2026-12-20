// The dashboard's page: state, rendering and the requests it sends. The rules live in the tested modules (auth,
// session, api, manager, links); this file wires them to the DOM. Text is always set with textContent, never parsed
// as HTML. Nothing here logs a request, a response or a token.

import defaults from "../config.js";
import { ApiFailure, Paths, send } from "./api.js";
import { AuthFailure, isPlausibleEmail, normalizedCode, signInText } from "./auth.js";
import { resolveConfig } from "./config.js";
import { appJobLink, parseRoute, routeHash, webJobLink } from "./links.js";
import * as M from "./manager.js";
import { Session, SessionEnded } from "./session.js";

const WORKSPACE_KEY = "carvis.web.workspace";
const PAGE_LIMIT = 100;
const MAX_PAGES = 5;

const state = {
  config: null,
  session: null,
  phase: "loading", // loading | signedOut | awaitingCode | busy | choose | ready | unavailable | configProblem
  signInMessage: null,
  email: "",
  me: null,
  workspaces: [],
  workspace: null,
  acc: null,
  members: null,
  vehicles: new Map(),
  jobs: [],
  jobsTruncated: false,
  observations: {},
  invitations: null,
  integrations: null,
  job: null,
  jobObservations: null,
  created: null, // a just-created invitation: held in memory until dismissed, never stored
  problem: null,
  retry: null,
  gate: new M.WriteGate(),
  loads: 0,
};

const root = document.getElementById("app");

// --- elements --------------------------------------------------------------------------------------------------------

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2).toLowerCase(), value);
    else if (name === "class") node.className = value;
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function button(label, onClick, { kind = "secondary", disabled = false } = {}) {
  return h("button", { type: "button", class: `button ${kind}`, onClick, disabled: disabled || state.gate.isSending },
    label);
}

function card(title, ...lines) {
  return h("section", { class: "card" }, h("h3", {}, title), ...lines);
}

function table(headers, rows) {
  return h("table", {}, h("thead", {}, h("tr", {}, headers.map((t) => h("th", { scope: "col" }, t)))),
    h("tbody", {}, rows));
}

function problemBanner() {
  if (!state.problem) return null;
  const retry = state.retry && state.problem.next === "retry" ? button("Try again", state.retry) : null;
  return h("div", { class: "problem", role: "alert" }, h("p", {}, state.problem.message), retry);
}

// --- requests --------------------------------------------------------------------------------------------------------

/** One request, sent once. A session that ended signs out; an unreachable issuer is a transport failure. */
async function call(request) {
  let token;
  try {
    token = await state.session.accessToken();
  } catch (error) {
    if (error instanceof SessionEnded) {
      await signOut(M.problemFrom({ kind: "unauthorized" }).message);
      throw new ApiFailure({ kind: "unauthorized", status: 401 });
    }
    throw new ApiFailure({ kind: "transport", retryable: true });
  }
  try {
    return await send(window.fetch.bind(window), state.config.apiBaseURL, request, token);
  } catch (error) {
    if (error instanceof ApiFailure && error.kind === "unauthorized") {
      await signOut(M.problemFrom(error).message);
    }
    throw error;
  }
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
}

// --- sign-in ---------------------------------------------------------------------------------------------------------

async function sendCode(email) {
  if (!isPlausibleEmail(email)) {
    state.signInMessage = "Enter the email address of your CARVIS account.";
    return render();
  }
  state.email = email.trim();
  state.phase = "busy";
  render();
  try {
    await state.session.sendCode(state.email);
    state.phase = "awaitingCode";
    state.signInMessage = null;
  } catch (failure) {
    state.phase = "signedOut";
    state.signInMessage = signInText(failure instanceof AuthFailure ? failure : null, true);
  }
  render();
}

async function verify(text) {
  const code = normalizedCode(text);
  if (!code) {
    state.signInMessage = "The code is the 6 to 8 digits in the email.";
    return render();
  }
  state.phase = "busy";
  render();
  try {
    await state.session.verify(state.email, code);
  } catch (failure) {
    state.phase = "awaitingCode";
    state.signInMessage = signInText(failure instanceof AuthFailure ? failure : null, false);
    return render();
  }
  state.signInMessage = null;
  await loadAccount();
}

async function signOut(message = null) {
  state.gate.reset();
  Object.assign(state, {
    phase: "signedOut", signInMessage: message, email: "", me: null, workspaces: [], workspace: null, acc: null,
    members: null, vehicles: new Map(), jobs: [], observations: {}, invitations: null, integrations: null, job: null,
    jobObservations: null, created: null, problem: null, retry: null,
  });
  await state.session.signOut();
  render();
}

// --- account and shop ------------------------------------------------------------------------------------------------

async function loadAccount() {
  state.phase = "loading";
  render();
  try {
    state.me = await call({ path: Paths.me() });
    state.workspaces = (await allPages({ path: Paths.workspaces() })).items;
  } catch (error) {
    if (state.phase === "signedOut") return;
    state.phase = "signedOut";
    state.signInMessage = "CARVIS is unavailable right now. Try again shortly.";
    await state.session.signOut();
    return render();
  }
  const saved = sessionStorage.getItem(WORKSPACE_KEY);
  const available = state.workspaces.filter((w) => M.dashboardAvailability(w).available);
  const chosen = available.find((w) => w.id === saved) ?? (available.length === 1 ? available[0] : null);
  if (chosen) return selectWorkspace(chosen);
  state.phase = "choose";
  render();
}

async function selectWorkspace(workspace) {
  const availability = M.dashboardAvailability(workspace);
  state.gate.reset();
  Object.assign(state, { workspace, created: null, problem: null, retry: null, job: null, jobObservations: null,
    invitations: null, integrations: null, members: null, observations: {} });
  if (!availability.available) {
    state.phase = "unavailable";
    return render();
  }
  sessionStorage.setItem(WORKSPACE_KEY, workspace.id);
  state.acc = M.access(state.me?.id, workspace.role, M.shopKind(workspace));
  state.phase = "ready";
  await loadShop();
}

function chooseShop() {
  sessionStorage.removeItem(WORKSPACE_KEY);
  state.gate.reset();
  Object.assign(state, { workspace: null, acc: null, phase: "choose", problem: null, retry: null, created: null });
  location.hash = "#/overview";
  render();
}

/** The shop's jobs, vehicles (for their names) and, for an owner, members; then the current screen's data. */
async function loadShop() {
  const load = ++state.loads;
  const ws = state.workspace;
  state.problem = null;
  render();
  try {
    const [jobs, vehicles, members] = await Promise.all([
      allPages({ path: Paths.jobs(ws.id) }),
      allPages({ path: Paths.vehicles(), workspace: ws.id, query: { include_archived: "true" } }),
      state.acc.canListMembers ? allPages({ path: Paths.members(ws.id) }) : Promise.resolve(null),
    ]);
    if (load !== state.loads) return;
    state.jobs = jobs.items;
    state.jobsTruncated = jobs.truncated;
    state.vehicles = new Map(vehicles.items.map((v) => [v.id, v]));
    state.members = members ? members.items : null;
  } catch (error) {
    if (load !== state.loads) return;
    show(error, "listJobs", () => loadShop());
    return render();
  }
  await loadScreen();
}

async function loadScreen() {
  const route = parseRoute(location.hash);
  const ws = state.workspace;
  if (!ws || state.phase !== "ready") return render();
  try {
    if (route.screen === "overview") {
      const scan = M.jobsToScan(state.jobs);
      const pages = await Promise.all(scan.map((j) => call({ path: Paths.observations(j.id), query: { limit: PAGE_LIMIT } })));
      state.observations = Object.fromEntries(scan.map((j, i) => [j.id, pages[i].items]));
    } else if (route.screen === "team" && state.acc.canSeeInvitations) {
      state.invitations = (await allPages({ path: Paths.invitations(ws.id) })).items;
    } else if (route.screen === "integrations") {
      state.integrations = (await call({ path: Paths.integrations(ws.id) })).items;
    } else if (route.screen === "job" || route.screen === "handoff") {
      await openJob(route.jobID);
      return;
    }
  } catch (error) {
    const operation = { overview: "observations", team: "invitations", integrations: "integrations" }[route.screen];
    show(error, operation ?? "listJobs", () => loadScreen());
  }
  render();
}

/** A job by its ID: from a link it may belong to another of the caller's shops, which is then selected. */
async function openJob(jobID) {
  try {
    const job = await call({ path: Paths.job(jobID) });
    if (job.workspace_id !== state.workspace.id) {
      const other = state.workspaces.find((w) => w.id === job.workspace_id);
      if (other && M.dashboardAvailability(other).available) return selectWorkspace(other);
      state.job = null;
      state.problem = { message: "This job is not in a shop you manage here. Open it in the CARVIS iPhone app.", next: "none" };
      return render();
    }
    state.job = job;
    state.jobObservations = (await allPages({ path: Paths.observations(job.id) })).items;
  } catch (error) {
    state.job = null;
    show(error, "readJob", () => openJob(jobID));
  }
  render();
}

// --- writes (one at a time, never resent by themselves) --------------------------------------------------------------

async function write(name, operation, request, { confirmText, onDone, onReload }) {
  if (confirmText && !window.confirm(confirmText)) return;
  if (!state.gate.begin(name)) return;
  state.problem = null;
  state.retry = null;
  render();
  try {
    const result = await call(request);
    if (!state.gate.succeed(name)) return;
    await onDone(result);
  } catch (error) {
    if (error instanceof ApiFailure && error.kind === "unauthorized") return;
    const problem = M.problemFrom(error instanceof ApiFailure ? error : new ApiFailure({ kind: "malformed" }), operation);
    if (!state.gate.fail(name, problem)) return;
    state.problem = problem;
    // "Try again" sends the same request once more, on the manager's press, without asking again.
    state.retry = state.gate.canRetry(name) ? () => write(name, operation, request, { onDone, onReload }) : null;
    if (problem.next === "reload" && onReload) await onReload();
    if (problem.next === "leave") location.hash = "#/jobs";
  }
  render();
}

function replaceJob(job) {
  state.jobs = state.jobs.map((j) => (j.id === job.id ? job : j));
  if (state.job?.id === job.id) state.job = job;
}

function assign(job, assigneeID) {
  const name = assigneeID ? M.assigneeText(assigneeID, state.acc.userID, state.members) : "nobody";
  write(`job:${job.id}`, "assign", { method: "PATCH", path: Paths.job(job.id),
    body: { version: job.version, assignee_user_id: assigneeID } }, {
    confirmText: assigneeID ? `Assign “${job.title}” to ${name}?` : `Unassign “${job.title}”?`,
    onDone: async (updated) => replaceJob(updated),
    onReload: () => openJob(job.id),
  });
}

function cancelJob(job) {
  write(`job:${job.id}`, "cancel", { method: "PATCH", path: Paths.job(job.id),
    body: { version: job.version, status: "cancelled" } }, {
    confirmText: `Cancel “${job.title}”? A cancelled job cannot be started or completed.`,
    onDone: async (updated) => replaceJob(updated),
    onReload: () => openJob(job.id),
  });
}

function acknowledge(observation) {
  write(`observation:${observation.id}`, "acknowledge", { method: "POST", path: Paths.acknowledge(observation.id) }, {
    confirmText: `Acknowledge this observation?\n\n${M.AUTHORIZATION_NOTE}`,
    onDone: async (updated) => {
      const swap = (list) => list?.map((o) => (o.id === updated.id ? updated : o));
      state.jobObservations = swap(state.jobObservations);
      for (const id of Object.keys(state.observations)) state.observations[id] = swap(state.observations[id]);
    },
    onReload: () => loadScreen(),
  });
}

function createInvitation() {
  const ws = state.workspace;
  // No Idempotency-Key exists for this route, so it is never resent: an unanswered create may have made one.
  write(`invite:${ws.id}`, "invite", { method: "POST", path: Paths.invitations(ws.id) }, {
    confirmText: `Create an invitation to ${ws.name}?\n\n${M.invitationScope(state.acc.kind, ws.name)}`,
    onDone: async (created) => {
      state.created = created;
      state.invitations = [created, ...(state.invitations ?? []).filter((i) => i.id !== created.id)];
    },
    onReload: async () => {
      try {
        state.invitations = (await allPages({ path: Paths.invitations(ws.id) })).items;
      } catch {
        // the problem already shown says to check the list
      }
    },
  });
}

function revoke(invitation) {
  write(`invitation:${invitation.id}`, "revoke", { method: "DELETE", path: Paths.invitation(invitation.id) }, {
    confirmText: "Revoke this invitation? It will stop working at once.",
    onDone: async (updated) => {
      state.invitations = state.invitations.map((i) => (i.id === updated.id ? updated : i));
    },
    onReload: () => loadScreen(),
  });
}

// --- screens ---------------------------------------------------------------------------------------------------------

function signInScreen() {
  const awaiting = state.phase === "awaitingCode";
  const busy = state.phase === "busy";
  const input = awaiting
    ? h("input", { id: "code", name: "code", inputmode: "numeric", autocomplete: "one-time-code", required: true })
    : h("input", { id: "email", name: "email", type: "email", autocomplete: "email", required: true, value: state.email });
  const form = h("form", {
    class: "signin",
    onSubmit: (event) => {
      event.preventDefault();
      if (busy) return;
      if (awaiting) verify(input.value);
      else sendCode(input.value);
    },
  },
  h("label", { for: input.id }, awaiting ? "Code from the email" : "Email address"), input,
  h("button", { type: "submit", class: "button primary", disabled: busy }, busy ? "Please wait…" : awaiting ? "Sign in" : "Email me a code"));
  return h("main", { class: "centered" },
    h("div", { class: "panel" },
      h("p", { class: "wordmark dark" }, "CARVIS"),
      h("h1", {}, "Manager dashboard"),
      h("p", { class: "muted" }, awaiting
        ? `Enter the code CARVIS emailed to ${state.email}. The link in that email opens the CARVIS iPhone app, not this page.`
        : "Sign in with the email address of your CARVIS account. Accounts are set up for you; this page creates none."),
      state.signInMessage ? h("p", { class: "problem", role: "alert" }, state.signInMessage) : null,
      form,
      awaiting ? button("Use another address", () => { state.phase = "signedOut"; state.signInMessage = null; render(); }) : null));
}

function chooseScreen() {
  const rows = state.workspaces.map((w) => {
    const availability = M.dashboardAvailability(w);
    const label = M.shopLabel(M.shopKind(w));
    return h("li", { class: "choice" },
      h("div", {}, h("strong", {}, w.name), label ? h("span", { class: "badge" }, label) : null,
        h("p", { class: "muted" }, w.kind === "personal" ? "Personal workspace" : M.roleTitle(w.role)),
        availability.available ? null : h("p", { class: "muted" }, availability.message)),
      availability.available ? button("Open", () => selectWorkspace(w), { kind: "primary" }) : h("span", { class: "muted" }, "Not available"));
  });
  const none = !state.workspaces.some((w) => M.dashboardAvailability(w).available);
  return h("main", { class: "centered" },
    h("div", { class: "panel wide" },
      h("p", { class: "wordmark dark" }, "CARVIS"),
      h("h1", {}, "Choose a shop"),
      none ? h("p", { class: "problem", role: "status" }, "Not available. The manager dashboard is for a shop's owners and managers, and none of your workspaces is one you manage.") : null,
      h("ul", { class: "choices" }, rows),
      button("Sign out", () => signOut())));
}

function unavailableScreen() {
  return h("main", { class: "centered" },
    h("div", { class: "panel" },
      h("p", { class: "wordmark dark" }, "CARVIS"),
      h("h1", {}, "Not available"),
      h("p", {}, M.dashboardAvailability(state.workspace).message),
      button("Choose another shop", chooseShop), " ", button("Sign out", () => signOut())));
}

function sidebar(route) {
  const ws = state.workspace;
  const label = M.shopLabel(state.acc.kind);
  const nav = [["overview", "Overview"], ["jobs", "Jobs"], ["team", "Team"], ["integrations", "Integrations"], ["settings", "Settings"]];
  const current = route.screen === "job" || route.screen === "handoff" ? "jobs" : route.screen;
  const who = state.me?.display_name || state.me?.email || "Signed in";
  return h("aside", { class: "sidebar" },
    h("p", { class: "wordmark" }, "CARVIS"),
    h("p", { class: "shop" }, ws.name),
    h("p", { class: "shop-kind" }, label ?? "Shop"),
    h("nav", { "aria-label": "Dashboard" }, nav.map(([screen, title]) =>
      h("a", { href: routeHash({ screen }), class: current === screen ? "current" : null,
        "aria-current": current === screen ? "page" : null }, title))),
    h("p", { class: "who" }, `${who} · ${M.roleTitle(ws.role)}`));
}

function header(title, subtitle) {
  return [h("h1", {}, title), subtitle ? h("p", { class: "muted subtitle" }, subtitle) : null];
}

function simulatedNote() {
  return M.isSimulated(state.acc.kind)
    ? h("p", { class: "simulated", role: "note" }, `${M.shopLabel(state.acc.kind)}. ${M.SIMULATED_NOTE}`) : null;
}

function jobRow(job) {
  return h("tr", {},
    h("td", {}, h("a", { href: routeHash({ screen: "job", jobID: job.id }) }, M.jobTitle(job))),
    h("td", {}, M.vehicleText(state.vehicles.get(job.vehicle_id))),
    h("td", {}, M.assigneeText(job.assignee_user_id, state.acc.userID, state.members)),
    h("td", {}, M.statusTitle(job.status), job.simulated ? h("span", { class: "badge" }, "Simulated") : null));
}

function jobTable(jobs, empty) {
  if (!jobs.length) return h("p", { class: "muted" }, empty);
  return table(["Job", "Vehicle", "Assigned to", "Status"], jobs.map(jobRow));
}

function overviewScreen() {
  const o = M.overview(state.jobs, state.observations);
  const groups = M.jobGroups(state.jobs);
  return [
    ...header("Shop overview", `${state.workspace.name}${M.isSimulated(state.acc.kind) ? " · Simulated workspace" : ""}`),
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("strong", {}, String(o.inProgress)), h("span", {}, "Jobs in progress")),
      h("div", { class: "stat" }, h("strong", {}, String(o.attention.length)), h("span", {}, "Needs review")),
      h("div", { class: "stat" }, h("strong", {}, String(o.completed)), h("span", {}, "Completed"))),
    h("h2", {}, "Needs attention"),
    o.attention.length
      ? o.attention.map(({ job, observation }) => h("a", { class: "card link", href: routeHash({ screen: "job", jobID: job.id }) },
        h("h3", {}, M.jobTitle(job)),
        h("p", {}, M.observationText(observation)),
        h("p", { class: "accent" }, `${M.observationStatus(observation)} · ${M.assigneeText(observation.author_user_id, state.acc.userID, state.members)} · ${observation.created_at}`)))
      : h("p", { class: "muted" }, "No observation is waiting for review in the open jobs."),
    h("h2", {}, "Active jobs"),
    jobTable([...groups.inProgress, ...groups.upcoming], "No job is in progress or upcoming."),
  ];
}

function jobsScreen() {
  const g = M.jobGroups(state.jobs);
  return [
    ...header("Jobs", `All jobs of ${state.workspace.name}${M.isSimulated(state.acc.kind) ? " · Simulated data" : ""}`),
    state.jobsTruncated ? h("p", { class: "muted" }, `Only the first ${PAGE_LIMIT * MAX_PAGES} jobs are shown.`) : null,
    h("h2", {}, "In progress"), jobTable(g.inProgress, "None."),
    h("h2", {}, "Upcoming"), jobTable(g.upcoming, "None."),
    h("h2", {}, "Completed"), jobTable(g.completed, "None."),
    h("h2", {}, "Cancelled"), jobTable(g.cancelled, "None."),
    h("p", { class: "muted" }, "New jobs are started from the CARVIS iPhone app. Assign or cancel a job from its page."),
  ];
}

function jobScreen() {
  const job = state.job;
  if (!job) return header("Job", null);
  const vehicle = state.vehicles.get(job.vehicle_id);
  const acc = state.acc;
  const times = [job.started_at ? `Started ${job.started_at}` : null, job.completed_at ? `Completed ${job.completed_at}` : null]
    .filter(Boolean).join(" · ");
  const choices = M.assigneeChoices(acc, state.members);
  const select = h("select", { id: "assignee", "aria-label": "Assign to" },
    choices.map((c) => h("option", { value: c.id ?? "", selected: (c.id ?? null) === (job.assignee_user_id ?? null) }, c.title)));
  const summary = M.summaryText(job);
  return [
    ...header(M.jobTitle(job), `${M.vehicleText(vehicle)} · ${M.assigneeText(job.assignee_user_id, acc.userID, state.members)}`),
    h("div", { class: "cards" },
      card("Vehicle", h("p", {}, M.vehicleText(vehicle)), vehicle?.vin ? h("p", { class: "muted" }, `VIN ${vehicle.vin}`) : null,
        job.simulated ? h("p", { class: "accent" }, "Simulated vehicle") : null),
      card("Job status", h("p", {}, [M.statusTitle(job.status), times].filter(Boolean).join(" · ")),
        h("p", { class: "accent" }, job.simulated ? "Simulated job · not synchronized anywhere" : "Kept in CARVIS only · no shop system connected"))),
    summary ? card("Completion summary", h("p", { class: "quote" }, summary)) : null,
    M.canChangeJob(acc, job) ? h("section", { class: "card" },
      h("h3", {}, "Assignment"),
      M.assigneeLimitNote(acc) ? h("p", { class: "muted" }, M.assigneeLimitNote(acc)) : null,
      h("div", { class: "row" }, select,
        button(state.gate.inFlight === `job:${job.id}` ? "Saving…" : "Save assignment", () => {
          const value = select.value || null;
          if (value === (job.assignee_user_id ?? null)) return;
          assign(job, value);
        }, { kind: "primary" }),
        button("Cancel job", () => cancelJob(job), { kind: "danger" }))) : null,
    h("h2", {}, "Observations"),
    h("p", { class: "muted" }, M.REVIEW_NOTE),
    (state.jobObservations ?? []).length
      ? state.jobObservations.map((o) => h("section", { class: "card" },
        h("h3", {}, `${o.created_at} · ${M.assigneeText(o.author_user_id, acc.userID, state.members)}`),
        h("p", { class: "quote" }, M.observationText(o)),
        h("p", { class: "accent" }, M.observationStatus(o), o.acknowledged_by
          ? ` by ${M.assigneeText(o.acknowledged_by, acc.userID, state.members)}. Additional work not authorized.` : ""),
        !o.acknowledged_by && acc.canAcknowledge
          ? button(state.gate.inFlight === `observation:${o.id}` ? "Acknowledging…" : "Acknowledge", () => acknowledge(o))
          : null))
      : h("p", { class: "muted" }, "No observation was sent for this job."),
    h("p", {}, h("a", { class: "button secondary", href: routeHash({ screen: "handoff", jobID: job.id }) }, "Continue on iPhone")),
  ];
}

function handoffScreen() {
  const job = state.job;
  if (!job) return header("Continue on your iPhone", null);
  const app = appJobLink(job.id);
  const web = webJobLink(location.origin, job.id);
  const copy = (text, what) => navigator.clipboard?.writeText(text).then(
    () => { state.problem = { message: `${what} copied.`, next: "none" }; render(); },
    () => { state.problem = { message: "Copying is not available here. Select the link and copy it.", next: "none" }; render(); });
  return [
    ...header("Continue on your iPhone", `${M.jobTitle(job)} · ${M.vehicleText(state.vehicles.get(job.vehicle_id))}`),
    card("Open CARVIS on the iPhone",
      h("p", {}, "Voice, the VIN camera and Bay Mode are in the CARVIS iPhone app."),
      h("p", {}, "The app link opens CARVIS on an iPhone where it is installed. It holds only this job's ID: after you sign in there, CARVIS shows the job if your account may see it.")),
    card("Job links",
      h("p", {}, h("code", {}, app)), button("Copy app link", () => copy(app, "App link")),
      web ? h("p", {}, h("code", {}, web)) : null, web ? button("Copy dashboard link", () => copy(web, "Dashboard link")) : null,
      h("p", { class: "muted" }, "No sign-in, email or other personal data is in either link. CARVIS does not send links: share them yourself.")),
    h("p", {}, h("a", { href: routeHash({ screen: "job", jobID: job.id }) }, "Back to the job")),
  ];
}

function teamScreen() {
  const acc = state.acc;
  const ws = state.workspace;
  const members = acc.canListMembers
    ? table(["Name", "Email", "Role"], (state.members ?? []).map((m) =>
      h("tr", {}, h("td", {}, m.user_id === acc.userID ? "You" : M.memberName(m)), h("td", {}, m.email ?? "Not shown"),
        h("td", {}, M.roleTitle(m.role)))))
    : h("p", { class: "muted" }, "Only an owner of this shop can see its team list.");
  let invitations;
  if (!acc.canSeeInvitations) {
    invitations = h("p", { class: "muted" }, M.invitationsUnavailableReason(acc.kind) ?? "Invitations are not available to your role.");
  } else {
    invitations = [
      h("p", { class: "muted" }, `${M.invitationScope(acc.kind, ws.name)} Each invitation works once and expires after 7 days. Membership is granted only when the invited person signs in and accepts it.`),
      state.created ? h("section", { class: "card highlight", role: "status" },
        h("h3", {}, "Invitation created: share it now"),
        h("p", {}, "This code is shown once. CARVIS keeps only a fingerprint of it and sends nothing: share it yourself."),
        h("p", {}, "Link: ", h("code", {}, state.created.link)),
        h("p", {}, "Code: ", h("code", {}, state.created.token)),
        h("p", { class: "muted" }, `Expires ${state.created.expires_at}.${state.created.simulated ? " Simulated shop: it admits only to this shop." : ""}`),
        button("Done, hide the code", () => { state.created = null; render(); })) : null,
      h("p", {}, button(state.gate.inFlight === `invite:${ws.id}` ? "Creating…" : "Create invitation", createInvitation, { kind: "primary" })),
      table(["Created", "Expires", "Status", ""], (state.invitations ?? []).map((i) =>
        h("tr", {}, h("td", {}, i.created_at), h("td", {}, i.expires_at), h("td", {}, M.invitationTitle(i.status)),
          h("td", {}, M.canRevoke(i) ? button("Revoke", () => revoke(i), { kind: "danger" }) : "")))),
    ];
  }
  return [
    ...header("Team & invitations", `People and access for ${ws.name}`),
    h("h2", {}, "Members"), members,
    h("h2", {}, "Invitations"), invitations,
    h("p", { class: "muted" }, "Changing roles and removing members are not part of this version."),
  ];
}

function integrationsScreen() {
  return [
    ...header("Connected tools", "What CARVIS uses for this shop. No live shop-system integration in this version."),
    h("div", { class: "cards" }, (state.integrations ?? []).map((i) =>
      card(M.integrationName(i), h("p", {}, M.integrationCategory(i)), h("p", { class: "accent" }, M.integrationStatus(i))))),
    h("p", { class: "muted" }, M.INTEGRATIONS_FOOTER),
  ];
}

function settingsScreen() {
  return [
    ...header("Settings", null),
    card("Account", h("p", {}, state.me?.display_name ?? "No display name"), h("p", { class: "muted" }, state.me?.email ?? "")),
    card("Shop", h("p", {}, state.workspace.name), h("p", { class: "muted" }, `${M.roleTitle(state.workspace.role)}${M.shopLabel(state.acc.kind) ? ` · ${M.shopLabel(state.acc.kind)}` : ""}`)),
    h("p", {}, button("Choose another shop", chooseShop), " ", button("Sign out", () => signOut(), { kind: "danger" })),
    h("p", { class: "muted" }, "Signing out clears this tab's session. Closing the tab also ends it."),
  ];
}

function dashboard() {
  const route = parseRoute(location.hash);
  const screens = { overview: overviewScreen, jobs: jobsScreen, job: jobScreen, handoff: handoffScreen, team: teamScreen,
    integrations: integrationsScreen, settings: settingsScreen };
  return h("div", { class: "layout" }, sidebar(route),
    h("main", { class: "content" }, simulatedNote(), problemBanner(), ...[screens[route.screen]()].flat()));
}

function render() {
  let view;
  switch (state.phase) {
    case "configProblem":
      view = h("main", { class: "centered" }, h("div", { class: "panel" }, h("h1", {}, "Configuration needed"),
        h("ul", {}, state.signInMessage.map((p) => h("li", {}, p))), h("p", { class: "muted" }, "See web/README.md.")));
      break;
    case "signedOut": case "awaitingCode": case "busy":
      view = signInScreen();
      break;
    case "choose":
      view = chooseScreen();
      break;
    case "unavailable":
      view = unavailableScreen();
      break;
    case "ready":
      view = dashboard();
      break;
    default:
      view = h("main", { class: "centered" }, h("p", { class: "muted", role: "status" }, "Loading…"));
  }
  root.replaceChildren(view);
}

// --- start -----------------------------------------------------------------------------------------------------------

async function start() {
  let overrides = null;
  try {
    overrides = (await import("../config.local.js")).default;
  } catch {
    overrides = null; // no local override: the defaults apply
  }
  const resolved = resolveConfig(defaults, overrides);
  if (!resolved.ok) {
    state.phase = "configProblem";
    state.signInMessage = resolved.problems;
    return render();
  }
  state.config = resolved.config;
  state.session = new Session({ config: state.config, fetchFn: window.fetch.bind(window), storage: window.sessionStorage });
  window.addEventListener("hashchange", () => {
    state.problem = null;
    state.retry = null;
    if (state.phase === "ready") loadScreen();
  });
  if (state.session.signedIn) await loadAccount();
  else {
    state.phase = "signedOut";
    render();
  }
}

start();
