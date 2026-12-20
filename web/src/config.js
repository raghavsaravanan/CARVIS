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
