// The dashboard's configuration: where the CARVIS API is, and the Supabase project's public URL and publishable key
// (the same public values the iPhone app carries). Nothing here is a secret. `web/config.js` holds the defaults;
// an untracked `web/config.local.js` overrides them (web/README.md). A secret or service key is refused outright.

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** A base URL the dashboard may call: https, or http on a loopback host; no credentials, query or fragment. */
export function acceptedBaseURL(raw) {
  if (typeof raw !== "string" || raw.trim() === "") return null;
  let url;
  try {
    url = new URL(raw.trim());
  } catch {
    return null;
  }
  const secure = url.protocol === "https:" || (url.protocol === "http:" && LOOPBACK.has(url.hostname));
  if (!secure || url.username || url.password || url.search || url.hash) return null;
  return url.origin + url.pathname.replace(/\/+$/, "");
}

/** True for a value that must never be in a browser: a Supabase secret key or a service-role JWT. */
export function looksSecret(key) {
  if (typeof key !== "string") return false;
  if (key.startsWith("sb_secret_")) return true;
  const parts = key.split(".");
  if (parts.length !== 3) return false;
  try {
    const payload = JSON.parse(atob(parts[1].replace(/-/g, "+").replace(/_/g, "/")));
    return payload?.role === "service_role";
  } catch {
    return false;
  }
}

/**
 * The checked configuration, or the problems that stop the dashboard from starting. `overrides` (from
 * config.local.js) wins over `defaults` key by key; unknown keys are ignored.
 */
export function resolveConfig(defaults, overrides) {
  const merged = { ...(defaults || {}), ...(overrides || {}) };
  const problems = [];
  const apiBaseURL = acceptedBaseURL(merged.apiBaseURL);
  const supabaseURL = acceptedBaseURL(merged.supabaseURL);
  const key = typeof merged.supabasePublishableKey === "string" ? merged.supabasePublishableKey.trim() : "";
  if (!apiBaseURL) problems.push("apiBaseURL must be an https:// URL (http:// only for localhost).");
  if (!supabaseURL) problems.push("supabaseURL must be the Supabase project's https:// URL.");
  if (!key) problems.push("supabasePublishableKey must be the project's publishable (anon) key.");
  if (looksSecret(key)) problems.push("supabasePublishableKey is a secret or service key. Use the publishable key.");
  if (problems.length) return { ok: false, problems };
  return { ok: true, config: Object.freeze({ apiBaseURL, supabaseURL, supabasePublishableKey: key }) };
}

// --- the page's Content-Security-Policy (connect-src) ----------------------------------------------------------------

/** The exact `connect-src` a hosted page needs: the page itself, the CARVIS API and the Supabase project. */
export function pinnedConnectSources(config) {
  const origins = new Set(["'self'", new URL(config.apiBaseURL).origin, new URL(config.supabaseURL).origin]);
  return `connect-src ${[...origins].join(" ")}`;
}

function connectSources(policy) {
  for (const directive of String(policy).split(";")) {
    const [name, ...sources] = directive.trim().toLowerCase().split(/\s+/);
    if (name === "connect-src") return new Set(sources);
  }
  return null;
}

/**
 * Why this page must not start, or null. A page served from a loopback host keeps the checked-in local-development
 * policy (index.html). Any other (hosted) page needs a policy whose `connect-src` is exactly `pinnedConnectSources`:
 * policies intersect, so one exact policy is enough. `policies` are the contents of the page's CSP meta elements.
 */
export function connectSourcesProblem(policies, config, pageHostname) {
  if (LOOPBACK.has(pageHostname)) return null;
  const expected = connectSources(pinnedConnectSources(config));
  const exact = (policies || []).some((policy) => {
    const sources = connectSources(policy);
    return sources !== null && sources.size === expected.size && [...expected].every((s) => sources.has(s));
  });
  return exact ? null : `This page's Content-Security-Policy must allow exactly "${pinnedConnectSources(config)}" `
    + "for this configuration (web/README.md, Hosting).";
}
