// The one client for `/v1` (docs/architecture/05-api-v1.md "Conventions"), as the iPhone app's V1Client: a bearer
// token, `X-Workspace-Id` only where a route takes it, the error envelope. Every request is sent once: nothing here
// retries, a write least of all. A 401 ends the session (the caller signs out). IDs come from the server and are
// checked before they go into a path. Requests never carry cookies (`credentials: "omit"`).

const SAFE_ID = /^[A-Za-z0-9_-]{1,128}$/;
const KEY = /^[A-Za-z0-9._:-]{1,128}$/;

export function isSafeID(id) {
  return typeof id === "string" && SAFE_ID.test(id);
}

export function isValidKey(key) {
  return typeof key === "string" && KEY.test(key);
}

function safe(id) {
  if (!isSafeID(id)) throw new ApiFailure({ kind: "malformed" });
  return id;
}

export const Paths = Object.freeze({
  me: () => "/v1/me",
  workspaces: () => "/v1/workspaces",
  vehicles: () => "/v1/vehicles",
  jobs: (workspaceID) => `/v1/workspaces/${safe(workspaceID)}/jobs`,
  job: (id) => `/v1/jobs/${safe(id)}`,
  observations: (jobID) => `/v1/jobs/${safe(jobID)}/observations`,
  acknowledge: (observationID) => `/v1/observations/${safe(observationID)}/acknowledge`,
  members: (workspaceID) => `/v1/workspaces/${safe(workspaceID)}/members`,
  invitations: (workspaceID) => `/v1/workspaces/${safe(workspaceID)}/invitations`,
  invitation: (id) => `/v1/invitations/${safe(id)}`,
  integrations: (workspaceID) => `/v1/workspaces/${safe(workspaceID)}/integrations`,
});

export class ApiFailure extends Error {
  /**
   * kind: unauthorized | forbidden | notFound | conflict | invalid | rateLimited | unavailable | unsupportedClient
   * | malformed | transport. `code` and `details` come from the envelope; `retryable` from the envelope or status.
   */
  constructor({ kind, status = 0, code = null, details = {}, retryable = false }) {
    super(kind);
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.details = details;
    this.retryable = retryable;
  }
}

/**
 * The request exactly as sent: `{url, init}`. `query` is an object of strings; `workspace` becomes `X-Workspace-Id`;
 * `idempotencyKey` must be a valid key. `token` is the access token and goes only into `Authorization`.
 */
export function buildRequest(apiBaseURL, { method = "GET", path, query, body, workspace, idempotencyKey }, token) {
  if (typeof path !== "string" || !path.startsWith("/v1/") || path.includes("..") || path.includes("?")
      || path.includes("#")) {
    throw new ApiFailure({ kind: "malformed" });
  }
  if (typeof token !== "string" || token === "") throw new ApiFailure({ kind: "unauthorized", status: 401 });
  const url = new URL(apiBaseURL + path);
  for (const [name, value] of Object.entries(query || {})) {
    if (value !== undefined && value !== null) url.searchParams.set(name, String(value));
  }
  const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
  if (workspace !== undefined) headers["X-Workspace-Id"] = safe(workspace);
  if (idempotencyKey !== undefined) {
    if (!isValidKey(idempotencyKey)) throw new ApiFailure({ kind: "invalid", code: "validation_failed" });
    headers["Idempotency-Key"] = idempotencyKey;
  }
  const init = { method, headers, cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  return { url: url.toString(), init };
}

/** A non-2xx answer as a failure, from its status and envelope (unknown codes by status and `retryable`). */
export function failureFrom(status, bodyText) {
  let envelope = null;
  try {
    envelope = JSON.parse(bodyText)?.error ?? null;
  } catch {
    envelope = null;
  }
  const code = typeof envelope?.code === "string" ? envelope.code : null;
  const details = envelope?.details && typeof envelope.details === "object" ? envelope.details : {};
  const retryable = typeof envelope?.retryable === "boolean" ? envelope.retryable : status === 429 || status === 503;
  const kind = {
    401: "unauthorized", 403: "forbidden", 404: "notFound", 409: "conflict", 422: "invalid", 426: "unsupportedClient",
    429: "rateLimited",
  }[status] ?? (status >= 400 && status < 500 ? "invalid" : "unavailable");
  return new ApiFailure({ kind, status, code, details, retryable });
}

/**
 * Sends one request with `fetchFn` (the browser's fetch, or a test double) and returns the decoded JSON body, or null
 * for 204. Throws `ApiFailure`. Never retries.
 */
export async function send(fetchFn, apiBaseURL, request, token, timeoutMs = 20_000) {
  const { url, init } = buildRequest(apiBaseURL, request, token);
  const controller = typeof AbortController === "function" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let response;
  try {
    response = await fetchFn(url, controller ? { ...init, signal: controller.signal } : init);
  } catch {
    throw new ApiFailure({ kind: "transport", retryable: true });
  } finally {
    if (timer) clearTimeout(timer);
  }
  const text = await response.text().catch(() => "");
  if (response.status < 200 || response.status > 299) throw failureFrom(response.status, text);
  if (response.status === 204 || text === "") return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiFailure({ kind: "malformed" });
  }
}
