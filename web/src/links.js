// Links the dashboard builds and reads. A link carries only an opaque job ID from the server: never a token, an email,
// a name or any other value. A job link opens the CARVIS iPhone app (`carvis://job/<id>`), which shows the job after
// sign-in; the web form (`<origin>/#/jobs/<id>`) opens this dashboard, which asks for sign-in first. The route is in
// the fragment, so it never reaches a server log.

import { isSafeID } from "./api.js";

export const APP_JOB_PREFIX = "carvis://job/";

/** `carvis://job/<id>`, or null for anything that is not a server ID. */
export function appJobLink(jobID) {
  return isSafeID(jobID) ? APP_JOB_PREFIX + jobID : null;
}

/** `<origin>/#/jobs/<id>` for an http(s) origin, or null. */
export function webJobLink(origin, jobID) {
  if (!isSafeID(jobID) || typeof origin !== "string" || !/^https?:\/\/[^/?#@\s]+$/.test(origin)) return null;
  return `${origin}/#/jobs/${jobID}`;
}

export const SCREENS = ["overview", "jobs", "team", "integrations", "settings"];

/**
 * The dashboard route from `location.hash`: `{screen}` or `{screen: "job", jobID}` or `{screen: "handoff", jobID}`.
 * Anything else is the overview. Query strings and extra segments are not routes.
 */
export function parseRoute(hash) {
  const parts = String(hash || "").replace(/^#\/?/, "").split("/");
  if (parts.length === 1 && SCREENS.includes(parts[0])) return { screen: parts[0] };
  if (parts.length === 2 && parts[0] === "jobs" && isSafeID(parts[1])) return { screen: "job", jobID: parts[1] };
  if (parts.length === 3 && parts[0] === "jobs" && isSafeID(parts[1]) && parts[2] === "iphone") {
    return { screen: "handoff", jobID: parts[1] };
  }
  return { screen: "overview" };
}

export function routeHash(route) {
  if ((route.screen === "job" || route.screen === "handoff") && isSafeID(route.jobID)) {
    return route.screen === "job" ? `#/jobs/${route.jobID}` : `#/jobs/${route.jobID}/iphone`;
  }
  return `#/${SCREENS.includes(route.screen) ? route.screen : "overview"}`;
}
