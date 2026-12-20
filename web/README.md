# CARVIS manager web dashboard (M4-13)

The manager dashboard of the approved design (Figma `U6DVzW9wAU8Y6sHP8cYQTW`, page "07 · Manager web", W01–W06), on
the same `/v1` API, sign-in and roles as the iPhone app ([roadmap 15](../docs/architecture/15-m4-m5-roadmap.md),
M4-13). It is the only web surface `AGENTS.md` permits. Plain HTML, CSS and ES modules: no build step, no runtime
dependency, no CDN script.

## Screens

| Design | Here | API |
| --- | --- | --- |
| W01 Overview | Jobs in progress, observations that need review (open jobs, at most 20 read), completed count, active jobs | `GET /v1/workspaces/{id}/jobs`, `GET /v1/jobs/{id}/observations` |
| W02 Jobs | Every job of the shop, grouped (in progress, upcoming, completed, cancelled), with the vehicle and assignee | jobs, `GET /v1/vehicles` (`X-Workspace-Id`), `GET /v1/workspaces/{id}/members` (owners) |
| W03 Job details | Vehicle, status and times, completion summary, observations; assign, reassign, unassign and cancel (`PATCH /v1/jobs/{id}` with the version on screen, after a confirmation); acknowledge an observation (`POST /v1/observations/{id}/acknowledge`, after a confirmation that says it approves no work) | as listed |
| W04 Team | Members (owners only; an admin is told why), invitations with their status, create one (explicit, never resent; the link and code are shown once, in memory, until dismissed), revoke a pending one | `GET/POST /v1/workspaces/{id}/invitations`, `DELETE /v1/invitations/{id}` |
| W05 Integrations | The fixed list; nothing claims a connection or a sync | `GET /v1/workspaces/{id}/integrations` |
| W06 Mobile handoff | "Continue on your iPhone": a QR code of the job's app link (drawn locally, `src/qr.js`), and both links to copy | none |

**Visual system.** The "CARVIS / Website light" colours, Archivo for headings, Inter for the interface and IBM Plex
Mono only where characters must line up (a code, a VIN), all self-hosted in `fonts/` (OFL) and allowed by
`font-src 'self'`. The layout follows the design program's voice-first direction rather than Figma 07's boxes: open
lists with hairlines instead of table strips, cards only where something is tappable (observations to review, the
created invitation), line icons drawn in `src/icons.js` (24-unit grid, 1.6 stroke, built with `createElementNS`), status
chips, initials avatars, and pill buttons. People are shown by display name, or the email's local part tidied
(`memberName`), never by address. "Simulated data · Not for repair" is the quiet foot of every screen of a simulated
shop, and the shop's label stays in the sidebar; a row is tagged "Simulated" only where it differs from its shop
(`rowNeedsSimTag`: a simulated job in a real shop). The CARVIS dial (`src/dial.js`) is a
decorative SVG ray ring: large on the sign-in screen (it answers typing, sweeps while CARVIS checks, locks on
success, contracts on an error) and small in the sidebar (it sweeps while a screen loads or a write is sending).
W03's "Job activity" is built from the job's own times and its observations (`jobTimeline`), with no API change.

**Motion** (`src/motion.js`, `src/fx.js`): view transitions between screens where the browser has them (a slide
forward into a job and back out of it, the row's title becoming the job's title, the sidebar pill moving, the sign-in
dial becoming the sidebar mark), arrival staggers once per view, rolling numbers on the overview, skeletons while a
screen's data loads (`state.landed` in `src/loader.js`), hover and press states. Writes ask in a modal `<dialog>`
instead of `window.confirm` (same rules: the safe choice is focused, Escape keeps), and a short toast confirms a
finished write only after the server answered. With `prefers-reduced-motion` only cross-fades remain and the dial holds
a still pose per state. Nothing is set through a style attribute: styles change through the CSSOM and the Web
Animations API, so `style-src 'self'` holds.

**Sign-in.** A two-step screen: the email, then the code, which is the hero. Six digit boxes over one real
`one-time-code` input (paste and autofill work), growing to eight for 8-digit projects; a pasted or 8-digit code is
sent at once, a 6- or 7-digit typed code after 650 ms without another digit (`src/codeentry.js`). A refused code shakes
the boxes and clears them; "Resend code" appears after a 60-second countdown. A short "You're in" plays while the
account loads. States designed: loading, empty, offline (`navigator.onLine`), a failed read with "Try again", no shop
to manage, and not available.

Changed from the design on purpose: "Send link to my phone" is left out (CARVIS sends nothing; the manager copies the
link), "Configure provider" is left out (no provider can be configured in this version), the bay number is not shown
(no field), "Completed today" is "Completed", job creation stays in the iPhone app, and there is no "Assign work" button on W02
(assignment is on each job's page). W02 is one "Jobs" list (Figma's "Repair orders"; one noun with the iPhone app, the RO number a field), ordered in progress, upcoming, completed,
cancelled. W03 keeps the assignment and "Cancel job" controls below the activity. Settings shows the account and
shop, "Choose another shop" and "Sign out".

## Rules (as the iPhone app)

- **Roles.** Only an `owner` or `admin` of a shop opens the dashboard; a technician's shop or a personal workspace
  shows "Not available" with the reason. The server checks every request again.
- **Simulated shops** (demonstration or fixture) are labelled on every screen (the sidebar label and the footer), which
  marks their jobs, vehicles and invitations as simulated; a simulated row in a real shop carries its own tag.
- **Errors.** Every 401, 403, 404, 409 and 422 has its own visible message (`src/manager.js`, `problemFrom`). A 401, or
  a refresh token the issuer rejects, signs out.
- **Writes.** One at a time on the whole page (`WriteGate`); nothing is retried by itself. After a retryable failure a
  "Try again" button sends the same request once on the manager's press; never for invitation creation, which takes no
  `Idempotency-Key`, so an unanswered create says an invitation may exist and reloads the list; a rate-limited one
  (429, refused before anything is written) says none was made. None of the dashboard's writes is a create that takes
  an `Idempotency-Key`.

## Sign-in and the token

- Email sign-in through Supabase Auth's REST API, exactly as the app: `POST /auth/v1/otp` with `create_user: false` and
  a PKCE challenge (`redirect_to=carvis://auth-callback`), then the person types the emailed code and
  `POST /auth/v1/verify` returns the session. The emailed link belongs to the iPhone app; it can only carry a one-time
  auth code, never a token, and this page never exchanges one. The project's email template must include
  `{{ .Token }}` for the code.
- The access token, refresh token and expiry live in **this tab's `sessionStorage`** only (never `localStorage`, a
  cookie or a URL; never logged or shown). The token is refreshed a minute before expiry. Sign-out and any 401 clear
  the tab's storage, then tell the issuer. Closing the tab ends the session.
- Requests carry `Authorization: Bearer …` and never cookies (`credentials: "omit"`), with `no-store` and
  `no-referrer`. The page has a strict Content-Security-Policy (`script-src 'self'`, no inline script; a hosted copy
  pins `connect-src`, see Hosting below); all text is set with `textContent`.

## Links

A job link holds only the server's opaque job ID: `carvis://job/<id>` opens the iPhone app, which shows the job after
sign-in if the account may read it (and offers to switch to its shop); `<origin>/#/jobs/<id>` opens this dashboard,
which asks for sign-in first. The route is in the fragment, so it never reaches a server log. No token, email or other
personal value is ever put in a link. (An invitation's own `carvis://invite/<token>` link is the invitation itself:
shown once after creation, held in memory only, never put in the page URL.)

## Configuration

`config.js` holds public defaults. Copy `config.local.example.js` to `config.local.js` (untracked) and set:

- `apiBaseURL`: the CARVIS API (`http://localhost:8000` for a local backend; `https://` elsewhere);
- `supabaseURL` and `supabasePublishableKey`: the Supabase project URL and its **publishable (anon)** key, the same
  public values as the app. A secret or service-role key is refused at start.

## Run it locally

```bash
cd web
python3 -m http.server 8787 --bind 127.0.0.1
# open http://localhost:8787/
```

Start the backend with `CARVIS_ENV=local` and `CARVIS_WEB_ORIGINS=http://localhost:8787` (the exact origin in the
browser's address bar; `http://127.0.0.1:8787` is a different origin). The setting is described in
[the backend configuration](../docs/backend/configuration.md#cross-origin-access-for-the-manager-web-dashboard-m4-13).
Hosting is out of scope (roadmap 15: free tier only, an owner decision); a hosted origin must be `https://`.

**Hosting: pin the Content-Security-Policy.** The checked-in `index.html` has the local-development policy, whose
`connect-src` allows any `https:` origin and any loopback port. A hosted copy must replace that `connect-src` directive
with exactly `connect-src 'self' <API origin> <Supabase origin>`, the origins of `apiBaseURL` and `supabaseURL` in its
`config.local.js` (for example `connect-src 'self' https://api.example.com https://<project-ref>.supabase.co`), and
leave the other directives as they are. On any host but `localhost`, `127.0.0.1` or `[::1]` the dashboard refuses to
start, and shows the exact directive it needs, until a policy on the page has precisely that `connect-src`
(`src/config.js`, `connectSourcesProblem`; tests in `tests/csp.test.mjs`). A policy sent as an HTTP header cannot be
read by the page, so it is checked only through the meta element.

**Owner configuration** (dashboard settings, not in the repository): the Supabase email template includes
`{{ .Token }}`; `carvis://auth-callback` stays in the allowed redirect URLs (no web redirect URL is needed, because the
dashboard signs in with the code); the backend's `CARVIS_WEB_ORIGINS` lists the dashboard's origin.

## Tests

```bash
node --test web/tests/*.test.mjs
```

Node's built-in runner, no packages: configuration checks, the page's policy, request building, sign-in requests and session storage,
refresh and sign-out, error mapping, role gates, labels, the write gate, the link builder, the job activity, the time formatting, the code entry, the dial's field, the motion values, names and initials, and the job filters. `scripts/verify.sh` and
CI's Hygiene job run them. `src/loader.js` holds the reads and drops a reply for a view that is no longer current (another shop, screen or a sign-out); its tests replay both races. `app.js` (the DOM) has no unit tests; it holds no rule of its own.
