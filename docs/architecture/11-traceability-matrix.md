# 11 — P0 traceability matrix

Requirement IDs are from [`../PRD.md`](../PRD.md); screens P01–P14 from the
[V1 contract §4](../product/v1-product-experience-contract.md). M2 PR references are in
[12-m2-roadmap.md](12-m2-roadmap.md).

Status reflects merged `main` as of 2026-12-12: Track B packages B1, B2a, B2b-1, B2b-2, B2c, B3a, B3b
and B4 are merged (PRs #17, #19, #22, #24, #25, #29, #32, #34). Rows are updated only
where merged tests cover part of the requirement. "Prototype" means today's legacy path behaves this
way with existing tests, not that the V1 design exists.

| Requirement | Screen | Entities | Endpoint | Test | PR | Status |
| --- | --- | --- | --- | --- | --- | --- |
| CAR-001 secure sign-in | P01 | users | identity provider; `GET /v1/me` | JWT validity matrix; Keychain persistence (device) | B2a, B2c | Partial: JWT verifier and matrix merged (B2a, `test_b2a_jwt.py`); `GET /v1/me` merged (B2c, `test_b2c_v1_api.py`, `test_b2c_v1_postgres.py`); Keychain is device-only, not started |
| CAR-002 profile, preferences | P12 | users | `/v1/me` | profile CRUD, tenant tests | B2 (package unassigned) | Not started |
| CAR-003 workspace | P12 | workspaces, memberships | `/v1/workspaces` | one personal workspace per user | B2b-1, B2c | Partial: tables and `ensure_principal` provisioning merged (B2b-1, `test_b2b1_identity.py`); `/v1/workspaces` merged (B2c, `test_b2c_v1_postgres.py`); iOS side not started |
| CAR-004 authorization | all | memberships, RLS | all | IDOR matrix, RLS-only test | B2b-1, B2b-2, B2c | Partial: forced RLS and session-context isolation merged (`test_b2b1_identity.py`, `test_b2b2_context.py`); B2c route tests cover cross-user isolation and ignored caller-supplied IDs on `/v1/me` and `/v1/workspaces` (`test_b2c_v1_postgres.py`); later routes' IDOR tests come with their packages; transcripts isolated per user in the database (B5a, `test_b5a_isolation.py`) |
| CAR-005 deletion | P12 | users and cascade | `DELETE /v1/me`, `/v1/me/export` | purge and export tests | B8 | Partial, backend: the export (B8d, `test_b8d_export.py`); deletion, restore, a shop's owners and the purge (B8c, `test_b8c_accounts.py`, `test_b8c_migration.py`, `test_b8c_routes.py`, `test_b8c_erasers.py`, `test_b8c_register.py`); live deletion at the providers is gate G8; app screen not started |
| CAR-010/011/012 VIN, decode, manual | P05 | vehicles | `/v1/vehicles`, `/decode` | VIN check-digit vectors, decode fake | B3a (schema, VIN rule), B3b (routes, vPIC decode) | Backend merged: B3a (#29, `test_b3a_vin.py`, `test_b3a_garage.py`), B3b (#32, `test_b3b_vehicles.py`, `test_b3b_vpic.py`); iOS screen not started (M4) |
| CAR-013/016 confirm, unresolved details | P06 | vehicle_snapshots | `/confirm`, `/restore` | snapshot immutability, stale confirm after restore | B3a, B3b | Backend merged: B3a (#29), B3b (#32, `test_b3b_vehicles.py` restore cases); iOS screen not started (M4) |
| CAR-014/015 Garage, safe switching | P04 | vehicles, conversations | `/v1/vehicles`, new conversation on switch | switch invalidates conversation memory | B3, B4 | Partial: Garage routes merged (B3b, #32); a switch ends the conversation and its call in the store (B4, #34, `test_b4_store.py`, `test_b4_concurrency.py`); the new-conversation route is B5 |
| CAR-019 conversational vehicle identification (conditional V1 enhancement) | P04, P07 | vehicles (candidate only) | proposal tool; `/confirm` | proposal never creates a snapshot; model-claimed confirmation changes nothing | B5 if included (D-19) | Not started; conditional |
| CAR-020–026 voice | P07 | calls | `/calls`, bind, end, Vapi | `test_conversation.py` plus physical-device checks | B4, B5 | Partial: calls table and store merged (B4, #34, `test_b4_store.py`); start, bind and end exist and are off (B5c, `test_b5c_call_bind.py`, mocked provider); version 2 of the webhook exists and is off (B5d, `test_b5d_tool_webhook.py`, mocked provider); live validation (B5e) not started |
| CAR-027 persistence | P07, P10 | conversations, calls, turns | `/v1/conversations` | restart-durability integration test | B4 (schema, store, restart-durability tests), B5b (`POST /v1/conversations`), B5c to B5e (calls and live persistence) | Partial: B4 merged (#34; schema, store, `test_b4_store.py` restart cases); B5b adds the route that starts a conversation (`test_b5b_conversation_start.py`), B5c the routes for calls and B5d the turns written by the webhook, which are off; live persistence not started |
| CAR-030–036 retrieval, verification, refusal | P08, P09 | evidence_* | webhook tool | `test_specs_v2.py`, `test_ride_height.py` unchanged | B7d, B7e | Prototype (legacy Qdrant path, tests exist) |
| CAR-033/037 evidence display | P08 | evidence_references | `GET /v1/turns/{id}` | revision-validity test | B6a (references, recorded versions), B7f (resolved display fields) | Partial, backend (B6a): references written only with their turn, recorded versions in citation order, status `unresolved` (`test_b6_history.py::test_history_shows_the_recorded_versions_in_citation_order`, `test_b6_migration.py`) |
| CAR-038 coverage | P02 | coverage_* | `/v1/coverage` | manifest equals what is published in PostgreSQL | B7e | Not started |
| CAR-050–052 history | P10, P11 | conversations, turns | list and detail | cursor and scope tests | B6a | Partial, backend (B6a): list, detail and turn routes, owner and workspace filters in every statement, cursor walks (`test_b6_history.py`); owner-only read policies beneath them (B5a) |
| CAR-053/054 feedback | P13 | feedback | `/feedback` | tenant and idempotency tests | B6b (categories, deletion), B8b (P13's optional comment) | Partial, backend (B6b, B8b): the three categories, shown in history, deletion of the user's own report (`test_b6b_feedback.py`, `test_b6b_migration.py`); P13's optional comment, off by default, cleared at 88 days (`test_b8b_comment.py`, `test_b8b_migration.py`, `test_b8b_settings.py`); app screen not started |
| CAR-041 spoken output preserves approved facts, units, qualifications, refusals | P07, P08 | answers, evidence_references | webhook tool, controlled delivery path or blocked technical voice | staging real-speech checks (D-9, live call needs approval), physical-device checks | B5, B7e, M5 | Not started (release gate D-14) |
| CAR-043 selected complete reviewed procedures | P08 | procedures, steps | webhook tool | 07 serve-time requirements 1 and 3 (complete procedures), acceptance requirements; incomplete refusal tests | B7a–e | Prototype (procedure completeness in legacy path) |
| CAR-042 known-issue, TSB and recall discovery (conditional V1 enhancement) | P08 | manufacturer communications | webhook tool | rights-cleared or labeled synthetic cases (R3) | B7a–e if included (D-18) | Not started; conditional |
| Brain lifecycle (rights, review, publication, withdrawal, restore) | none | evidence_*, source_rights, brain_updates, brain_decisions, brain_ended_documents | operator commands | [13](13-evidence-protocol.md) §8 cases; 07 "Authoritative-scope acceptance requirements" | B7a–c, B7f | Partial: knowledge schema merged (B7a-1, #40); decisions, commands and recovery not started |
| CAR-060/061 vision, glasses preserved | none | none | `/v1/vision/query` | existing vision tests | B9 | Prototype (preserved) |

Security blockers from the historical audit map to: sessions and tokens (B2, B4, B5), unauthenticated
endpoints (A2, A3, B9), fail-open webhook (A1), transactional store and local JSON authority (B2–B4),
retention (B8), monitoring (B10), SpacetimeDB (B9), source rights (M3 gate G11).
