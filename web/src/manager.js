// The manager dashboard's rules, as pure values: the same role model and copy as the iPhone app's manager journey
// (ios/Carvis/Carvis/Manager/ManagerJourney.swift). The server's role decides what is shown; nothing here grants
// anything, and the server checks every request again. Every failure is shown, and a write is sent again only when the
// manager presses "Try again", and only where repeating it is safe.

// --- kind of shop ----------------------------------------------------------------------------------------------------

/** personal | real | demonstration | fixture, from the server's markers (`kind`, `simulated`, `demonstration`). */
export function shopKind(workspace) {
  if (!workspace || workspace.kind !== "shop") return "personal";
  if (workspace.demonstration === true) return "demonstration";
  if (workspace.simulated === true) return "fixture";
  return "real";
}

export function isSimulated(kind) {
  return kind === "demonstration" || kind === "fixture";
}

/** The label shown next to the shop's name on every screen; null for a real shop. */
export function shopLabel(kind) {
  if (kind === "demonstration") return "Simulated shop · Demonstration";
  if (kind === "fixture") return "Simulated shop · Fixed members";
  return null;
}

/**
 * Whether one row (a job, a vehicle, an invitation) carries its own "Simulated" tag. A simulated shop is marked once,
 * by its label beside the shop's name and the footer of every screen; a row is tagged only where it differs from its
 * shop, as a simulated job in a real shop would.
 */
export function rowNeedsSimTag(kind, simulated) {
  return simulated === true && !isSimulated(kind);
}

export const SIMULATED_NOTE = "Simulated data. Nothing here is sent to or synchronized with any shop system.";

export function invitationsAvailable(kind) {
  return kind === "real" || kind === "demonstration";
}

export function invitationsUnavailableReason(kind) {
  if (kind === "fixture") {
    return "This simulated shop has fixed members, so it takes no invitations. Create your own simulated shop in the CARVIS app to rehearse inviting.";
  }
  if (kind === "personal") return "Invitations belong to a shop. Your personal workspace has only you.";
  return null;
}

export function invitationScope(kind, shopName) {
  return kind === "demonstration"
    ? `Admits one person, as a technician, to ${shopName} only. It is a simulated shop: the invitation never gives access to a real shop.`
    : `Admits one person, as a technician, to ${shopName} only: their assigned jobs and this shop's vehicles. No manager controls.`;
}

/** The invitation's scope in one line, for the Team screen; the confirmation keeps the full `invitationScope`. */
export function invitationLine(kind, shopName) {
  return ["One technician", `${shopName} only`, "Works once", "Expires in 7 days",
    kind === "demonstration" ? "Simulated shop" : null].filter(Boolean).join(" · ");
}

// --- access ----------------------------------------------------------------------------------------------------------

/** What the signed-in member may see and do here, from the server's role alone. */
export function access(userID, role, kind) {
  const isManager = kind !== "personal" && (role === "owner" || role === "admin");
  const isOwner = kind !== "personal" && role === "owner";
  return Object.freeze({
    userID: userID ?? null,
    role: role ?? null,
    kind,
    isManager,
    isOwner,
    canUseDashboard: isManager,
    canManageJobs: isManager,
    canAcknowledge: isManager,
    canListMembers: isOwner,
    canSeeInvitations: isManager && invitationsAvailable(kind),
    canInvite: isManager && invitationsAvailable(kind),
    canSeeIntegrations: isManager,
  });
}

/** Whether a workspace opens the dashboard, and the visible reason when it does not. */
export function dashboardAvailability(workspace) {
  const kind = shopKind(workspace);
  if (kind === "personal") {
    return { available: false, message: "Not available. The manager dashboard is for a shop's owners and managers; your personal workspace has no shop to manage." };
  }
  if (!access(null, workspace.role, kind).canUseDashboard) {
    return { available: false, message: "Not available. Only an owner or manager of this shop can use the dashboard. Your jobs are in the CARVIS iPhone app." };
  }
  return { available: true, message: null };
}

export function roleTitle(role) {
  if (role === "owner") return "Owner";
  if (role === "admin") return "Manager";
  return "Technician";
}

/** Assignee choices: an owner chooses among active members; an admin, who cannot list them, itself or nobody. */
export function assigneeChoices(acc, members) {
  const choices = [{ id: null, title: "Unassigned" }];
  if (Array.isArray(members) && acc.canListMembers) {
    if (acc.userID) choices.push({ id: acc.userID, title: "You" });
    for (const m of members) if (m.user_id !== acc.userID) choices.push({ id: m.user_id, title: memberName(m) });
  } else if (acc.userID && acc.isManager) {
    choices.push({ id: acc.userID, title: "You" });
  }
  return choices;
}

export function assigneeLimitNote(acc) {
  return acc.isManager && !acc.canListMembers
    ? "Only an owner can see the team list, so you can assign a job to yourself or leave it unassigned."
    : null;
}

/** A person's name for the page: the display name, or the email's local part tidied ("tyler.brooks" → "Tyler Brooks"). */
export function memberName(member) {
  return member.display_name || nameFromEmail(member.email) || "A technician";
}

/**
 * The local part of an email address, tidied for display: separators become spaces and each word is capitalised. It is
 * the address, readably, never an invented name; null when there is no usable local part.
 */
export function nameFromEmail(email) {
  if (typeof email !== "string") return null;
  const at = email.indexOf("@");
  const local = (at === -1 ? email : email.slice(0, at)).replace(/\+.*$/, "");
  const words = local.split(/[._\-\s]+/).filter((w) => /[A-Za-z0-9]/.test(w));
  if (!words.length) return null;
  return words.map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()).join(" ");
}

/** One or two initials for an avatar, from a name ("Tyler Brooks" → "TB", "George" → "G"); "?" when there is none. */
export function initials(name) {
  const words = String(name ?? "").trim().split(/\s+/).filter((w) => /[A-Za-z0-9]/.test(w));
  if (!words.length) return "?";
  const first = [...words[0]].find((c) => /[A-Za-z0-9]/.test(c)) ?? "";
  const last = words.length > 1 ? [...words[words.length - 1]].find((c) => /[A-Za-z0-9]/.test(c)) ?? "" : "";
  return (first + last).toUpperCase() || "?";
}

/** Who a job is assigned to, in words; never guesses a name it cannot read. */
export function assigneeText(assignee, me, members) {
  if (!assignee) return "Unassigned";
  if (assignee === me) return "You";
  const member = Array.isArray(members) ? members.find((m) => m.user_id === assignee) : null;
  return member ? memberName(member) : "A technician";
}

/** "you" in the middle of a sentence ("Acknowledged by you."), a name otherwise. */
function byWhom(id, me, members) {
  const who = assigneeText(id, me, members);
  return who === "You" ? "you" : who;
}

// --- jobs ------------------------------------------------------------------------------------------------------------

export function statusTitle(status) {
  return { scheduled: "Upcoming", in_progress: "In progress", completed: "Completed", cancelled: "Cancelled" }[status]
    ?? "Status not shown";
}

export function jobTitle(job) {
  return job.reference ? `RO ${job.reference} · ${job.title}` : job.title;
}

export function vehicleText(vehicle) {
  return vehicle ? `${vehicle.year} ${vehicle.make} ${vehicle.model}` : "Vehicle not shown";
}

export function jobGroups(jobs) {
  return {
    inProgress: jobs.filter((j) => j.status === "in_progress"),
    upcoming: jobs.filter((j) => j.status === "scheduled"),
    completed: jobs.filter((j) => j.status === "completed"),
    cancelled: jobs.filter((j) => !["in_progress", "scheduled", "completed"].includes(j.status)),
  };
}

/** The Jobs screen's filters, in order, with what each shows. */
export const JOB_FILTERS = Object.freeze([
  { id: "all", title: "All" },
  { id: "inProgress", title: "In progress" },
  { id: "upcoming", title: "Upcoming" },
  { id: "completed", title: "Completed" },
  { id: "cancelled", title: "Cancelled" },
]);

/** The jobs a filter shows, in the screen's order (in progress, upcoming, completed, cancelled). */
export function filteredJobs(jobs, filter) {
  const g = jobGroups(jobs);
  if (filter in g) return g[filter];
  return [...g.inProgress, ...g.upcoming, ...g.completed, ...g.cancelled];
}

/** How many jobs each filter shows. */
export function filterCounts(jobs) {
  const g = jobGroups(jobs);
  return { all: jobs.length, inProgress: g.inProgress.length, upcoming: g.upcoming.length, completed: g.completed.length,
    cancelled: g.cancelled.length };
}

/** The colour family of a status chip: live (in progress), waiting (upcoming), done (completed), off (anything else). */
export function statusTone(status) {
  return { in_progress: "live", scheduled: "waiting", completed: "done" }[status] ?? "off";
}

/** Jobs whose observations the overview reads: open ones, at most `limit`, so a big shop is not a request per job. */
export function jobsToScan(jobs, limit = 20) {
  return jobs.filter((j) => j.status === "in_progress" || j.status === "scheduled").slice(0, limit);
}

/** Overview counts and the unacknowledged observations, oldest first. */
export function overview(jobs, observationsByJob) {
  const attention = [];
  for (const job of jobs) {
    for (const o of observationsByJob[job.id] ?? []) if (!o.acknowledged_by) attention.push({ job, observation: o });
  }
  attention.sort((a, b) => (a.observation.created_at + a.observation.id < b.observation.created_at + b.observation.id ? -1 : 1));
  return {
    inProgress: jobs.filter((j) => j.status === "in_progress").length,
    scheduled: jobs.filter((j) => j.status === "scheduled").length,
    completed: jobs.filter((j) => j.status === "completed").length,
    attention,
  };
}

/**
 * The floor: one entry per technician, with the job they are on. Built only from what the dashboard already read (the
 * shop's jobs and, for an owner, its members): it is a picture of the jobs at the last read, not a live feed, and it
 * never says who is talking to CARVIS. With members: every technician (role "member") and anyone else with an open job;
 * without them: whoever has an open job. Each entry is `{ id, name, you, state, job, upcoming }`, `state` being
 * "working" (a job in progress), "next" (only upcoming jobs) or "free"; working first, then next, then free, by name.
 */
export function floor(jobs, members, me) {
  const open = (jobs ?? []).filter((j) => j.assignee_user_id && (j.status === "in_progress" || j.status === "scheduled"));
  const ids = [];
  const add = (id) => { if (id && !ids.includes(id)) ids.push(id); };
  if (Array.isArray(members)) for (const m of members) if (m.role === "member") add(m.user_id);
  for (const j of open) add(j.assignee_user_id);
  const rank = { working: 0, next: 1, free: 2 };
  return ids.map((id) => {
    const mine = open.filter((j) => j.assignee_user_id === id);
    const working = mine.find((j) => j.status === "in_progress") ?? null;
    const upcoming = mine.filter((j) => j.status === "scheduled");
    const state = working ? "working" : upcoming.length ? "next" : "free";
    return { id, name: assigneeText(id, me, members), you: id === me, state, job: working ?? upcoming[0] ?? null,
      upcoming: upcoming.length };
  }).sort((a, b) => (rank[a.state] - rank[b.state]) || a.name.localeCompare(b.name));
}

/** Assignment and cancellation are offered only on an open job, and only to a manager. */
export function canChangeJob(acc, job) {
  return acc.canManageJobs && (job.status === "scheduled" || job.status === "in_progress");
}

export function summaryText(job) {
  if (job.status !== "completed") return null;
  return job.completion_summary ?? "No completion summary was recorded, or its text is no longer available.";
}

// --- observations ----------------------------------------------------------------------------------------------------

export function observationText(o) {
  return o.text_available && typeof o.text === "string" ? o.text : "Text no longer available";
}

export function observationStatus(o) {
  return o.acknowledged_by ? "Acknowledged" : "Needs review";
}

/**
 * A job's activity (Figma W03 "Job activity"), built only from the job's own times and its observations, as the
 * iPhone app's `JobActivity.timeline` does: the events table has no read route, so nothing else is shown and nothing
 * is invented. Oldest first; equal or unreadable times keep the order below. Each item is
 * `{ id, kind, at, title, detail, accent, observation }`; `observation` is set on an observation's own item.
 */
export function jobTimeline(job, observations, me, members) {
  const items = [{ id: "created", kind: "created", at: job.created_at, title: "Job created", detail: null, accent: null }];
  if (job.started_at) {
    items.push({ id: "started", kind: "started", at: job.started_at, title: "Job started",
      detail: "The vehicle was confirmed and the job started.", accent: null });
  }
  for (const o of observations ?? []) {
    items.push({ id: `observation-${o.id}`, kind: "observation", at: o.created_at, title: observationText(o),
      detail: `${assigneeText(o.author_user_id, me, members)} recorded an observation.`,
      accent: o.acknowledged_by ? null : "Needs manager review", observation: o });
    if (o.acknowledged_by) {
      items.push({ id: `acknowledged-${o.id}`, kind: "acknowledged", at: o.acknowledged_at ?? o.created_at,
        title: "Manager review",
        detail: `Acknowledged by ${byWhom(o.acknowledged_by, me, members)}. Additional work not authorized.`,
        accent: null });
    }
  }
  if (job.status === "completed" && job.completed_at) {
    items.push({ id: "completed", kind: "completed", at: job.completed_at, title: "Job completed",
      detail: summaryText(job), accent: null });
  }
  const time = (item) => {
    const t = Date.parse(item.at);
    return Number.isNaN(t) ? Number.POSITIVE_INFINITY : t;
  };
  // Infinity - Infinity is NaN, which is falsy: two unreadable times also keep their order.
  return items.map((item, index) => ({ item, index }))
    .sort((a, b) => (time(a.item) - time(b.item)) || (a.index - b.index)).map(({ item }) => item);
}

/** What a member may do here, in words (Figma W04 "Access"); from the role alone. */
export function accessTitle(role) {
  if (role === "owner") return "Shop administration";
  if (role === "admin") return "Shop management";
  return "Assigned work";
}

export const REVIEW_NOTE ="Review it with the technician in the shop. Acknowledging records that you read it; it does not approve any additional work.";
export const AUTHORIZATION_NOTE = "Work authorization: unchanged. Acknowledging approves no additional work.";

// --- invitations -----------------------------------------------------------------------------------------------------

export function invitationTitle(status) {
  return { pending: "Pending", accepted: "Accepted", revoked: "Revoked", expired: "Expired" }[status] ?? "Status not shown";
}

export function canRevoke(invitation) {
  return invitation.status === "pending";
}

// --- integrations (fixed list; claims no sync) -----------------------------------------------------------------------

export function integrationName(i) {
  return { nhtsa_vpic: "NHTSA VIN decode", shop_system: "Tekmetric", motor: "MOTOR", carvis_brain: "CARVIS Brain" }[i.id]
    ?? "Integration";
}

export function integrationCategory(i) {
  return { nhtsa_vpic: "Vehicle identity", shop_system: "Shop management", motor: "Repair information",
    carvis_brain: "Reviewed repair evidence" }[i.id] ?? "Other";
}

export function integrationStatus(i) {
  switch (i.status) {
    case "available": return "Available · Public VIN data, no account needed";
    case "not_connected": return i.simulated ? "Not connected · Jobs here are simulated; nothing is sent"
      : "Not connected · Jobs are kept in CARVIS only";
    case "licence_required": return "Unavailable · Licence required";
    case "synthetic": return "Simulated evidence only · Not for repair";
    case "unavailable": return "Unavailable";
    default: return "Status not shown";
  }
}

export const INTEGRATIONS_FOOTER = "This list is fixed. CARVIS connects to no shop system in this version, and nothing is synchronized. A provider can be enabled only after its authorization and an approved data agreement.";

// --- problems --------------------------------------------------------------------------------------------------------

const SIGNED_OUT = "Your session has ended. Sign in again.";

export const INVITATION_UNCERTAIN = Object.freeze({
  message: "CARVIS did not answer, so no code can be shown. An invitation may have been made: check the list, revoke any you do not need, then invite again.",
  next: "reload",
});

/**
 * What a failed request tells the manager, and what happens next: reload | leave | retry | signedOut | none.
 * Copy is decided here from the status and code, never from the server's message. `operation` is one of listJobs,
 * readJob, assign, cancel, acknowledge, observations, vehicles, members, invitations, invite, revoke, integrations,
 * account.
 */
export function problemFrom(failure, operation) {
  const p = (message, next = "none") => ({ message, next });
  switch (failure?.kind) {
    case "unauthorized":
      return p(SIGNED_OUT, "signedOut");
    case "notFound":
      switch (operation) {
        case "listJobs": case "members": case "invitations": case "invite": case "integrations": case "vehicles":
          return p("This shop is no longer available to you. Choose another shop in Settings.");
        case "acknowledge": return p("This observation is no longer available to you.", "leave");
        case "revoke": return p("This invitation is no longer available to you. The list has been reloaded.", "reload");
        default: return p("This job is no longer available to you.", "leave");
      }
    case "forbidden":
      if (operation === "members") return p("Only an owner of this shop can see its team list.");
      if (["invite", "invitations", "revoke"].includes(operation)) {
        return p("Invitations here are not available to you: you no longer manage this shop, or its members are fixed.");
      }
      return p("Your role in this shop does not allow this. Your role may have changed; reload the shop.");
    case "conflict":
      switch (failure.code) {
        case "job_version_conflict":
          return p("This job changed elsewhere. It has been reloaded; review it and try again.", "reload");
        case "job_state_conflict":
          return p("This job's status no longer allows this. It has been reloaded.", "reload");
        case "invitation_unavailable":
          return operation === "revoke"
            ? p("This invitation was already accepted, so it cannot be revoked. The list has been reloaded.", "reload")
            : p("This invitation can no longer be used.", "reload");
        default:
          return p("This changed meanwhile. It has been reloaded; review it and try again.", "reload");
      }
    case "invalid":
      if (failure.code === "assignee_invalid") {
        return p("That person is not an active member of this shop. Choose someone else.", "reload");
      }
      return p("CARVIS could not accept this request. Reload and try again.", "reload");
    case "rateLimited":
      // A 429 is a refusal before anything is written (the server checks its limit before the insert), so a
      // rate-limited invitation create made nothing; it is still never retried by itself.
      return operation === "invite"
        ? p("Too many invitations in a short time. No invitation was made. Wait a minute, then invite again.")
        : p("Too many changes in a short time. Wait a moment, then try again.", "retry");
    case "transport":
      return operation === "invite" ? INVITATION_UNCERTAIN
        : p("CARVIS could not be reached. Nothing more is sent until you press Try again.", "retry");
    case "unavailable":
      if (operation === "invite") return INVITATION_UNCERTAIN;
      return failure.retryable
        ? p("CARVIS is unavailable right now. Nothing more is sent until you press Try again.", "retry")
        : p("CARVIS could not do this right now. Reload before trying again.", "reload");
    case "unsupportedClient":
      return p("This version of the dashboard is no longer supported. Reload the page.");
    default:
      return p("CARVIS could not do this right now. Reload before trying again.", "reload");
  }
}

// --- one write at a time ---------------------------------------------------------------------------------------------

/**
 * The dashboard's writes: one in flight at a time across the whole page; a second press while one is sending does
 * nothing. A reply for anything but the write in flight is ignored. "Try again" is allowed only for the same write,
 * only after a retryable failure, and only by the manager's press.
 */
export class WriteGate {
  #inFlight = null;
  #failed = null;
  problem = null;

  get isSending() {
    return this.#inFlight !== null;
  }

  get inFlight() {
    return this.#inFlight;
  }

  /** True when `write` may be sent now; it is then in flight. */
  begin(write) {
    if (this.#inFlight !== null) return false;
    this.#inFlight = write;
    this.#failed = null;
    this.problem = null;
    return true;
  }

  succeed(write) {
    if (this.#inFlight !== write) return false;
    this.#inFlight = null;
    return true;
  }

  fail(write, problem) {
    if (this.#inFlight !== write) return false;
    this.#inFlight = null;
    this.problem = problem;
    this.#failed = problem?.next === "retry" ? write : null;
    return true;
  }

  canRetry(write) {
    return this.#inFlight === null && this.#failed === write;
  }

  /** Forget everything (a workspace change or sign-out); a late reply is then ignored. */
  reset() {
    this.#inFlight = null;
    this.#failed = null;
    this.problem = null;
  }
}
