// Supabase email sign-in over its REST API, exactly as the iPhone app does it (ios/Carvis/Carvis/Auth/SupabaseAuth.swift):
// a code is emailed (`create_user: false`: accounts are provisioned, never self-created), the person types it, and
// `verify` returns the session. The request carries a PKCE challenge like the app's, so the emailed link can only ever
// carry a one-time auth code back to `carvis://auth-callback` (the iPhone app), never an access token in a URL. The
// dashboard keeps the verifier in memory only and never exchanges a link.
//
// The session (access token, refresh token, expiry) lives in this tab's sessionStorage only: never in localStorage, a
// cookie or a URL, and never logged. Sign-out and any 401 clear it.

export const APP_CALLBACK = "carvis://auth-callback";
export const SESSION_KEY = "carvis.web.session";

export class AuthFailure extends Error {
  /** kind: rejected | rateLimited | unavailable | malformed */
  constructor(kind) {
    super(kind);
    this.kind = kind;
  }
}

function post(config, path, body, extraHeaders = {}) {
  return {
    url: `${config.supabaseURL}/auth/v1/${path}`,
    init: {
      method: "POST",
      headers: { "Content-Type": "application/json", apikey: config.supabasePublishableKey, ...extraHeaders },
      body: JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
    },
  };
}

/** Sends the sign-in email (code, and a link for the iPhone app). */
export function codeRequest(config, email, codeChallenge) {
  return post(config, `otp?redirect_to=${encodeURIComponent(APP_CALLBACK)}`, {
    email,
    create_user: false,
    code_challenge: codeChallenge,
    code_challenge_method: "s256",
  });
}

export function verifyRequest(config, email, code) {
  return post(config, "verify", { type: "email", email, token: code });
}

export function refreshRequest(config, refreshToken) {
  return post(config, "token?grant_type=refresh_token", { refresh_token: refreshToken });
}

export function signOutRequest(config, accessToken) {
  return post(config, "logout", {}, { Authorization: `Bearer ${accessToken}` });
}

export function failureFor(status) {
  if (status === 429) return new AuthFailure("rateLimited");
  if (status >= 400 && status < 500) return new AuthFailure("rejected");
  return new AuthFailure("unavailable");
}

/** A token response (`verify`, `token`) as a session: `{accessToken, refreshToken, expiresAt}` (ms since epoch). */
export function sessionFrom(status, bodyText, now) {
  if (status < 200 || status > 299) throw failureFor(status);
  let raw;
  try {
    raw = JSON.parse(bodyText);
  } catch {
    throw new AuthFailure("malformed");
  }
  const ok = raw && typeof raw.access_token === "string" && raw.access_token !== ""
    && typeof raw.refresh_token === "string" && raw.refresh_token !== ""
    && typeof raw.expires_in === "number" && raw.expires_in > 0;
  if (!ok) throw new AuthFailure("malformed");
  return { accessToken: raw.access_token, refreshToken: raw.refresh_token, expiresAt: now + raw.expires_in * 1000 };
}

/** Refresh a minute early, so a request never leaves with a token about to expire. */
export function needsRefresh(session, now) {
  return session.expiresAt - now < 60_000;
}

// --- PKCE (RFC 7636) -------------------------------------------------------------------------------------------------

export function base64URL(bytes) {
  let text = "";
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function newVerifier(crypto = globalThis.crypto) {
  return base64URL(crypto.getRandomValues(new Uint8Array(32)));
}

export async function codeChallenge(verifier, crypto = globalThis.crypto) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64URL(new Uint8Array(digest));
}

// --- input rules (as the app) ----------------------------------------------------------------------------------------

export function isPlausibleEmail(text) {
  const value = String(text).trim();
  const at = value.indexOf("@");
  if (value.length > 254 || at < 1 || value.indexOf("@", at + 1) !== -1 || /\s/.test(value)) return false;
  const domain = value.slice(at + 1);
  return domain.includes(".") && !domain.startsWith(".") && !domain.endsWith(".");
}

/** Supabase email codes are 6 digits (8 on some projects); accept 6 to 8 ASCII digits only. */
export function normalizedCode(text) {
  const digits = String(text).replace(/\s/g, "");
  return /^[0-9]{6,8}$/.test(digits) ? digits : null;
}

export function signInText(failure, sending) {
  switch (failure?.kind) {
    case "rejected":
      return sending
        ? "That address cannot sign in. CARVIS accounts are set up for you; check the address."
        : "That code did not work. Send a new email and use the newest code.";
    case "rateLimited":
      return "Too many attempts. Wait a minute and try again.";
    default:
      return "Sign-in is unavailable right now. Try again shortly.";
  }
}

// --- the stored session ----------------------------------------------------------------------------------------------

/** The session in `storage` (sessionStorage in the browser), or null when absent or not a session. */
export function loadSession(storage) {
  let raw;
  try {
    raw = JSON.parse(storage.getItem(SESSION_KEY) ?? "null");
  } catch {
    raw = null;
  }
  const ok = raw && typeof raw.accessToken === "string" && raw.accessToken !== ""
    && typeof raw.refreshToken === "string" && raw.refreshToken !== "" && Number.isFinite(raw.expiresAt);
  if (!ok) {
    storage.removeItem(SESSION_KEY);
    return null;
  }
  return { accessToken: raw.accessToken, refreshToken: raw.refreshToken, expiresAt: raw.expiresAt };
}

export function saveSession(storage, session) {
  storage.setItem(SESSION_KEY, JSON.stringify({
    accessToken: session.accessToken, refreshToken: session.refreshToken, expiresAt: session.expiresAt,
  }));
}

/** Everything the dashboard stored in this tab, the session included. */
export function clearAll(storage) {
  storage.clear();
}
