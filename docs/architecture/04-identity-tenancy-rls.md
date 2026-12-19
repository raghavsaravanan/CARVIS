# 04 — Identity, tenancy and row-level security

## Authentication

Hosted OIDC issuer: Supabase Auth with Sign in with Apple and email (ADR-0002), used only as an
issuer. The iOS app stores tokens in the Keychain and sends `Authorization: Bearer <access JWT>` to
FastAPI only; it never talks to the database. FastAPI verifies the asymmetric signature against
cached JWKS, exact `iss` and `aud`, and `exp`/`nbf`/`iat` with 30 s leeway, rejects tokens living
longer than 1 hour, and maps `(iss, sub)` to `users(auth_issuer, auth_subject)` (token rules in
ADR-0002).

Brain operators do not use the issuer or an API. Each person has one PostgreSQL login, a member of the `NOLOGIN` roles
given to that person: `carvis_reviewer`, `carvis_publisher`, `carvis_loader` ([13](13-evidence-protocol.md) §6.1; not
created yet: B7a-2, the loader B7b). They work with commands, and the database records the login of each decision. No
server's login is a member of these roles. The database has no second sign-in factor: each person has a credential of
their own, and the logins are limited to known addresses where the host allows it. That is accepted for Stage S
([ADR-0011](../decisions/0011-evidence-protocol-update-windows.md)).

Deferred to provisioning [?]: Apple Developer account and Sign in with Apple service configuration,
custom SMTP for email (default sending is rate limited), refresh settings, issuer-side revocation on
account deletion (B8), monthly-active-user limits, and the Supabase token shape (issuer URL, `aud`,
JWKS path, claims), which B2 tests only against a fake JWKS.

## Authorization

1. Principal comes from the verified JWT. `user_id`, `shop_id`, workspace, vehicle and session
   identifiers in a body, query or header are never authority.
2. Workspace comes from `X-Workspace-Id`, validated against the caller's memberships.
3. Every object ID is looked up *through* the caller's memberships. A miss returns 404 regardless of
   whether the object exists elsewhere.
4. Roles (owner, admin, member) live in the application; V1 is effectively owner-only personal
   workspaces plus operator-provisioned shop association. Exception, shop work orders (M4-8a,
   `0021_work_orders`, ADR-0012): their row policies read the caller's role. A manager (`owner` or
   `admin`) reads and changes every job of the shop and acknowledges observations; a technician (`member`)
   reads only the jobs assigned to it, creates jobs only for itself, starts, observes and completes only
   those, and cancels only its own job while it is `scheduled` and assigned to it. Shop creation and
   invitations (M4-8b, `0022_shops_invitations`): any active user creates a shop through the definer
   `carvis.create_shop(name, simulated)` and becomes its owner; a manager reads, creates and revokes the
   shop's invitations (row policies read the role); any active user joins a shop as `member` only
   through `carvis.accept_invitation(token)`, which admits to the invitation's own shop and no other.
5. Evidence scope is server-derived, per conversation, never from every workspace the caller belongs to:
   `carvis.brain_scope_ids(workspace)` returns the global scope plus the scope of the conversation's workspace; for a
   synthetic (Stage S) workspace only its own scope; and nothing for a workspace the caller is not in (B7a-1, D-20).
   Clients cannot influence it. `evidence_references_admit` refuses a citation outside those scopes.

## Row-level security (second layer)

### Roles

| Role | Purpose | Notes |
| --- | --- | --- |
| `carvis_owner` | Migrations only; table owner | Not used at runtime |
| `carvis_app` | API runtime | Not superuser, not owner, no `BYPASSRLS` |
| `carvis_worker` | Tenant-scoped jobs | Reads per workspace. On `conversations`, `turns` and `webhook_events` it has column grants only, without the five columns that hold what a user said or was told (N-8, "Policy scope"), and on `feedback` without `comment` (B8b) |
| `carvis_bootstrap` | Bootstrap transaction (B2a) | `NOLOGIN`; `USAGE` on `carvis` and `EXECUTE` on `carvis.ensure_principal` only; no table privileges |
| `carvis_provisioner` | Owner of `ensure_principal` (B2a) | `NOLOGIN`; owns no tables; no permanent member with `SET` or `INHERIT`, and no runtime login is a member in any form; the only permanent membership is the migration login's automatic ADMIN-only grant (see "Function ownership and migration membership"); `USAGE` on `carvis` plus only the column grants and policies in "Provisioning" (`CREATE` on `carvis` only inside the migration that creates its function, revoked in the same migration) |
| `carvis_cascade` | Owner of `vehicles_end_conversations` (B5a) | `NOLOGIN`; owns nothing else; members and creation as for `carvis_provisioner`. Sees only what the current transaction archived, and may only end it ("Policy scope") |
| deployment login | Runtime connection | `LOGIN`, created at provisioning with a credential outside the repository; member of `carvis_app` and `carvis_bootstrap` **`WITH INHERIT FALSE, SET TRUE`** and of nothing else; not superuser, `CREATEROLE`, `CREATEDB`, `REPLICATION` or `BYPASSRLS`; owns nothing, no role settings or ACL entries. Granted by an owner-run command at provisioning, never on deploy |
| `carvis_maintenance` | Owner of `purge_expired` (B8a); later cross-tenant jobs get their own named policies | `NOLOGIN`; owns nothing else; members and creation as for `carvis_provisioner`; **not** `BYPASSRLS`. Sees only the ID and the age of turns older than 2112 hours, may only set their two texts to NULL, and may add one `retention_purge` audit event ("Retention purge"). B8c adds the account purge: only rows of a due account ("Account lifecycle"); M4-8a adds three updates that only remove a due account's job texts and assignments |
| `carvis_account` | Owner of the four account functions (B8c, `0019_account_deletion`), of the trigger function `work_orders_assignee` (M4-8a: a job's assignee must be an active member of its shop) and of `create_shop` and `accept_invitation` (M4-8b, `0022_shops_invitations`) | `NOLOGIN`; owns nothing else; members and creation as for `carvis_provisioner`. Reads its own user row and those of its shops' members, its own memberships and its shops'; may change its own status and date, and a membership role only **to** `owner`. M4-8b: may insert a shop of the context (real, or synthetic and demonstration: `workspaces_account_create`), itself as the owner of a shop without members or as a member with an invitation it accepted (`memberships_account_join`), read and accept only the invitation whose hash its function put in `app.invitation_hash`, and execute `uuid_v7()`. The triggers those writes fire need no new SELECT policy: 0019's, over `app.workspace_ids` (to which both functions add the shop), show the shop, its members and its owners. No DELETE, no text ("Account lifecycle") |
| `carvis_resolver` | Owner of `resolve_call` (B5b) | `NOLOGIN`; owns nothing else; members and creation as for `carvis_provisioner`. Reads five columns of `calls` and three of `conversations`, only open calls bound within the last hour, and open conversations ("Webhook path and `resolve_call`") |
| `carvis_loader` | An operator's `python -m brain.entries` (B7b-1) | `NOLOGIN`; owns nothing. Its member is an operator's login, `WITH INHERIT FALSE, SET TRUE`; never a server's, which the runtime-login check refuses. Reads every knowledge row and inserts into synthetic sources and workspaces only, and (M4-8c) a fixture shop's job data ("Loading evidence") |

Because the login inherits nothing, it can read or change no CARVIS object until a transaction runs
`SET LOCAL ROLE carvis_app` or `SET LOCAL ROLE carvis_bootstrap`. Readiness also switches to
`carvis_app` before reading the version table. The first database use checks the login's attributes
and memberships; a superuser, `BYPASSRLS` or object-owning login keeps `/readyz` not ready and `/v1`
at 503 outside local.

The login may have one member (B10). On a managed PostgreSQL the migration login is not a superuser, and when it
creates the runtime login PostgreSQL 16 makes it a member, which it cannot revoke. The check (`db.runtime_login`,
shared by the grant command, readiness and the `/v1` gate) accepts that row and no other: `ADMIN` true, `INHERIT`
and `SET` false, granted by the bootstrap superuser, and the member owns the schema `carvis_migrations`. The row
gives neither the login's privileges nor `SET ROLE`; a further row that did would be refused. The migration login
gains nothing, because it already administers the CARVIS roles.

Tables use `ENABLE` **and `FORCE ROW LEVEL SECURITY`**. On Supabase the default `postgres` role may
bypass RLS [?]; custom roles are created by Alembic and the app never connects as `postgres`.

### Function privileges

PostgreSQL grants `EXECUTE` on every new function to `PUBLIC` by default, and that default is global:
`ALTER DEFAULT PRIVILEGES … IN SCHEMA` cannot remove it. Migrations therefore run
`ALTER DEFAULT PRIVILEGES FOR ROLE carvis_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC` (and the same
for `carvis_provisioner`, `carvis_cascade`, `carvis_resolver`, `carvis_maintenance` and `carvis_account`, in the migration that creates that role)
**without** `IN SCHEMA`, and every sensitive function
additionally gets an explicit `REVOKE ALL ON FUNCTION … FROM PUBLIC`, a revoke from `anon`,
`authenticated` and `service_role` where those roles exist, and then only its intended grant
(`ensure_principal`: `carvis_bootstrap`; `resolve_call`: `carvis_app`). A CI catalog check treats a
NULL `proacl` as `PUBLIC` `EXECUTE` and requires every `SECURITY DEFINER` function in CARVIS schemas
to have exactly its allow-listed ACL, a pinned `search_path`, and a non-superuser owner that owns no
tables. Supabase's default grants to `anon`, `authenticated` and `service_role` are scoped to
objects `postgres` creates in `public` [?]; CARVIS objects are created by `carvis_owner` or a definer
owner in `carvis`, never by `postgres`, and CI simulates hostile defaults with stub issuer roles.

### Function ownership and migration membership

Default privileges apply according to the role that **creates** an object, and they are fixed at
creation (a later owner change keeps the ACL). Ownership and creating role per function:

| Function | Owner | Created while the current role is | Default privileges that apply |
| --- | --- | --- | --- |
| `carvis.ensure_principal` (B2b) | `carvis_provisioner` | `carvis_provisioner` (`SET LOCAL ROLE`) | `carvis_provisioner`'s |
| `carvis.vehicles_end_conversations` (trigger function; B5a) | `carvis_cascade` | `carvis_cascade` (`SET LOCAL ROLE`) | `carvis_cascade`'s |
| `carvis.resolve_call` (B5b) | `carvis_resolver` | `carvis_resolver` | `carvis_resolver`'s |
| `carvis.purge_expired` (B8a) | `carvis_maintenance` | `carvis_maintenance` | `carvis_maintenance`'s |
| `carvis.account_due`, `carvis.purge_account`, `carvis.forget_identities` (B8c) | `carvis_maintenance` | `carvis_maintenance` | `carvis_maintenance`'s |
| `carvis.request_account_deletion`, `carvis.restore_account`, `carvis.name_shop_owner`, `carvis.shop_members` (B8c) | `carvis_account` | `carvis_account` | `carvis_account`'s |
| Invoker helpers and trigger functions (for example the UUID v7 helper and the membership trigger) | `carvis_owner` | `carvis_owner` (B1's `as_owner`) | `carvis_owner`'s |

Definer owners have **no permanent member with `SET` or `INHERIT`**. A non-superuser migration login (Supabase's
`postgres` is one [?]) cannot otherwise `SET ROLE` to them, which PostgreSQL 16 requires both to
create an object as that role and to run `ALTER DEFAULT PRIVILEGES FOR ROLE` for it. So the
migration that creates (or later drops) a definer function does all of the following **inside its
one migration transaction** (Alembic runs each revision in its own transaction):

1. Refuse to continue if the login already holds a membership in the definer owner beyond
   PostgreSQL 16's automatic administrative grant (below), or the owner has any other member.
2. If the login is not a superuser: `GRANT <owner> TO CURRENT_USER WITH INHERIT FALSE, SET TRUE`.
3. When creating: as the schema owner, grant the definer owner `CREATE` on `carvis`.
4. Under `SET LOCAL ROLE <owner>`: `ALTER DEFAULT PRIVILEGES FOR ROLE <owner> REVOKE EXECUTE ON
   FUNCTIONS FROM PUBLIC`; create the function; `REVOKE ALL ON FUNCTION … FROM PUBLIC` and from the
   issuer roles that exist; `GRANT EXECUTE` only to its intended caller; then `RESET ROLE`.
5. Revoke any `CREATE` on `carvis` from the owner, and
   `REVOKE <owner> FROM CURRENT_USER GRANTED BY CURRENT_USER`.

On success, the only membership left in the definer owner is the automatic grant that PostgreSQL 16
gives a non-superuser `CREATEROLE` login on a role it creates (`ADMIN OPTION`, `INHERIT FALSE`,
`SET FALSE`, granted by the bootstrap superuser). By owner decision (2026-11-23) this is an accepted
**migration-administrator authority, not a runtime privilege**:

- It is permitted, and that login cannot revoke it. It gives no privileges of the role and no
  `SET ROLE` by itself; it lets the trusted migration login grant itself the temporary membership
  above, which is how step 2 works (B1's `0002_roles` makes the same allowance).
- Any temporary `SET` or `INHERIT` membership a migration needs is granted and revoked inside that
  migration's transaction, as in steps 2 and 5.
- No application runtime login receives `ADMIN`, `INHERIT` or `SET` membership in
  `carvis_provisioner`, `carvis_cascade`, `carvis_resolver`, `carvis_maintenance` or `carvis_account`. The runtime login's only memberships are
  `carvis_app` and `carvis_bootstrap` (see "Roles").
- The migration login (`CARVIS_MIGRATION_DATABASE_URL`, read only by the Alembic environment and the owner-run
  `db.runtime_login`) is never used by request-path application code.

Because grants, `SET LOCAL ROLE`, default-privilege changes and DDL are all transactional, a failed
step rolls back every change of that migration, leaving no membership, `CREATE` grant, ownership or
ACL drift. Downgrade uses the same temporary grant to drop the function. A catalog check after
upgrade and downgrade asserts that a definer owner has no member other than the migration login's
ADMIN-only grant (no `SET`, no `INHERIT`), that no runtime login is a member of it, and that it holds
no `CREATE` on `carvis`.
`carvis_resolver` (B5b, `0012_conversation_start`), `carvis_maintenance` (B8a, `0013_retention`) and `carvis_account`
(B8c, `0019_account_deletion`) follow the same procedure.

This procedure is specified, not yet executed. B2a and B2b must validate it on real PostgreSQL 16
with a non-superuser `CREATEROLE` migration login, including forced failure at each step.

### Context carrier

Each `/v1` request runs two transactions on the pooled login, each under one role. Settings use
`set_config(name, value, true)` (transaction-scoped); plain `SET` is forbidden because it would
persist on a pooled connection. A SQLAlchemy `after_begin` listener refuses to begin any request-path
transaction whose session carries neither a bootstrap nor a tenant context; only two session
factories set them.

1. **Bootstrap transaction.** The JWT is verified in Python first. The listener runs
   `SET LOCAL ROLE carvis_bootstrap`; the transaction calls
   `carvis.ensure_principal(iss, sub, email)`, which returns `(user_id, status)`, and commits. A
   status other than `active` ends the request with 401 and no tenant transaction.
2. **Tenant transaction.** The listener runs `SET LOCAL ROLE carvis_app`, sets `app.user_id` from the
   committed bootstrap result, reads the caller's memberships (policy `user_id = app.user_id`) and
   sets `app.workspace_ids` from them, all before any request query. A membership revoked before
   this transaction begins is not seen. The export (B8d) runs this transaction read only in REPEATABLE READ; the listener sets
   that level first, because its own first query already takes the snapshot.

Policies read `nullif(current_setting('app.…', true), '')`; missing context yields NULL and therefore
zero rows, and inserts fail `WITH CHECK`. Policy shapes: tenant tables
`workspace_id = ANY(app.workspace_ids)`; `users` `id = app.user_id`; `memberships`
`user_id = app.user_id`; `workspaces` `id = ANY(app.workspace_ids)`. `carvis_app` has `SELECT` only
on the identity tables in B2 and no `EXECUTE` on `ensure_principal`. From M4-2b (`0020_profile_name`, `PATCH /v1/me`) it
may also `UPDATE (display_name, updated_at)` on `users`, through the policy `users_self_update` only: `id = app.user_id`
and `status = 'active'` in both `USING` and `WITH CHECK`. That policy is the only bound on an `UPDATE` without `WHERE` or
`RETURNING`, which applies no `SELECT` policy (`backend/tests/test_m4_2b_profile.py`). Independent fail-closed layers:
the listener raises without context; without `SET LOCAL ROLE` the login is denied every object;
with the role but no settings every policy matches nothing; settings end with the transaction.

### Provisioning (`ensure_principal`)

`carvis.ensure_principal(p_issuer text, p_subject text, p_email text) RETURNS (user_id, status)` is
the only path that creates identity rows in B2. It is `SECURITY DEFINER`, owned by
`carvis_provisioner`, with `SET search_path = pg_catalog, pg_temp`, schema-qualified references, and
exact-equality matching only (issuer and subject non-empty, at most 255 characters, no NUL; email at
most 320 or NULL). Keys: `users (auth_issuer, auth_subject)` UNIQUE; `workspaces.personal_owner_user_id`
references `users`, is set if and only if `kind = 'personal'` (`CHECK`) and is UNIQUE, so a user has
at most one personal workspace; `memberships (workspace_id, user_id)` UNIQUE.

Steps, all in the bootstrap transaction (READ COMMITTED):

1. Set `app.bootstrap_issuer` and `app.bootstrap_subject` from the arguments, unconditionally, and
   clear `app.bootstrap_user_id`.
2. `INSERT` the user `ON CONFLICT (auth_issuer, auth_subject) DO NOTHING` (email only on creation),
   then `SELECT id, status` for that principal. A concurrent first request waits on the unique key
   and then reads the committed row.
3. If the status is not `active`, return it without creating anything.
4. Set `app.bootstrap_user_id`. `INSERT` the personal workspace
   `ON CONFLICT (personal_owner_user_id) DO NOTHING`, then `SELECT` its `id` by
   `personal_owner_user_id`: an existing workspace is reused, and concurrent requests converge on the
   one row the unique key allows.
5. `INSERT` the owner membership for that workspace `ON CONFLICT (workspace_id, user_id) DO NOTHING`.
6. Clear the three bootstrap settings and return `(user_id, status)` only.

Database-level bounds, which hold even if the function body is wrong:

- `carvis_provisioner` grants: `SELECT (id, status, auth_issuer, auth_subject)` and
  `INSERT (auth_issuer, auth_subject, email)` on `users`; `SELECT (id, kind, personal_owner_user_id)`
  and `INSERT` on `workspaces`; `SELECT (workspace_id, user_id, role)` and `INSERT` on `memberships`;
  `USAGE` on schema `carvis`; `EXECUTE` on `carvis.uuid_v7()` (below). No `UPDATE`, `DELETE` or
  `TRUNCATE`, so it cannot change or remove an existing row. The `SELECT` grants exist because `ON CONFLICT` with a conflict target requires
  `SELECT` on the target columns and applies the `SELECT` policies to the proposed row, for
  `DO NOTHING` as well.
- `carvis.uuid_v7()`, the default of every identity table's `id`, is `SECURITY INVOKER` (never a
  definer), `VOLATILE`, owned by `carvis_owner`, with a pinned `search_path`; it reads no table and
  only combines the clock with random bytes. It loses `PUBLIC` `EXECUTE` through `carvis_owner`'s
  default revoke and is then granted `EXECUTE` only to the roles that insert rows whose `id` uses
  it: in B2 that is `carvis_provisioner` alone, and from B3a (`0005_garage`, which grants `carvis_app`
  `INSERT` on `vehicles` and `vehicle_snapshots`) also `carvis_app`. `carvis_bootstrap`, `carvis_worker`,
  `PUBLIC` and the issuer roles get no `EXECUTE` (a later package that grants a runtime role
  `INSERT` on such a table also grants it `EXECUTE` here). The catalog check allow-lists exactly
  this ACL for the revision present.
- Policies `TO carvis_provisioner` (RLS is forced, so they bind the definer too): `users` rows only
  where `auth_issuer = app.bootstrap_issuer AND auth_subject = app.bootstrap_subject`; `workspaces`
  rows only where `kind = 'personal' AND personal_owner_user_id = app.bootstrap_user_id`;
  `memberships` rows readable only where `user_id = app.bootstrap_user_id`, and insert only
  `WITH CHECK (user_id = app.bootstrap_user_id AND role = 'owner' AND
  workspace_id = (SELECT id FROM carvis.workspaces WHERE kind = 'personal' AND
  personal_owner_user_id = app.bootstrap_user_id))`. Provisioning therefore cannot read another
  user's row, attach to a shop workspace, or create an owner membership in another user's workspace.
- A constraint trigger on `memberships`, for every role, rejects a membership in a personal workspace
  unless the member is that workspace's `personal_owner_user_id` with role `owner`, and fails closed
  when the workspace is not visible to the inserting role.
- `carvis_bootstrap` holds no table privileges, so a forged `app.bootstrap_*` setting grants nothing
  outside the function, which overwrites those settings before its first statement.

Residual trust: the database cannot check a JWT. A caller holding the runtime login can name any
`(issuer, subject)` and learn only that principal's `(user_id, status)`, or create that principal's
own personal rows. That is the same trust RLS places in `app.user_id`; JWT verification in FastAPI
is the authority, and RLS defends against missed filters and context leaks.

### Pooling

Transaction-scoped context is safe with SQLAlchemy `QueuePool` and with transaction-mode poolers.
Poolers in transaction mode require disabling driver prepared-statement caching (asyncpg
`statement_cache_size=0`, or psycopg 3 `prepare_threshold=None`) [?]. Use `pool_pre_ping=True` and
`pool_reset_on_return="rollback"`. Default for V1: session-mode pooler or direct connection with a
small pool on one instance. Supabase direct hosts are IPv6-only without an add-on and Render IPv6
egress is unconfirmed [?], so plan on the pooler endpoint. Pooler support for a custom login role
and `SET LOCAL ROLE` in transaction mode is validated at provisioning [?]. Each `/v1` request is one
bootstrap transaction followed by one tenant unit of work in one transaction; no autocommit sessions
on the request path.

### Workers

A job row carries `workspace_id`. The worker opens a transaction as `carvis_worker` and sets context
from the job row, never from payload content. Cross-tenant jobs run as `carvis_maintenance` in small
batches and write one audit event per batch.

### Webhook path and `resolve_call`

`resolve_call(p_vapi_call_id text)` is the only read allowed on the webhook path before tenant
context exists (`ensure_principal` serves only the JWT-authenticated `/v1` bootstrap).

- Returns at most one row `(call_id, workspace_id, user_id, generation)`; exact match on the UNIQUE
  `vapi_call_id`; no LIKE, range, dynamic SQL; input length ≤ 128.
- Returns **no rows, identically,** for unknown, unbound, ended and stale-generation calls, so it is
  not an existence oracle.
- Returns no rows as soon as `app.user_id` or `app.workspace_ids` is set. So no `/v1` request, and no missed
  filter in one, can learn of another tenant's call. This does not stop code that runs its own SQL as
  `carvis_app` and clears the settings; such code can also write any user into `app.user_id` ("Residual trust").
- `SECURITY DEFINER`, owned by `carvis_resolver`, which can read only the needed columns, through two named
  policies that show it open, bound calls and open conversations, and nothing else; not superuser, no
  `BYPASSRLS`. There is no view: one owned by `carvis_owner` returns no rows, because forced RLS applies to its
  owner.
- `SET search_path = pg_catalog, pg_temp` on the function; all references schema-qualified; `STABLE`.
- `REVOKE ALL … FROM PUBLIC` and from Supabase `anon`, `authenticated`, `service_role`;
  `GRANT EXECUTE` only to `carvis_app`.
- Called only after the Vapi credential check, with per-credential/IP rate limiting.
- It runs in its own short transaction (`db.context.resolve_call`). A tenant transaction for the returned user
  then checks that the user is active and still a member of the call's workspace (`resolved_user`), and everything
  after that runs under RLS.
- CI catalog check: every `SECURITY DEFINER` function must have a pinned `search_path`, a
  non-superuser definer that owns no tenant tables, explicit EXECUTE grants, and an allow-list entry.

### Retention purge

`carvis.purge_expired()` (B8a, migration `0013_retention`) is the one write that crosses tenants without a user.

- It takes no argument and returns a count. One call has four steps of at most 1000 rows each: it sets both texts of
  turns older than 2112 hours (88 days) to NULL, and (B8b, `0017_feedback_comment`) the comment of feedback older than
  2112 hours, deletes `webhook_events` older than 336 hours (14 days) and `idempotency_keys` older than 24 hours. It
  adds one `retention_purge` audit event with the sum. `carvis_app` may call it at any time, with or without a tenant
  context: it can only do what is due. It does not touch work orders, observations or their events (M4-8a): they are
  shop work records, kept with the shop, and only an author's or completer's account purge removes their text. Nor
  does it touch invitations or shops (M4-8b): no runtime role deletes a shop, and `create_shop` (a definer of
  `carvis_account`, not of `carvis_maintenance`) is the only runtime path that creates one. A demonstration shop whose
  only owner was purged stays until a retention rule for empty shops exists.
- 0 means that nothing was due. Turns and comments are locked first: the call waits for a row that another transaction
  holds, and a row that the other one cleared is passed over for the next one. `carvis_maintenance` cannot lock events
  or keys, so two calls can choose the same rows; the second deletes none of them and repeats its step while a due row
  exists (each statement sees what the other committed). If a wait ends in an error, so does the call.
- `carvis_maintenance` has `SELECT (id, created_at)` and `UPDATE (question_text, answer_text)` on `turns`;
  `SELECT (id, created_at)` and `UPDATE (comment)` on `feedback`; `SELECT (id, received_at)` and `DELETE` on
  `webhook_events`; `SELECT (ctid, created_at)` and `DELETE` on `idempotency_keys` (a key row has no ID, and its key is
  the client's text). Its policies show it only rows that are due and refuse an update that leaves any text. It cannot
  read a text, a comment, a stored response or a key.
- `carvis_app` may add one other audit event, `call_bind_conflict`, only for a call of the current user. Nobody reads,
  changes or deletes an event as a runtime role, and forced row security shows `carvis_owner` none: the B10 alert reads them
  with the read-only backup login (`BYPASSRLS`, `pg_read_all_data`; [staging runbook](../backend/staging-runbook.md)),
  so no role or policy of its own.
- The API process calls it ([09](09-deployment-operations.md), "Retention").

### Loading evidence

`carvis_loader` (B7b-1, migration `0015_knowledge_loader`) is the one role that writes knowledge rows.

- `SELECT` on the eight knowledge tables, every row, so that its checks see everything. `INSERT`, only the columns of an
  entry file, on all of them but `vocabulary`; each policy asks for a synthetic scope or a synthetic parent. So it can
  add nothing to a real source, also now that source removal (`0018_source_removal`) has lifted `source_documents_synthetic_only`.
- `SELECT` and `INSERT` on `workspaces`, only synthetic shops, and on `memberships`, only of synthetic workspaces.
- No `DELETE`, and no `UPDATE` that can change a row (the one `UPDATE` grant, below, only locks). No other table than
  these. It may execute `brain_text_allowed`, which the admit triggers call.
- From M4-8c (`0023_fixture_jobs`): `SELECT` and `INSERT` on `vehicles`, `vehicle_snapshots`, `work_orders`,
  `observations` and `work_order_events`, only rows of a fixture shop (synthetic, not a demonstration shop), for a
  fixture shop's first fictional job data (`brain.entries jobs`). A snapshot goes through `vehicle_snapshots_confirm`,
  which locks the vehicle `FOR SHARE`: for that alone the role holds `UPDATE (version)` on `vehicles` with the policy
  `vehicles_loader_lock`, `WITH CHECK (false)`, so no update passes. Its work-order insert policy also checks what only it
  can supply: a snapshot of that vehicle, and creation, start and completion times in order and not in the future; 0021's
  guard and assignee triggers apply as for everybody. It may execute `uuid_v7()` (a snapshot's ID).
- Also from 0023, the guard trigger `loader_fixture_only` (`BEFORE INSERT`, SECURITY INVOKER) on each of those five
  tables. Row triggers fire in name order and all before the policy's `WITH CHECK`, so without it a loader row for a real
  or demonstration shop would reach 0021's definer `work_orders_assignee`, which reads memberships through
  `app.workspace_ids` (a setting the loader sets itself) and would answer 23514 for a non-member where the policy answers
  42501 for a member: an oracle for another shop's members. The guard sorts first, and when `current_user` is
  `carvis_loader` it refuses with 42501 (`loader_fixture_only`) unless the row's shop, for a snapshot its vehicle's, is a
  fixture shop the role sees (synthetic, `kind = 'shop'`, not a demonstration shop). Every other role passes it
  untouched. The other triggers there read as the loader and are safe today; the guard keeps a later trigger from
  reopening this. The catalog check pins it.
- The command runs one `READ COMMITTED` transaction under `SET LOCAL ROLE`, and takes an advisory lock on the document or
  workspace: it can lock no knowledge, shop or membership row (it locks a fixture vehicle only, through
  `vehicle_snapshots_confirm`). The owner of a new shop is checked at the commit
  ([03](03-data-model.md), `memberships`). From B8c each new shop membership is also checked at once by
  `memberships_active_owner` ("Account lifecycle"), for which the role reads `(id, status)` of users who are members of a
  workspace it can see; the entry point inserts owners first.
- The catalog check pins the role's grants and policies, and from 0015 on every policy of `workspaces` and `memberships`.

### Deciding about evidence

Operators decide with their own logins (B7a-2, migration `0016_evidence_decisions`; the rules are those of the accepted
evidence protocol, D-13).

- A reviewer's login is granted `carvis_reviewer`, a publisher's `carvis_publisher`, each `WITH INHERIT TRUE, SET FALSE`. The
  database asks whether the login itself (`session_user`) has the rights of the role, so a membership without them, such as
  the one that the migration login gets for creating the role, decides nothing. Never grant either to a runtime login;
  `db.runtime_login` refuses one that has it.
- Both roles read every knowledge row and every decision of every scope. All they can write is `INSERT (content)` on
  `brain_updates`. Its triggers check the text, wait 30 seconds unless it is an `open`, check it again, and write
  `brain_decisions` and `brain_ended_documents`. At the commit a deferred trigger on `evidence_records` refuses a record
  that the same transaction added after an `end_rights` or `recover` that should have named it.
- `brain_update_plan(content)` returns the decisions that a text would make, or the refusal, without adding it.
- `carvis_keeper` owns its four functions and nothing else, and no login is a member. It reads what the checks need.
  It has `UPDATE` on `evidence_records` only because `LOCK TABLE` asks for it: no policy lets it change a row.
- Source removal (`0018_source_removal`) gives `carvis_keeper` five more functions (the erasure, its guard and the admit
  check of a new source row) and what the erasure needs: `UPDATE` of the erasable columns of `source_documents`,
  `document_revisions`, `source_fragments` and `evidence_records`, read and `UPDATE (answer_text)` of `turns` (the policy
  only lets it set NULL), and the reference columns of `evidence_references`, each with a `true` policy. The erasure
  refuses unless every table it reads has a permissive `true` policy for the keeper and no restrictive one, so a later
  policy cannot hide a row from it unnoticed. The guard on each table admits only the erasure's exact values, so these
  grants change nothing else. No login gains anything.
- `carvis_app` reads the number, kind and head of an update, and the decisions about the records that it can see. The
  worker and the loader read none of it.
- A role that only exists to sign in an operator is created and granted by hand, with the migration login.

### Policy scope

Policies implement tenant isolation: the tenant-table shape, the identity-table shapes in
"Context carrier", and the bounded provisioner policies. Some tables are scoped further, to the user
(below). Role-based permissions remain in the application for V1.

**Conversations belong to one person (N-8, B5a, `0010_transcript_isolation`).** For `carvis_app` a row of
`conversations` is readable only by its user (`workspace_id = ANY(app.workspace_ids) AND user_id =
app.user_id`). `calls` and `turns` are readable only with their conversation, `webhook_events` only with its
call, and `evidence_references` (B6a) only with its turn, each evaluated with the reader's own policies. So
another member of the same workspace reads nothing of them, whatever the query. The owner is named in one
place. The history reads keep their own owner filter as the first layer.

- **Writes.** The INSERT and UPDATE policies stay per workspace, and the guard triggers of 0007 stay the write
  authority. They remain necessary: PostgreSQL applies no SELECT policy to an `UPDATE` without `WHERE` and
  `RETURNING`.
- **Workers.** `carvis_worker` reads these tables per workspace, but has no privilege on
  `turns.question_text`, `turns.answer_text`, `webhook_events.response`, `conversations.pending_question` and
  `conversations.visual_hypothesis`.
- **Archiving.** Archiving a vehicle ends every member's open conversation on it, which the archiving member can
  no longer see. That trigger function therefore runs as `carvis_cascade`. Its policies show it only vehicles
  archived by the current transaction, their snapshots, conversations and calls, and it may only set how they
  ended. It has no privilege on any text column. The archiving member still sees nothing of the others.
- **Catalog check.** Which set of policies is right follows from the migration revision, never from what is
  present: a closed list of the revisions before N-8 requires the old set, and every other revision, also an
  unknown one, requires this one. Every policy on these five tables is compared
  exactly. The privilege model starts at `0003_runtime_roles`; at the two revisions before it only a role that exists
  too early is reported.

Two tables are scoped to the user as well as the workspace (`workspace_id = ANY(app.workspace_ids) AND
user_id = app.user_id`): `idempotency_keys` (B3b) and `feedback` (B6b). They are also the only tables on which
a runtime role, `carvis_app`, may DELETE: a user's own report, and on `idempotency_keys` only rows whose
operation is `create_feedback` (deleting a report deletes its key, [05](05-api-v1.md)). PostgreSQL has no
column-level DELETE, so that policy is what protects the other operations' rows. `carvis_worker` reads
`feedback` per workspace for the pilot report, without its comment (B8b). The catalog check compares every policy on these two tables
exactly, because permissive policies are OR-ed and one more could widen a DELETE unnoticed.

## Validation (real PostgreSQL in CI, no mocks)

1. `carvis_app` is not superuser/owner/`BYPASSRLS`; every `workspace_id` table has RLS enabled and forced.
2. No context ⇒ zero rows; INSERT fails `WITH CHECK`.
3. Pool-leak: user A commits, the connection returns to a pool of size 1, the next checkout sees no context.
4. Interleaving: concurrent async requests alternating users A/B on a small pool produce zero cross-reads.
5. Context is cleared after rollback or exception.
6. App-filter bypass: queries missing the `workspace_id` filter still return only the caller's rows.
7. Worker for workspace X cannot read or write workspace Y; `carvis_maintenance` limited to granted tables.
8. Membership revocation applies on the next transaction.
9. Policies use indexed `workspace_id = ANY(...)` (EXPLAIN check on conversation and turn lists).
10. A new table with `workspace_id` but no forced RLS fails a catalog check.
11. `resolve_call`: search-path hijack attempt has no effect; returns only whitelisted columns; identical
    empty result for unknown/unbound/ended/other-tenant calls; `anon`/`authenticated`/PUBLIC lack
    EXECUTE; the definer role has no privileges on any other table (introspection test).
12. The raw deployment login, without `SET ROLE`, is denied every relation, sequence and function in
    the CARVIS schemas; each refusal condition of the login check is triggered on its own.
13. `carvis_bootstrap` is denied every table and can execute only `ensure_principal`; `carvis_app`,
    `carvis_worker`, PUBLIC and stub `anon`/`authenticated`/`service_role` cannot execute it.
14. `ensure_principal`: calls for one principal leave every other user's rows unchanged; an existing
    personal workspace is reused; 50 concurrent first requests yield exactly one user, one personal
    workspace and one owner membership; an owner membership in another user's workspace, or any
    membership in a personal workspace for someone other than its owner, is rejected by the database
    even when attempted directly as `carvis_provisioner` (policies and trigger, independent of the
    function body); a non-active user gets no new rows; search-path hijack has no effect.
15. Function privileges: the catalog check fails on any CARVIS function with a NULL `proacl` or a
    `PUBLIC` or issuer-role `EXECUTE`, and on a function created after migration without an explicit
    grant (default-privilege revoke works, globally scoped).
16. Fail-closed layers, each disabled in turn: no listener context ⇒ the transaction does not begin
    and no SQL is sent; listener removed ⇒ permission denied; role set without settings ⇒ zero rows.

Tests 1–8, 10 and 12–16 cover the identity tables in B2 (B2a: 12 and the default-privilege part of
15; B2b: the rest, once `ensure_principal` and the tables exist); 9 on conversation and turn lists lands with B4, 11 with B5, and the `carvis_maintenance`
part of 7 with B8. B3a repeats 1, 2, 6, 7 (worker part), 10, 12 and 13 for `vehicles` and
`vehicle_snapshots` at database level (`backend/tests/test_b3a_garage.py`); B4 repeats them, with 9, for
`conversations`, `calls`, `turns` and `webhook_events` (`backend/tests/test_b4_migration.py`).

## Account lifecycle

B8c (`0019_account_deletion`; what is deleted and kept: [03](03-data-model.md) "Ownership and deletion"; routes:
[05](05-api-v1.md)). `users.status` goes `active` → `deleting` (with `delete_after`, 720 hours ahead) → `deleted`.
A user who is not `active` gets 401 on every `/v1` route except `DELETE /v1/me`, `GET /v1/me/deletion` and
`POST /v1/me/restore`, which admit `deleting` too (`api_v1.auth.account_caller`; their tenant context admits it,
`db.context.account_session`). The webhook's `resolved_user` refuses a user who is not active. Tokens are not revoked at
the issuer: the status refuses them.

**`carvis_account`'s functions,** `SECURITY DEFINER`, executable by `carvis_app` only. None takes the acting user as an
argument: each reads `app.user_id`, refuses without one (42501) and refuses anything but `READ COMMITTED`.

| Function | Effect |
| --- | --- |
| `request_account_deletion()` → date | The account lock `carvis.account:<user>`; the caller's memberships read again and written to `app.workspace_ids` (a shop the loader committed after the context was set is seen); the shop locks `carvis.shop_owner:<id>` in ID order; rule 1: the only active owner of a shop with another active member is refused with SQLSTATE `CV001`, the shop's ID as DETAIL; otherwise `deleting` and the date. Repeated: the first date |
| `restore_account()` → boolean | The same locks and second reading. Only while `delete_after > clock_timestamp()`, else `CV002`. `active` again; then rule 3 (owner, 2026-12-18, condition 7): the returning user becomes owner only in a shop whose membership was just read again under that shop's lock, and only where no other active owner exists |
| `name_shop_owner(workspace, user)` → `named`, `forbidden` or `not_found` | The shop lock; the caller's role and status read again under it (a caller whose own deletion committed meanwhile is `forbidden`); the target must be an active member. Nobody's role falls |
| `shop_members(workspace, after, rows)` | The active members of a shop, by user ID, at most 101 rows, for an active owner of it; nothing for anybody else |

Its rights hold even if a body is wrong: `users` SELECT `(id, status, delete_after, email, display_name)` of its own row
and its shops' members, UPDATE `(status, delete_after, updated_at)` of its own row; `memberships` SELECT of its own rows
and its shops', UPDATE `(role)` with check `role = 'owner'`; `workspaces` SELECT `(id, kind, personal_owner_user_id)` of
its workspaces.

**Loader trigger.** `memberships_active_owner` (immediate `AFTER INSERT` on `memberships`, invoker, shops only) takes the
new member's account lock, then the shop's lock, and refuses (23514) unless the new member is active and the shop then has
an active owner. A role that cannot see the workspace is refused. It is immediate, not deferred as the design proposed,
because at commit the bootstrap path's role cannot read `workspaces`. 0015's deferred `memberships_owner_presence` stays
as the backstop: no path removes an owner row.

**Lock order.** Request and restore: account, then shops by ID, then the user row. Loader trigger: account, then shop.
Naming: shop. Purge: the user row (`FOR UPDATE`), then its children. A request first ends the caller's open conversation
in the same transaction, so a refusal ends nothing.

**`carvis_maintenance`'s purge functions,** executable by `carvis_app`, which may call them at any time: they can only
touch what is due. *Due* is `status = 'deleting' AND delete_after < now() - interval '1 hour'`, and it is in every policy
the purge uses, not only in the bodies.

- `account_due(after)` → the next due `(user_id, auth_issuer, auth_subject, vapi_call_ids[])` by ID.
- `purge_account(user)` → boolean. `FOR UPDATE` on the due user, else false (a second server waits, then returns false).
  One statement deletes feedback, evidence references, webhook events, turns, calls and conversations (they reference
  one another with `RESTRICT`); then Idempotency-Key rows, the personal workspace's snapshots and vehicles; then the user
  row is emptied (`deleted`; `email`, `display_name`, `delete_after` NULL). M4-8a (`0021_work_orders`), before the
  user row: the text of the user's observations and the completion summary of jobs the user completed are set to NULL,
  and jobs assigned to the user become unassigned. The rows and their events stay (shop work records, ADR-0012).
  Grants: `observations` SELECT `(author_user_id)`, UPDATE `(text)`; `work_orders` SELECT `(completed_by,
  assignee_user_id)`, UPDATE `(completion_summary, assignee_user_id)`. Policies `observations_account_purge_clear`
  (`WITH CHECK (text IS NULL)`), `work_orders_account_purge_summary` (`WITH CHECK (completion_summary IS NULL)`) and
  `work_orders_account_purge_unassign` (`WITH CHECK (assignee_user_id IS NULL)`) show only a due user's rows; the read
  policy on `work_orders` also shows unassigned rows, because PostgreSQL checks an updated row against it.
- `forget_identities()` → count. For each `deleted` user whose `updated_at` is more than 24 hours old: `auth_issuer =
  'deleted'`, `auth_subject` = the row's ID. Until then an old token (it lives an hour) finds the emptied row and gets
  401, instead of creating a new account from its e-mail.
- Grants: SELECT on key and filter columns only, `calls.vapi_call_id` and the user's issuer and subject; DELETE on the
  tables above; UPDATE of the user row with check "deleted and emptied". Policies show only rows of due users (`users`:
  due or `deleted`, because PostgreSQL applies the SELECT policy to the new row of an UPDATE that reads it), and
  `vehicles`/`vehicle_snapshots` only of a due user's **personal** workspace. It reads no text column.
- `vehicle_snapshots_immutable` lets one thing through: a DELETE while `current_user` is `carvis_maintenance`. UPDATE and
  TRUNCATE stay refused for every role.

The catalog check (`db/catalog.py`) pins the role, its grants and policies, the seven functions' bodies and ACLs, the
trigger and the snapshot guard; before 0019 it refuses each of them. The migration refuses while any user is not
`active`, in both directions.

The identity provider's record is deleted by the API process with an admin key, not by the database: see
[09](09-deployment-operations.md) "Account purge" for the credential and why it is the narrowest available (owner,
2026-12-18, condition 8).

Export (`GET /v1/me/export`, B8d) returns what the server holds about the user, in one snapshot: profile, workspaces with the
user's role, the vehicles of the personal workspace, snapshots, conversations, calls, and turns with evidence and feedback.
Every statement filters by the user, with row-level security beneath it. Of a shop it shows only the user's own work and the
snapshots the user confirmed or used. Not in it: the sign-in identifier, the bind nonce's hash, the copies in `webhook_events` and
`idempotency_keys`, and audit events, which the app cannot read (an operator answers a request for them).
