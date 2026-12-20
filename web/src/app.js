// The dashboard's page: state, rendering and the requests it sends. The rules live in the tested modules (auth,
// session, api, manager, links, time, codeentry, motion, dial); this file wires them to the DOM. Text is always set
// with textContent, never parsed as HTML. Nothing here logs a request, a response or a token. Motion is presentation
// only (fx.js, dial.js): no request waits on an animation except the short "You're in" moment after sign-in, which
// runs while the account loads.

import defaults from "../config.js";
import { ApiFailure, Paths, send } from "./api.js";
import { AuthFailure, isPlausibleEmail, normalizedCode, signInText } from "./auth.js";
import * as Code from "./codeentry.js";
import { connectSourcesProblem, resolveConfig } from "./config.js";
import { DialMark } from "./dial.js";
import { arrive, confirmDialog, reducedMotion, rollNumbers, toast, transition } from "./fx.js";
import { icon } from "./icons.js";
import { appJobLink, parseRoute, routeHash, webJobLink } from "./links.js";
import * as M from "./manager.js";
import { MAX_PAGES, PAGE_LIMIT, createLoader } from "./loader.js";
import { Motion, navDirection, viewKey } from "./motion.js";
import { Session, SessionEnded } from "./session.js";
import { qrSvg } from "./qr.js";
import { dateTimeText, todayText, whenText } from "./time.js";

const WORKSPACE_KEY = "carvis.web.workspace";

const state = {
  config: null,
  session: null,
  // loading | signedOut | awaitingCode | busy | welcome | choose | ready | unavailable | configProblem
  phase: "loading",
  signInStep: "email", // email | code: which step the sign-in screen shows (also while busy)
  signInMessage: null,
  codeSentAt: null, // when the last code was requested (for the resend countdown); in memory only
  codeRejected: false, // the last code was refused: the boxes shake once
  resending: false,
  email: "",
  me: null,
  workspaces: [],
  workspace: null,
  acc: null,
  members: null,
  vehicles: new Map(),
  jobs: [],
  jobsTruncated: false,
  jobFilter: "all",
  observations: {},
  invitations: null,
  integrations: null,
  job: null,
  jobObservations: null,
  assigneeDraft: null, // {jobID, value}: the assignee picked but not yet saved
  created: null, // a just-created invitation: held in memory until dismissed, never stored
  problem: null,
  retry: null,
  gate: new M.WriteGate(),
  view: 0, // the current view's generation (loader.js): a reply for an older view is dropped
  landed: -1, // the view whose screen data has arrived (loader.js)
  failed: -1, // the view whose read failed (loader.js)
  online: typeof navigator === "undefined" ? true : navigator.onLine !== false,
};

const root = document.getElementById("app");

const loader = createLoader({
  state, call: (request) => call(request), render: () => render(),
  selectWorkspace: (workspace) => selectWorkspace(workspace), currentRoute: () => parseRoute(location.hash),
});
const { allPages, loadShop, loadScreen, openJob } = loader;

// The dial marks: one instance each, moved between renders so their motion never restarts.
const heroDial = new DialMark({ rays: 96, inner: 35.5, reach: 13.5, stroke: 0.9, className: "dial hero-dial" });
const brandDial = new DialMark({ rays: 40, inner: 27, reach: 21, stroke: 3.4, className: "dial brand-dial" });
const loadDial = new DialMark({ rays: 48, inner: 28, reach: 19, stroke: 2.6, className: "dial load-dial" });
const floorDials = new Map(); // one small dial per person on the floor, kept between renders

function floorDial(id) {
  if (!floorDials.has(id)) floorDials.set(id, new DialMark({ rays: 36, inner: 26, reach: 20, stroke: 3, className: "dial floor-dial" }));
  return floorDials.get(id);
}

// --- elements --------------------------------------------------------------------------------------------------------

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2).toLowerCase(), value);
    else if (name === "class") node.className = value;
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

/** A button. `iconName` puts a line icon before the label (or after it, for an arrow). */
function button(label, onClick, { kind = "secondary", disabled = false, iconName = null, trailing = false, fk = null } = {}) {
  const glyph = iconName ? icon(iconName, { size: 18 }) : null;
  return h("button", { type: "button", class: `button ${kind}`, onClick, disabled: disabled || state.gate.isSending,
    "data-fk": fk ?? label }, trailing ? null : glyph, h("span", {}, label), trailing ? glyph : null);
}

/** The CARVIS wordmark: Figma's own vector (assets/), white on petrol, petrol on paper. */
function wordmark(tone = "white") {
  return h("span", { class: "wordmark" },
    h("img", { src: `assets/wordmark-${tone}.svg`, alt: "CARVIS", width: "124.621", height: "15.6317" }));
}

function avatar(name, { size = "m" } = {}) {
  return h("span", { class: `avatar ${size}`, "aria-hidden": "true" }, M.initials(name));
}

function statusChip(status) {
  return h("span", { class: `chip ${M.statusTone(status)}` }, h("i", { class: "dot", "aria-hidden": "true" }), M.statusTitle(status));
}

function skeleton(kind = "line") {
  return h("span", { class: `skeleton ${kind}`, "aria-hidden": "true" });
}

function pageHead(title, { eyebrow = null, meta = null, actions = null, titleName = null } = {}) {
  const h1 = h("h1", { tabindex: "-1", class: titleName ? "vt-title" : null }, title);
  return h("header", { class: "page-head" },
    h("div", { class: "page-titles" }, eyebrow ? h("p", { class: "eyebrow" }, eyebrow) : null, h1,
      meta ? h("div", { class: "page-meta" }, meta) : null),
    actions ? h("div", { class: "page-actions" }, actions) : null);
}

function section(title, children, { count = null, action = null, className = "" } = {}) {
  return h("section", { class: `block ${className}` },
    h("div", { class: "block-head" }, h("h2", {}, title, count !== null ? h("span", { class: "count" }, String(count)) : null), action),
    children);
}

/** A designed state (empty, offline, error, unauthorized): an icon, one title, one line, at most one action. */
function emptyState(iconName, title, line, action = null, tone = "") {
  return h("div", { class: `state ${tone}`, role: tone === "problem" ? "alert" : null },
    h("span", { class: "state-icon" }, icon(iconName, { size: 26 })),
    h("h3", {}, title), line ? h("p", {}, line) : null, action);
}

function problemBanner() {
  if (!state.problem || state.failed === state.view) return null;
  if (state.problem.tone === "notice") return h("p", { class: "notice", role: "status" }, icon("checkCircle"), state.problem.message);
  const retry = state.retry && state.problem.next === "retry"
    ? button("Try again", state.retry, { kind: "secondary small", iconName: "refresh" }) : null;
  return h("div", { class: "problem", role: "alert" }, icon("alert", { size: 20 }), h("p", {}, state.problem.message), retry);
}

function offlineBanner() {
  return state.online ? null : h("p", { class: "offline", role: "status" }, icon("wifiOff"),
    "You're offline. Nothing is sent until you're back.");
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

// --- sign-in ---------------------------------------------------------------------------------------------------------

async function sendCode(email, { resend = false } = {}) {
  if (!isPlausibleEmail(email)) {
    state.email = String(email ?? ""); // kept in the field, to correct
    state.signInMessage = "Enter the email address of your CARVIS account.";
    heroDial.mode = "error";
    return render();
  }
  state.email = email.trim();
  if (resend) state.resending = true;
  else state.phase = "busy";
  state.signInMessage = null;
  heroDial.mode = "busy";
  render();
  try {
    await state.session.sendCode(state.email);
    state.phase = "awaitingCode";
    state.signInStep = "code";
    state.codeSentAt = Date.now();
    state.codeRejected = false;
    heroDial.mode = "idle";
    if (resend) toast("New code sent");
  } catch (failure) {
    state.phase = resend ? "awaitingCode" : "signedOut";
    state.signInMessage = signInText(failure instanceof AuthFailure ? failure : null, true);
    heroDial.mode = "error";
  }
  state.resending = false;
  render();
}

async function verify(text) {
  const code = normalizedCode(text);
  if (!code) {
    state.signInMessage = "The code is the 6 to 8 digits in the email.";
    return render();
  }
  state.phase = "busy";
  state.signInMessage = null;
  pendingDigits = code;
  heroDial.mode = "busy";
  render();
  try {
    await state.session.verify(state.email, code);
  } catch (failure) {
    state.phase = "awaitingCode";
    state.codeRejected = true;
    state.signInMessage = signInText(failure instanceof AuthFailure ? failure : null, false);
    heroDial.mode = "error";
    return render();
  }
  state.signInMessage = null;
  state.codeRejected = false;
  state.phase = "welcome";
  heroDial.mode = "success";
  render();
  await loadAccount({ welcome: true });
}

async function signOut(message = null) {
  loader.bump();
  state.gate.reset();
  Object.assign(state, {
    phase: "signedOut", signInStep: "email", signInMessage: message, email: "", codeSentAt: null, codeRejected: false,
    me: null, workspaces: [], workspace: null, acc: null, members: null, vehicles: new Map(), jobs: [], observations: {},
    invitations: null, integrations: null, job: null, jobObservations: null, created: null, problem: null, retry: null,
    assigneeDraft: null, jobFilter: "all",
  });
  heroDial.mode = "idle";
  await state.session.signOut();
  render();
}

// --- account and shop ------------------------------------------------------------------------------------------------

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function loadAccount({ welcome = false } = {}) {
  if (!welcome) {
    state.phase = "loading";
    render();
  }
  const moment = welcome ? pause(reducedMotion() ? Motion.welcomeReduced : Motion.welcome) : null;
  try {
    state.me = await call({ path: Paths.me() });
    state.workspaces = (await allPages({ path: Paths.workspaces() })).items;
  } catch (error) {
    if (state.phase === "signedOut") return;
    state.phase = "signedOut";
    state.signInStep = "email";
    state.signInMessage = "CARVIS is unavailable right now. Try again shortly.";
    await state.session.signOut();
    return render();
  }
  if (moment) await moment;
  if (state.phase === "signedOut") return;
  const saved = sessionStorage.getItem(WORKSPACE_KEY);
  const available = state.workspaces.filter((w) => M.dashboardAvailability(w).available);
  const chosen = available.find((w) => w.id === saved) ?? (available.length === 1 ? available[0] : null);
  if (chosen) return selectWorkspace(chosen);
  state.phase = "choose";
  render();
}

async function selectWorkspace(workspace) {
  const availability = M.dashboardAvailability(workspace);
  loader.bump();
  state.gate.reset();
  Object.assign(state, { workspace, created: null, problem: null, retry: null, job: null, jobObservations: null,
    invitations: null, integrations: null, members: null, observations: {}, assigneeDraft: null, jobFilter: "all" });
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
  loader.bump();
  state.gate.reset();
  Object.assign(state, { workspace: null, acc: null, phase: "choose", problem: null, retry: null, created: null });
  location.hash = "#/overview";
  render();
}

// --- writes (one at a time, never resent by themselves) --------------------------------------------------------------

async function write(name, operation, request, { confirm, onDone, onReload, done }) {
  if (confirm && !(await confirmDialog(confirm))) return;
  if (!state.gate.begin(name)) return;
  state.problem = null;
  state.retry = null;
  render();
  try {
    const result = await call(request);
    if (!state.gate.succeed(name)) return;
    await onDone(result);
    if (done) toast(done);
  } catch (error) {
    if (error instanceof ApiFailure && error.kind === "unauthorized") return;
    const problem = M.problemFrom(error instanceof ApiFailure ? error : new ApiFailure({ kind: "malformed" }), operation);
    if (!state.gate.fail(name, problem)) return;
    state.problem = problem;
    // "Try again" sends the same request once more, on the manager's press, without asking again.
    state.retry = state.gate.canRetry(name) ? () => write(name, operation, request, { onDone, onReload, done }) : null;
    if (problem.next === "reload" && onReload) await onReload();
    if (problem.next === "leave") {
      toast(problem.message, "problem"); // the next screen clears the banner, so the reason stays visible here
      location.hash = "#/jobs";
    }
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
    confirm: assigneeID
      ? { title: `Assign to ${name}?`, body: [M.jobTitle(job)], action: "Assign" }
      : { title: "Unassign this job?", body: [M.jobTitle(job)], action: "Unassign" },
    onDone: async (updated) => {
      replaceJob(updated);
      state.assigneeDraft = null;
    },
    onReload: () => openJob(job.id),
    done: assigneeID ? `Assigned to ${name}` : "Unassigned",
  });
}

function cancelJob(job) {
  write(`job:${job.id}`, "cancel", { method: "PATCH", path: Paths.job(job.id),
    body: { version: job.version, status: "cancelled" } }, {
    confirm: { title: "Cancel this job?", body: [M.jobTitle(job), "A cancelled job cannot be started or completed."],
      action: "Cancel job", tone: "danger" },
    onDone: async (updated) => replaceJob(updated),
    onReload: () => openJob(job.id),
    done: "Job cancelled",
  });
}

function acknowledge(observation) {
  write(`observation:${observation.id}`, "acknowledge", { method: "POST", path: Paths.acknowledge(observation.id) }, {
    confirm: { title: "Acknowledge this observation?", body: [M.observationText(observation), M.AUTHORIZATION_NOTE],
      action: "Acknowledge" },
    onDone: async (updated) => {
      const swap = (list) => list?.map((o) => (o.id === updated.id ? updated : o));
      state.jobObservations = swap(state.jobObservations);
      for (const id of Object.keys(state.observations)) state.observations[id] = swap(state.observations[id]);
    },
    onReload: () => loadScreen(),
    done: "Acknowledged",
  });
}

function createInvitation() {
  const ws = state.workspace;
  // No Idempotency-Key exists for this route, so it is never resent: an unanswered create may have made one.
  write(`invite:${ws.id}`, "invite", { method: "POST", path: Paths.invitations(ws.id) }, {
    confirm: { title: `Invite a technician to ${ws.name}?`, body: [M.invitationScope(state.acc.kind, ws.name),
      "Works once, expires after 7 days, and grants membership only when accepted."],
      action: "Create invitation" },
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
    confirm: { title: "Revoke this invitation?", body: ["It will stop working at once."], action: "Revoke",
      tone: "danger" },
    onDone: async (updated) => {
      state.invitations = state.invitations.map((i) => (i.id === updated.id ? updated : i));
    },
    onReload: () => loadScreen(),
    done: "Invitation revoked",
  });
}

function copy(text, what) {
  if (!navigator.clipboard?.writeText) {
    toast("Copying isn't available here. Select the link and copy it.", "problem");
    return;
  }
  navigator.clipboard.writeText(text).then(() => toast(`${what} copied`),
    () => toast("Copying isn't available here. Select the link and copy it.", "problem"));
}

// --- sign-in screens -------------------------------------------------------------------------------------------------

let codeTimer = null;
let countdownTimer = null;
let pendingDigits = ""; // the code being checked, so its boxes stay filled while CARVIS checks it

function clearSignInTimers() {
  clearTimeout(codeTimer);
  clearInterval(countdownTimer);
  codeTimer = null;
  countdownTimer = null;
}

/** The hero side of the sign-in screens: petrol, the big dial with the wordmark inside it. */
function authStage(caption) {
  return h("section", { class: "auth-stage", "aria-hidden": "true" },
    h("div", { class: "hero" }, heroDial.attach(), h("span", { class: "hero-mark" }, wordmark("white"))),
    h("p", { class: "stage-caption" }, caption));
}

function signInMessage() {
  return state.signInMessage
    ? h("p", { class: "field-problem", role: "alert" }, icon("alert", { size: 16 }), state.signInMessage) : null;
}

function emailStep() {
  const busy = state.phase === "busy";
  const input = h("input", { id: "email", name: "email", type: "email", autocomplete: "email", required: true,
    value: state.email, placeholder: "you@shop.com", "aria-invalid": state.signInMessage ? "true" : null,
    "aria-describedby": state.signInMessage ? "signin-problem" : null, disabled: busy,
    onInput: () => { heroDial.mode = "listen"; heroDial.pulse(0.45); },
    onFocus: () => { if (heroDial.mode !== "busy") heroDial.mode = "listen"; },
    onBlur: () => { if (heroDial.mode === "listen") heroDial.mode = "idle"; } });
  const message = signInMessage();
  if (message) message.id = "signin-problem";
  return h("form", { class: "auth-form", novalidate: true, onSubmit: (event) => {
    event.preventDefault();
    if (!busy) sendCode(input.value);
  } },
  h("h1", { tabindex: "-1" }, "Sign in"),
  h("p", { class: "lede" }, "We'll email you a sign-in code."),
  h("label", { for: "email" }, "Work email"),
  h("div", { class: "field" }, icon("mail", { size: 18 }), input),
  message,
  h("button", { type: "submit", class: `button primary full ${busy ? "is-busy" : ""}`, disabled: busy, "data-fk": "send" },
    busy ? h("span", { class: "spinner", "aria-hidden": "true" }) : null,
    h("span", {}, busy ? "Sending…" : "Email me a code"), busy ? null : icon("arrowRight", { size: 18 })),
  h("p", { class: "fine" }, "Your shop owner sets up your account."));
}

function codeStep() {
  const busy = state.phase === "busy";
  let digits = busy ? pendingDigits : "";
  const boxes = h("div", { class: "code-boxes", "aria-hidden": "true" });
  const input = h("input", { id: "code", name: "code", class: "code-input", inputmode: "numeric", autocomplete: "one-time-code",
    maxlength: String(Code.MAX_DIGITS), pattern: "[0-9]*", disabled: busy, value: digits, "aria-describedby": "code-help",
    "aria-invalid": state.codeRejected ? "true" : null });
  const paint = (focused = document.activeElement === input) => {
    const count = Code.boxCount(digits);
    const caret = Code.caretBox(digits);
    const cells = [];
    for (let i = 0; i < count; i += 1) {
      const filled = i < digits.length;
      cells.push(h("span", { class: `box${filled ? " filled" : ""}${focused && !busy && i === caret && digits.length < Code.MAX_DIGITS && !(filled && i === count - 1) ? " caret" : ""}` },
        filled ? digits[i] : ""));
    }
    boxes.replaceChildren(...cells);
  };
  let pasted = false;
  input.addEventListener("paste", () => { pasted = true; });
  input.addEventListener("input", (event) => {
    const before = digits;
    digits = Code.digitsIn(input.value);
    input.value = digits;
    const jumped = digits.length - before.length > 1;
    const fromPaste = pasted || jumped || event.inputType === "insertFromPaste";
    pasted = false;
    heroDial.mode = "listen";
    heroDial.pulse(fromPaste ? 1 : 0.5);
    if (state.signInMessage) {
      state.signInMessage = null;
      const old = document.querySelector(".auth-form .field-problem");
      if (old) old.remove();
    }
    paint(true);
    clearTimeout(codeTimer);
    const delay = Code.submitDelay(digits, { pasted: fromPaste });
    if (delay !== null) codeTimer = setTimeout(() => verify(digits), delay);
  });
  input.addEventListener("focus", () => paint(true));
  input.addEventListener("blur", () => paint(false));
  paint(false);

  const resend = h("p", { class: "resend", id: "resend" });
  const paintResend = () => {
    const left = Code.resendLeft(state.codeSentAt, Date.now());
    if (left > 0 || state.resending) {
      resend.replaceChildren(state.resending ? "Sending a new code…" : `Resend code in ${Code.countdownText(left)}`);
      return;
    }
    clearInterval(countdownTimer);
    resend.replaceChildren(h("button", { type: "button", class: "link-button", "data-fk": "resend",
      onClick: () => sendCode(state.email, { resend: true }) }, icon("refresh", { size: 16 }), "Resend code"));
  };
  paintResend();
  countdownTimer = setInterval(paintResend, 1000);

  return h("form", { class: `auth-form${state.codeRejected ? " rejected" : ""}`, novalidate: true, onSubmit: (event) => {
    event.preventDefault();
    clearTimeout(codeTimer);
    if (!busy) verify(digits);
  } },
  h("button", { type: "button", class: "link-button back", "data-fk": "change-email", onClick: () => {
    clearSignInTimers();
    Object.assign(state, { phase: "signedOut", signInStep: "email", signInMessage: null, codeRejected: false });
    heroDial.mode = "idle";
    render();
  } }, icon("arrowLeft", { size: 16 }), "Change email"),
  h("h1", { tabindex: "-1" }, "Enter your code"),
  h("p", { class: "lede" }, "Sent to ", h("strong", {}, Code.maskedEmail(state.email))),
  h("label", { for: "code", class: "visually-hidden" }, "Sign-in code from the email"),
  h("div", { class: `code${busy ? " checking" : ""}` }, boxes, input),
  busy ? h("p", { class: "checking-line", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), "Checking…")
    : signInMessage(),
  resend,
  h("p", { class: "fine", id: "code-help" }, "The link in the email opens the CARVIS iPhone app."));
}

function signInScreen() {
  const code = state.signInStep === "code";
  return h("main", { class: "auth" },
    authStage("Manager dashboard"),
    h("section", { class: "auth-panel" },
      h("div", { class: "auth-slot", "data-step": code ? "code" : "email" }, code ? codeStep() : emailStep())));
}

function welcomeScreen() {
  return h("main", { class: "auth welcome" },
    authStage("Manager dashboard"),
    h("section", { class: "auth-panel" },
      h("div", { class: "auth-slot welcome-slot", role: "status" },
        h("span", { class: "welcome-check" }, icon("check", { size: 30 })),
        h("h1", { tabindex: "-1" }, "You're in"),
        h("p", { class: "lede" }, "Opening your shop…"))));
}

function loadingScreen() {
  loadDial.mode = "busy";
  return h("main", { class: "centered" }, h("div", { class: "loading-mark" }, loadDial.attach(),
    h("p", { class: "visually-hidden", role: "status" }, "Loading")));
}

function paperPanel(...children) {
  return h("main", { class: "centered paper" }, h("div", { class: "panel" },
    h("div", { class: "panel-brand" }, brandDial.attach(), wordmark("petrol")), ...children));
}

function chooseScreen() {
  const none = !state.workspaces.some((w) => M.dashboardAvailability(w).available);
  const rows = state.workspaces.map((w) => {
    const availability = M.dashboardAvailability(w);
    const label = M.shopLabel(M.shopKind(w));
    const body = [h("span", { class: "choice-icon" }, icon(w.kind === "personal" ? "user" : "shop", { size: 20 })),
      h("span", { class: "choice-text" }, h("strong", {}, w.name),
        h("span", { class: "muted" }, [w.kind === "personal" ? "Personal workspace" : M.roleTitle(w.role), label].filter(Boolean).join(" · "))),
      availability.available ? icon("chevronRight", { size: 18, className: "icon chevron" }) : h("span", { class: "muted small" }, "Not available")];
    return h("li", { "data-arrive": "" }, availability.available
      ? h("button", { type: "button", class: "choice", onClick: () => selectWorkspace(w), "data-fk": `shop-${w.id}` }, body)
      : h("div", { class: "choice disabled", title: availability.message }, body));
  });
  return paperPanel(
    h("h1", { tabindex: "-1" }, "Choose a shop"),
    none ? emptyState("lock", "No shop to manage", "The dashboard is for a shop's owners and managers. Your jobs are in the CARVIS iPhone app.") : null,
    h("ul", { class: "choices" }, rows),
    h("button", { type: "button", class: "link-button", onClick: () => signOut(), "data-fk": "sign-out" }, icon("signOut", { size: 16 }), "Sign out"));
}

function unavailableScreen() {
  return paperPanel(
    emptyState("lock", "Not available", M.dashboardAvailability(state.workspace).message.replace(/^Not available\.\s*/, "")),
    h("div", { class: "row" }, button("Choose another shop", chooseShop, { kind: "primary" }), button("Sign out", () => signOut())));
}

// --- the dashboard ---------------------------------------------------------------------------------------------------

const NAV = [["overview", "Overview", "overview"], ["jobs", "Jobs", "jobs"], ["team", "Team", "team"],
  ["integrations", "Integrations", "integrations"], ["settings", "Settings", "settings"]];

function sidebar(route) {
  const ws = state.workspace;
  const label = M.shopLabel(state.acc.kind);
  const current = route.screen === "job" || route.screen === "handoff" ? "jobs" : route.screen;
  const who = state.me?.display_name || M.nameFromEmail(state.me?.email) || "Signed in";
  return h("aside", { class: "sidebar" },
    h("a", { class: "brand", href: routeHash({ screen: "overview" }), "aria-label": "CARVIS overview" },
      brandDial.attach(), wordmark("white")),
    h("div", { class: "shop" }, h("p", { class: "shop-name" }, ws.name),
      label ? h("p", { class: "shop-kind" }, label) : null),
    h("nav", { "aria-label": "Dashboard" }, NAV.map(([screen, title, glyph]) =>
      h("a", { href: routeHash({ screen }), class: current === screen ? "current" : null,
        "aria-current": current === screen ? "page" : null },
      current === screen ? h("span", { class: "nav-pill", "aria-hidden": "true" }) : null,
      icon(glyph, { size: 19 }), h("span", {}, title)))),
    h("div", { class: "who" }, avatar(who), h("span", { class: "who-text" }, h("strong", {}, who),
      h("span", {}, M.roleTitle(ws.role)))));
}

/** The safety label, once per screen, quietly at the foot (only where simulated data shows). */
function simulatedNote() {
  return M.isSimulated(state.acc.kind)
    ? h("footer", { class: "sim-note", role: "note" }, h("i", { class: "dot", "aria-hidden": "true" }),
      h("span", {}, "Simulated data · Not for repair"), h("span", { class: "sim-more" }, M.SIMULATED_NOTE.replace(/^Simulated data\.\s*/, "")))
    : null;
}

const loading = () => state.landed !== state.view;
const readFailed = () => state.failed === state.view && state.problem !== null;

/** A failed read, as a designed state in place of the screen's content. */
function failedState() {
  const p = state.problem;
  const retry = state.retry && p.next === "retry"
    ? button("Try again", state.retry, { kind: "primary", iconName: "refresh" }) : null;
  if (!state.online) return emptyState("wifiOff", "You're offline", "Connect to the internet, then try again.", retry, "problem");
  if (p.next === "retry") return emptyState("server", "CARVIS can't be reached", p.message, retry, "problem");
  return emptyState("alert", "Couldn't load this", p.message,
    h("a", { class: "button secondary", href: routeHash({ screen: "overview" }) }, "Back to overview"), "problem");
}

function vehicleName(job) {
  return M.vehicleText(state.vehicles.get(job.vehicle_id));
}

function jobRow(job, { assignee = true } = {}) {
  const who = M.assigneeText(job.assignee_user_id, state.acc.userID, state.members);
  const href = routeHash({ screen: "job", jobID: job.id });
  return h("tr", { class: "linked", "data-arrive": "" },
    h("td", { class: "cell-job" }, h("a", { class: "row-link", href, "data-job": job.id, "data-fk": href,
      onClick: (event) => {
        // The row's title becomes the job page's title (a view transition between them).
        const title = event.currentTarget.querySelector(".job-name");
        if (title) title.classList.add("vt-title");
      } },
    h("span", { class: "job-name" }, job.title), job.reference ? h("span", { class: "job-ref" }, `RO ${job.reference}`) : null)),
    h("td", {}, h("span", { class: "with-icon", title: vehicleName(job) }, icon("car", { size: 17 }), h("span", {}, vehicleName(job)))),
    assignee ? h("td", {}, job.assignee_user_id
      ? h("span", { class: "person" }, avatar(who, { size: "s" }), who)
      : h("span", { class: "muted" }, "Unassigned")) : null,
    h("td", { class: "cell-status" }, statusChip(job.status),
      M.rowNeedsSimTag(state.acc.kind, job.simulated) ? h("span", { class: "tag" }, "Simulated") : null,
      icon("chevronRight", { size: 18, className: "icon chevron" })));
}

function jobTable(jobs, { empty, assigneeHeader = "Technician" }) {
  if (loading()) return skeletonTable(4);
  if (!jobs.length) return empty;
  return h("table", { class: "list" },
    h("thead", {}, h("tr", {}, ["Job", "Vehicle", assigneeHeader, "Status"].map((t) => h("th", { scope: "col" }, t)))),
    h("tbody", {}, jobs.map((j) => jobRow(j))));
}

function skeletonTable(rows) {
  return h("div", { class: "skeleton-list", "aria-hidden": "true" },
    Array.from({ length: rows }, (_, i) => h("div", { class: "skeleton-row" }, skeleton(`w${(i % 3) + 1}`), skeleton("w2"),
      skeleton("w3"), skeleton("pill"))));
}

function stat(key, value, label, glyph, { tone = "" } = {}) {
  return h("div", { class: `stat ${tone}`, "data-arrive": "" },
    loading() ? skeleton("number") : h("strong", { "data-roll": key }, String(value)),
    h("span", { class: "stat-label" }, icon(glyph, { size: 19 }), label));
}

const FLOOR_LINE = { working: "On", next: "Next", free: null };

/**
 * The floor: a small CARVIS dial per technician, with the job they are on. A picture of the jobs at the last read, not a
 * live feed (the dashboard has no live updates): a dial breathes for "a job in progress", rests for an upcoming one,
 * and is faint for no open job. The words beside it say the same thing.
 */
function floorSection() {
  if (loading()) {
    return section("Floor", h("div", { class: "floor" }, [1, 2, 3].map(() => h("div", { class: "floor-item skeleton-floor" },
      h("span", { class: "skeleton dot-sk" }), h("span", { class: "floor-text" }, skeleton("w1"), skeleton("w2"))))));
  }
  const people = M.floor(state.jobs, state.members, state.acc.userID);
  if (!people.length) return null;
  const working = people.filter((p) => p.state === "working").length;
  return section("Floor", h("ul", { class: "floor" }, people.map((p) => {
    const dial = floorDial(p.id);
    dial.mode = p.state === "working" ? "idle" : "rest";
    const line = p.job
      ? `${FLOOR_LINE[p.state]} · ${p.job.reference ? `RO ${p.job.reference}` : p.job.title}`
      : "No open job";
    const body = [h("span", { class: "floor-dial-wrap" }, dial.attach(), h("span", { class: "floor-initials", "aria-hidden": "true" }, M.initials(p.name))),
      h("span", { class: "floor-text" }, h("strong", {}, p.name),
        h("span", { class: "floor-line" }, line),
        p.job && p.state === "working" ? h("span", { class: "floor-job" }, p.job.title) : null)];
    return h("li", { "data-arrive": "" }, p.job
      ? h("a", { class: `floor-item ${p.state}`, href: routeHash({ screen: "job", jobID: p.job.id }) }, body)
      : h("div", { class: `floor-item ${p.state}` }, body));
  })), { action: h("span", { class: "block-note" }, `${working} of ${people.length} on a job`) });
}

function overviewScreen() {
  const o = M.overview(state.jobs, state.observations);
  const groups = M.jobGroups(state.jobs);
  const active = [...groups.inProgress, ...groups.upcoming];
  const attention = loading() ? h("div", { class: "skeleton-list" }, h("div", { class: "skeleton-card" }, skeleton("w1"), skeleton("w3")))
    : o.attention.length
      ? h("ul", { class: "attention" }, o.attention.map(({ job, observation }) => {
        const author = M.assigneeText(observation.author_user_id, state.acc.userID, state.members);
        return h("li", { "data-arrive": "" },
          h("a", { class: "attention-item", href: routeHash({ screen: "job", jobID: job.id }) },
            h("span", { class: "review-avatar" }, avatar(author), h("i", { class: "review-dot", "aria-hidden": "true" })),
            h("span", { class: "attention-text" }, h("strong", { class: "clamp" }, `\u201c${M.observationText(observation)}\u201d`),
              h("span", { class: "muted" }, [author, job.reference ? `RO ${job.reference}` : job.title,
                whenText(observation.created_at)].join(" · "))),
            icon("chevronRight", { size: 20, className: "icon chevron" })));
      }))
      : h("p", { class: "calm" }, icon("checkCircle", { size: 18 }), "Nothing waiting for review.");
  return [
    pageHead("Shop overview", { eyebrow: todayText() }),
    h("div", { class: "stats", role: "group", "aria-label": "Today at a glance" },
      stat("inProgress", o.inProgress, "In progress", "jobs"),
      stat("review", o.attention.length, "Needs review", "note", { tone: o.attention.length ? "attn" : "" }),
      stat("completed", o.completed, "Completed", "check")),
    floorSection(),
    section("Needs review", attention, { count: loading() ? null : o.attention.length }),
    section("Active jobs", jobTable(active, {
      empty: h("p", { class: "calm" }, icon("inbox", { size: 18 }), "No job in progress or upcoming."),
    }), { count: loading() ? null : active.length,
      action: h("a", { class: "text-link", href: routeHash({ screen: "jobs" }) }, "All jobs", icon("arrowRight", { size: 16 })) }),
  ];
}

function jobsScreen() {
  const counts = M.filterCounts(state.jobs);
  const filter = M.JOB_FILTERS.some((f) => f.id === state.jobFilter) ? state.jobFilter : "all";
  const jobs = M.filteredJobs(state.jobs, filter);
  const filters = h("div", { class: "filters", role: "group", "aria-label": "Show" }, M.JOB_FILTERS
    .filter((f) => f.id === "all" || counts[f.id] > 0 || f.id === filter)
    .map((f) => h("button", { type: "button", class: `filter${f.id === filter ? " on" : ""}`, "aria-pressed": String(f.id === filter),
      "data-fk": `filter-${f.id}`, onClick: () => { state.jobFilter = f.id; render({ arrive: true }); } },
    f.title, loading() ? null : h("span", { class: "count" }, String(counts[f.id])))));
  return [
    pageHead("Jobs", { eyebrow: loading() ? null : `${counts.all} ${counts.all === 1 ? "job" : "jobs"}` }),
    state.jobs.length || loading() ? filters : null,
    state.jobsTruncated ? h("p", { class: "muted" }, `Only the first ${PAGE_LIMIT * MAX_PAGES} jobs are shown.`) : null,
    jobTable(jobs, {
      assigneeHeader: "Assigned to",
      empty: state.jobs.length
        ? h("p", { class: "calm" }, icon("inbox", { size: 18 }), "No job here.")
        : emptyState("jobs", "No jobs yet", "Jobs start from the CARVIS iPhone app."),
    }),
    state.jobs.length ? h("p", { class: "hint" }, icon("phone", { size: 16 }), "New jobs start in the CARVIS iPhone app.") : null,
  ];
}

const TIMELINE_ICON = { created: "plus", started: "play", observation: "flag", acknowledged: "checkCircle", completed: "check" };

function timelineItem(item, acc) {
  const o = item.observation;
  const needsReview = o && !o.acknowledged_by;
  return h("li", { class: `event ev-${item.kind}${needsReview ? " review" : ""}`, "data-arrive": "" },
    h("span", { class: "event-node" }, icon(TIMELINE_ICON[item.kind] ?? "clock", { size: 15 })),
    h("div", { class: "event-body" },
      h("p", { class: "event-time" }, whenText(item.at)),
      h("h3", { class: item.kind === "observation" ? "quote" : null }, item.title),
      // The completion summary is shown once, above the activity, not again in its event.
      item.detail && item.kind !== "completed" ? h("p", {}, item.detail) : null,
      item.accent ? h("span", { class: "chip waiting" }, item.accent) : null,
      needsReview && acc.canAcknowledge
        ? button(state.gate.inFlight === `observation:${o.id}` ? "Acknowledging…" : "Acknowledge", () => acknowledge(o),
          { kind: "secondary small", iconName: "check", fk: `ack-${o.id}` })
        : null));
}

function jobScreen() {
  const route = parseRoute(location.hash);
  const fresh = state.job && state.job.id === route.jobID && !loading() ? state.job : null;
  const known = fresh ?? state.jobs.find((j) => j.id === route.jobID) ?? null;
  const back = h("a", { class: "back-link", href: routeHash({ screen: "jobs" }) }, icon("arrowLeft", { size: 16 }), "Jobs");
  if (readFailed() && !fresh) return [back, failedState()];
  if (!known) return [back, pageHead("Job", { eyebrow: null }), h("div", { class: "detail" }, skeletonTable(3))];
  const job = known;
  const acc = state.acc;
  const vehicle = state.vehicles.get(job.vehicle_id);
  const who = M.assigneeText(job.assignee_user_id, acc.userID, state.members);
  const meta = [statusChip(job.status),
    h("span", { class: "with-icon" }, icon("car", { size: 17 }), M.vehicleText(vehicle)),
    job.assignee_user_id ? h("span", { class: "person" }, avatar(who, { size: "s" }), who) : h("span", { class: "muted" }, "Unassigned")];
  const head = pageHead(job.title, { eyebrow: job.reference ? `RO ${job.reference}` : null, meta, titleName: true });
  if (!fresh) {
    return [back, head, h("div", { class: "detail" }, h("div", { class: "detail-main" }, skeletonTable(3)),
      h("aside", { class: "detail-rail" }, h("div", { class: "skeleton-card" }, skeleton("w2"), skeleton("w3"))))];
  }
  const summary = M.summaryText(job);
  const items = M.jobTimeline(job, state.jobObservations ?? [], acc.userID, state.members);
  const reviewable = (state.jobObservations ?? []).some((o) => !o.acknowledged_by) && acc.canAcknowledge;
  const times = [job.started_at ? ["Started", whenText(job.started_at)] : null,
    job.completed_at ? ["Completed", whenText(job.completed_at)] : null].filter(Boolean);

  let assignment = null;
  if (M.canChangeJob(acc, job)) {
    const choices = M.assigneeChoices(acc, state.members);
    const current = job.assignee_user_id ?? null;
    const draft = state.assigneeDraft?.jobID === job.id ? state.assigneeDraft.value : current;
    const saving = state.gate.inFlight === `job:${job.id}`;
    const select = h("select", { id: "assignee", "aria-label": "Assign to", disabled: state.gate.isSending,
      onChange: (event) => {
        state.assigneeDraft = { jobID: job.id, value: event.target.value || null };
        render();
      } },
    choices.map((c) => h("option", { value: c.id ?? "", selected: (c.id ?? null) === draft }, c.title)));
    assignment = h("section", { class: "rail-block" },
      h("h2", {}, "Assignment"),
      M.assigneeLimitNote(acc) ? h("p", { class: "muted small" }, M.assigneeLimitNote(acc)) : null,
      h("div", { class: "select-wrap" }, icon("user", { size: 17 }), select),
      button(saving ? "Saving…" : "Save", () => assign(job, draft), { kind: "primary full", disabled: draft === current,
        fk: "save-assignment" }));
  }
  const cancel = M.canChangeJob(acc, job)
    ? h("div", { class: "rail-end" }, h("button", { type: "button", class: "link-button danger", disabled: state.gate.isSending,
      "data-fk": "cancel-job", onClick: () => cancelJob(job) }, icon("x", { size: 16 }), "Cancel job"))
    : null;
  const markJob = M.rowNeedsSimTag(acc.kind, job.simulated);

  return [
    back,
    head,
    h("div", { class: "detail" },
      h("div", { class: "detail-main" },
        summary ? h("blockquote", { class: "summary", "data-arrive": "" }, h("p", { class: "eyebrow" }, "Completion summary"),
          h("p", { class: "quote" }, summary)) : null,
        section("Activity", h("ol", { class: "timeline" }, items.map((item) => timelineItem(item, acc)))),
        reviewable ? h("p", { class: "hint" }, icon("eye", { size: 16 }), M.REVIEW_NOTE) : null),
      h("aside", { class: "detail-rail" },
        h("section", { class: "rail-block", "data-arrive": "" },
          h("h2", {}, "Vehicle"),
          h("p", { class: "rail-strong" }, M.vehicleText(vehicle)),
          // A job is started only on a confirmed snapshot of its vehicle, so a snapshot on the job means confirmed.
          job.vehicle_snapshot_id ? h("p", { class: "ok-line" }, icon("checkCircle", { size: 16 }), "Vehicle confirmed") : null,
          vehicle?.vin ? h("p", { class: "muted small" }, "VIN ", h("span", { class: "mono" }, vehicle.vin)) : null,
          markJob ? h("p", { class: "muted small" }, "Simulated vehicle") : null),
        h("section", { class: "rail-block", "data-arrive": "" },
          h("h2", {}, "Status"),
          h("p", {}, statusChip(job.status)),
          times.length ? h("dl", { class: "facts" }, times.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])) : null,
          markJob ? h("p", { class: "muted small" }, "Simulated job · not synchronized anywhere")
            : job.simulated ? null : h("p", { class: "muted small" }, "Kept in CARVIS only · no shop system connected")),
        assignment,
        h("a", { class: "button secondary full", href: routeHash({ screen: "handoff", jobID: job.id }), "data-arrive": "" },
          icon("phone", { size: 18 }), h("span", {}, "Continue on iPhone")),
        cancel)),
  ];
}

function linkRow(label, value, what) {
  return h("div", { class: "link-row", "data-arrive": "" },
    h("span", { class: "link-icon" }, icon(label === "App link" ? "phone" : "link", { size: 18 })),
    h("span", { class: "link-text" }, h("span", { class: "eyebrow" }, label), h("code", {}, value)),
    button("Copy", () => copy(value, what), { kind: "secondary small", iconName: "copy", fk: `copy-${label}` }));
}

/** A link as one copy button: the label, and the link itself only as the button's title (no raw ID on the page). */
function copyRow(label, value, what, glyph) {
  return h("button", { type: "button", class: "copy-row", title: value, "data-fk": `copy-${label}`, "data-arrive": "",
    onClick: () => copy(value, what) },
  h("span", { class: "link-icon" }, icon(glyph, { size: 18 })), h("span", { class: "copy-label" }, label),
  h("span", { class: "copy-action" }, icon("copy", { size: 17 }), "Copy"));
}

function handoffScreen() {
  const route = parseRoute(location.hash);
  const job = state.job && state.job.id === route.jobID ? state.job : null;
  const back = h("a", { class: "back-link", href: routeHash({ screen: "job", jobID: route.jobID }) }, icon("arrowLeft", { size: 16 }), "Back to the job");
  if (readFailed() && !job) return [back, failedState()];
  if (!job || loading()) return [back, pageHead("Continue on your iPhone"), skeletonTable(2)];
  const app = appJobLink(job.id);
  const web = webJobLink(location.origin, job.id);
  const qr = qrSvg(app, { label: "QR code of the job's app link" });
  return [
    back,
    h("div", { class: "handoff" },
      qr ? h("figure", { class: "qr-card", "data-arrive": "" }, qr,
        h("figcaption", {}, icon("scan", { size: 16 }), "Scan with the iPhone camera")) : null,
      h("div", { class: "handoff-text" },
        pageHead("Continue on your iPhone", { eyebrow: `${job.reference ? `RO ${job.reference} · ` : ""}${job.title}` }),
        h("p", { class: "lede" }, "Opens this job in the CARVIS iPhone app."),
        h("div", { class: "copy-rows" }, copyRow("App link", app, "App link", "phone"),
          web ? copyRow("Dashboard link", web, "Dashboard link", "link") : null),
        h("p", { class: "hint" }, icon("lock", { size: 16 }), "The links hold only this job's ID. CARVIS sends nothing."))),
  ];
}

function invitationCreated() {
  const c = state.created;
  return h("section", { class: "created", role: "status", "data-arrive": "" },
    h("div", { class: "created-head" }, h("span", { class: "created-icon" }, icon("checkCircle", { size: 22 })),
      h("div", {}, h("h3", {}, "Share this invitation now"),
        h("p", { class: "muted small" }, "Shown once. CARVIS keeps only a fingerprint of it and sends nothing."))),
    h("div", { class: "links" }, linkRow("Invitation link", c.link, "Invitation link"), linkRow("Code", c.token, "Code")),
    h("p", { class: "muted small" }, `Expires ${dateTimeText(c.expires_at)}`),
    button("Done, hide the code", () => { state.created = null; render(); }, { kind: "secondary small" }));
}

function teamScreen() {
  const acc = state.acc;
  const ws = state.workspace;
  let members;
  if (!acc.canListMembers) {
    members = h("p", { class: "calm" }, icon("lock", { size: 18 }), "Only an owner of this shop can see its team list.");
  } else if (loading()) {
    members = skeletonTable(3);
  } else {
    members = h("table", { class: "list team" },
      h("thead", {}, h("tr", {}, ["Name", "Role", "Access", "Status"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, (state.members ?? []).map((m) => {
        const name = M.memberName(m);
        return h("tr", { "data-arrive": "" },
          h("td", {}, h("span", { class: "person" }, avatar(name), h("strong", {}, name),
            m.user_id === acc.userID ? h("span", { class: "tag" }, "You") : null)),
          h("td", {}, M.roleTitle(m.role)), h("td", { class: "muted" }, M.accessTitle(m.role)),
          h("td", {}, h("span", { class: "chip done" }, h("i", { class: "dot", "aria-hidden": "true" }), "Active")));
      })));
  }
  let invitations;
  if (!acc.canSeeInvitations) {
    invitations = section("Invitations", h("p", { class: "calm" }, icon("lock", { size: 18 }),
      M.invitationsUnavailableReason(acc.kind) ?? "Invitations are not available to your role."));
  } else {
    const list = loading() ? skeletonTable(2) : (state.invitations ?? []).length
      ? h("table", { class: "list invitations" },
        h("thead", {}, h("tr", {}, ["Status", "Created", "Expires", h("span", { class: "visually-hidden" }, "Action")].map((t) => h("th", { scope: "col" }, t)))),
        h("tbody", {}, state.invitations.map((i) => h("tr", { "data-arrive": "" },
          h("td", {}, h("span", { class: `chip ${i.status === "pending" ? "waiting" : i.status === "accepted" ? "done" : "off"}` },
            h("i", { class: "dot", "aria-hidden": "true" }), M.invitationTitle(i.status))),
          h("td", { "data-label": "Created" }, dateTimeText(i.created_at)), h("td", { "data-label": "Expires" }, dateTimeText(i.expires_at)),
          h("td", { class: "cell-action" }, M.canRevoke(i)
            ? h("button", { type: "button", class: "link-button danger", disabled: state.gate.isSending, "data-fk": `revoke-${i.id}`,
              onClick: () => revoke(i) }, state.gate.inFlight === `invitation:${i.id}` ? "Revoking…" : "Revoke") : "")))))
      : h("p", { class: "calm" }, icon("mail", { size: 18 }), "No invitations yet.");
    invitations = section("Invitations", [
      h("p", { class: "muted small scope" }, M.invitationLine(acc.kind, ws.name)),
      state.created ? invitationCreated() : null,
      list,
    ], { action: button(state.gate.inFlight === `invite:${ws.id}` ? "Creating…" : "Invite technician", createInvitation,
      { kind: "primary small", iconName: "plus", fk: "invite" }) });
  }
  return [
    pageHead("Team", { eyebrow: ws.name }),
    section("People", members, { count: acc.canListMembers && !loading() ? (state.members ?? []).length : null }),
    invitations,
    h("p", { class: "hint" }, icon("user", { size: 16 }), "Changing roles and removing members are not part of this version."),
  ];
}

const INTEGRATION_ICON = { nhtsa_vpic: "car", shop_system: "database", motor: "book", carvis_brain: "spark" };

function integrationsScreen() {
  const list = loading() ? skeletonTable(4) : (state.integrations ?? []).length
    ? h("ul", { class: "integrations" }, state.integrations.map((i) => {
      const [headline, ...rest] = M.integrationStatus(i).split(" · ");
      const tone = i.status === "available" ? "done" : i.status === "synthetic" ? "waiting" : "off";
      return h("li", { "data-arrive": "" },
        h("span", { class: "integration-icon" }, icon(INTEGRATION_ICON[i.id] ?? "integrations", { size: 20 })),
        h("span", { class: "integration-text" }, h("strong", {}, M.integrationName(i)), h("span", { class: "muted" }, M.integrationCategory(i))),
        h("span", { class: "integration-status" }, h("span", { class: `chip ${tone}` }, h("i", { class: "dot", "aria-hidden": "true" }), headline),
          rest.length ? h("span", { class: "muted small" }, rest.join(" · ")) : null));
    }))
    : h("p", { class: "calm" }, icon("integrations", { size: 18 }), "No tools listed.");
  return [
    pageHead("Connected tools", { eyebrow: "Integrations" }),
    list,
    h("p", { class: "hint" }, icon("lock", { size: 16 }), M.INTEGRATIONS_FOOTER),
  ];
}

function settingsScreen() {
  const name = state.me?.display_name || M.nameFromEmail(state.me?.email) || "Your account";
  const label = M.shopLabel(state.acc.kind);
  return [
    pageHead("Settings"),
    h("div", { class: "settings" },
      h("section", { class: "settings-row", "data-arrive": "" }, avatar(name, { size: "l" }),
        h("div", {}, h("p", { class: "eyebrow" }, "Account"), h("p", { class: "rail-strong" }, name),
          h("p", { class: "muted" }, state.me?.email ?? ""))),
      h("section", { class: "settings-row", "data-arrive": "" }, h("span", { class: "avatar l shop-avatar", "aria-hidden": "true" }, icon("shop", { size: 24 })),
        h("div", {}, h("p", { class: "eyebrow" }, "Shop"), h("p", { class: "rail-strong" }, state.workspace.name),
          h("p", { class: "muted" }, [M.roleTitle(state.workspace.role), label].filter(Boolean).join(" · "))),
        button("Choose another shop", chooseShop, { kind: "secondary small", iconName: "shop" }))),
    h("div", { class: "row" }, button("Sign out", () => signOut(), { kind: "danger", iconName: "signOut" })),
  ];
}

function dashboard() {
  const route = parseRoute(location.hash);
  const screens = { overview: overviewScreen, jobs: jobsScreen, job: jobScreen, handoff: handoffScreen, team: teamScreen,
    integrations: integrationsScreen, settings: settingsScreen };
  brandDial.mode = loading() || state.gate.isSending ? "busy" : "idle";
  const ownFailure = readFailed() && route.screen !== "job" && route.screen !== "handoff";
  return h("div", { class: "layout" },
    h("a", { class: "skip", href: "#main", onClick: (event) => { event.preventDefault(); document.getElementById("main")?.focus(); } }, "Skip to content"),
    sidebar(route),
    h("main", { class: "content", id: "main", tabindex: "-1", "aria-busy": loading() ? "true" : "false" },
      h("div", { class: "view" }, offlineBanner(), problemBanner(),
        ...(ownFailure ? [failedState()] : [screens[route.screen]()].flat()),
        simulatedNote())));
}

// --- rendering -------------------------------------------------------------------------------------------------------

let shownKey = null;
let shownRoute = null;
let latest = null; // the newest built view, applied by the pending transition if one is running
let transitioning = false;
const arrived = new Set(); // view keys whose content has already arrived (animated once)
const rolled = new Map(); // last shown overview numbers

function focusKey(el) {
  if (!el || el === document.body) return null;
  return el.id ? `#${el.id}` : el.dataset?.fk ? `fk:${el.dataset.fk}` : el.getAttribute?.("href") ? `href:${el.getAttribute("href")}` : null;
}

function findFocus(rootEl, key) {
  if (!key) return null;
  if (key.startsWith("#")) return rootEl.querySelector(key);
  if (key.startsWith("fk:")) return [...rootEl.querySelectorAll("[data-fk]")].find((e) => e.dataset.fk === key.slice(3)) ?? null;
  if (key.startsWith("href:")) return [...rootEl.querySelectorAll("a[href]")].find((e) => e.getAttribute("href") === key.slice(5)) ?? null;
  return null;
}

function commit() {
  const { view, nav, key, settled, focus } = latest;
  root.replaceChildren(view);
  if (nav) window.scrollTo(0, 0);
  if (settled && !arrived.has(key)) {
    arrived.add(key);
    arrive(view);
  } else if (latest.arriveAgain) {
    arrive(view);
  }
  rollNumbers(view, rolled);
  const again = findFocus(view, focus);
  if (again && !again.disabled) {
    again.focus({ preventScroll: true });
    caretToEnd(again);
  }
  else if (nav) {
    const target = view.querySelector("#code:not([disabled]), #email:not([disabled]), h1[tabindex]");
    target?.focus({ preventScroll: true });
  } else if (document.activeElement === document.body) {
    const field = view.querySelector("#code:not([disabled]), #email:not([disabled])");
    field?.focus({ preventScroll: true });
    caretToEnd(field);
  }
}

/** A refocused field keeps its caret after the text (an email field has no selection API, so its value is reset). */
function caretToEnd(el) {
  if (!el || el.tagName !== "INPUT") return;
  const value = el.value;
  el.value = "";
  el.value = value;
}

function build() {
  switch (state.phase) {
    case "configProblem":
      return paperPanel(emptyState("alert", "Configuration needed", null),
        h("ul", { class: "problems" }, state.signInMessage.map((p) => h("li", {}, p))), h("p", { class: "muted small" }, "See web/README.md."));
    case "signedOut": case "awaitingCode": case "busy":
      return signInScreen();
    case "welcome":
      return welcomeScreen();
    case "choose":
      return chooseScreen();
    case "unavailable":
      return unavailableScreen();
    case "ready":
      return dashboard();
    default:
      return loadingScreen();
  }
}

function render({ arrive: arriveAgain = false } = {}) {
  if (!["signedOut", "awaitingCode", "busy"].includes(state.phase)) clearSignInTimers();
  else clearInterval(countdownTimer);
  const route = parseRoute(location.hash);
  const key = viewKey(state.phase === "awaitingCode" || state.phase === "busy" || state.phase === "signedOut"
    ? `signIn:${state.signInStep}` : state.phase, state.workspace?.id, route);
  const focus = latest && !transitioning ? focusKey(document.activeElement) : null;
  const nav = key !== shownKey;
  const direction = nav ? navDirection(shownRoute, route) : "same";
  const settled = state.phase !== "ready" || !loading();
  const view = build();
  latest = { view, nav: nav || (latest?.nav && transitioning), key: `${key}#${state.view}`, settled, arriveAgain,
    focus: nav ? null : focus };
  const first = shownKey === null;
  shownKey = key;
  shownRoute = route;
  if (transitioning) return;
  if (nav && !first) {
    transitioning = true;
    transition(() => {
      transitioning = false;
      commit();
    }, direction);
  } else {
    commit();
  }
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
  // A hosted page starts only under a policy that lets it reach exactly this API and Supabase project.
  const policies = [...document.querySelectorAll("meta[http-equiv]")]
    .filter((meta) => meta.httpEquiv.toLowerCase() === "content-security-policy").map((meta) => meta.content);
  const cspProblem = resolved.ok ? connectSourcesProblem(policies, resolved.config, window.location.hostname) : null;
  if (!resolved.ok || cspProblem) {
    state.phase = "configProblem";
    state.signInMessage = resolved.ok ? [cspProblem] : resolved.problems;
    return render();
  }
  state.config = resolved.config;
  state.session = new Session({ config: state.config, fetchFn: window.fetch.bind(window), storage: window.sessionStorage });
  window.addEventListener("hashchange", () => {
    loader.bump();
    state.problem = null;
    state.retry = null;
    state.assigneeDraft = null;
    if (state.phase === "ready") {
      render(); // the new screen at once (its skeleton), then its data
      loadScreen();
    }
  });
  const connectivity = () => {
    state.online = navigator.onLine !== false;
    if (state.phase === "ready") render();
  };
  window.addEventListener("online", connectivity);
  window.addEventListener("offline", connectivity);
  heroDial.mode = "idle";
  if (state.session.signedIn) await loadAccount();
  else {
    state.phase = "signedOut";
    render();
  }
}

start();
