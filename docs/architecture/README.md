# CARVIS V1 backend architecture (milestone M1)

**Status:** proposed for owner review, except the accepted decision records [ADR-0001](../decisions/0001-single-store-postgresql.md) (owner, 2026-11-22), [ADR-0002](../decisions/0002-identity-provider-and-token-model.md), [ADR-0003](../decisions/0003-tenancy-and-row-level-security.md) and [ADR-0004](../decisions/0004-api-versioning-and-error-envelope.md) (owner, 2026-11-23), and [ADR-0009](../decisions/0009-retention-and-privacy.md) (owner, 2026-12-11 and 2026-12-13). ADR-0006, as amended by ADR-0010, is accepted at the architectural level (owner, 2026-12-11); the detailed evidence protocol was accepted on 2026-12-13 ([ADR-0011](../decisions/0011-evidence-protocol-update-windows.md), roadmap D-13). Documentation only: no application code, migration, provider
configuration, or infrastructure changed in the PR that introduces these files. The owner approved
the direction in principle on 2026-11-15; each decision record stays `proposed` until the owner moves
it to `accepted` ([`../decisions/README.md`](../decisions/README.md)).

Authority: this set refines, and never overrides, [`../PRD.md`](../PRD.md) and the
[V1 Product Experience Contract](../product/v1-product-experience-contract.md) (§7 data/access, §8
V1 boundary, §11 M1 deliverables). Contract decision D-11 (identity/database vendors) is resolved by accepted ADR-0001 and ADR-0002,
and the store half of D-08 (single transactional store) by accepted ADR-0001. D-12 (retention)
is resolved by roadmap D-4 and accepted ADR-0009 (owner, 2026-12-11 and 2026-12-13).

## Evidence labels

| Label | Meaning |
| --- | --- |
| **[V]** | Verified in the repository code or tests during M1 |
| **[A]** | Taken from the historical [P0 audit](../audits/2026-11-15-p0-readiness-audit.md), not re-verified |
| **[W]** | Checked against vendor documentation during M1 (prices from third-party summaries are flagged) |
| **[R]** | Recommendation / design choice |
| **[?]** | Unverified assumption; an **implementation gate** until validated |

## Principles

Production-grade quality from day one, infrastructure sized for one initial tester, clean
architecture that scales without fundamental redesign, nothing more than necessary.

1. One transactional store (PostgreSQL), which also holds all evidence of V1 answers. Qdrant serves only the prototype's
   path until B7f; it never holds identity or transactions.
2. FastAPI is the single policy enforcement point; PostgreSQL row-level security (RLS) is a second
   layer, not a substitute.
3. Authority comes only from a verified principal and server-held state. Anything a client, a
   webhook payload, or an LLM can supply is untrusted correlation data.
4. The deterministic verified-answer pipeline (`backend/spec_retrieval.py`, `spec_schema.py`,
   `conversation.py` verification and refusal behavior) is preserved. Architecture adds checks; it
   never relaxes one.
5. Modular monolith, one container per environment, no microservices, no queue framework.
6. Every change ships as a small PR with tests first, a rollback, and independent review.

## Contents

| Document | Purpose |
| --- | --- |
| [01-current-state.md](01-current-state.md) | What the repository actually does today, with code references |
| [02-target-architecture.md](02-target-architecture.md) | Target design, flows, trust boundaries, external-reference review |
| [03-data-model.md](03-data-model.md) | ER diagram, field dictionary, constraints, retention |
| [04-identity-tenancy-rls.md](04-identity-tenancy-rls.md) | Authentication, authorization, RLS, roles, workers, `resolve_call` |
| [05-api-v1.md](05-api-v1.md) | Versioned iOS/backend contract |
| [06-vapi-ingress.md](06-vapi-ingress.md) | Webhook authentication, call binding, provider validation gates |
| [07-brain.md](07-brain.md) | CARVIS Brain ownership, authoritative scope, knowledge model and construction, retrieval layers, outcomes, spoken-output integrity, restore safety |
| [08-migration-and-spacetimedb.md](08-migration-and-spacetimedb.md) | Migration invariants, rollback tests, SpacetimeDB retirement |
| [09-deployment-operations.md](09-deployment-operations.md) | Environments, backups, costs, observability, privacy, runbooks |
| [10-threat-model-and-tests.md](10-threat-model-and-tests.md) | Threats, security acceptance tests, release gates |
| [11-traceability-matrix.md](11-traceability-matrix.md) | P0 requirement → screen → entity → endpoint → test |
| [12-m2-roadmap.md](12-m2-roadmap.md) | Track A / Track B PR sequence, B7a–f, R3, M3 acquisition, owner decisions, B1 contract |
| [13-evidence-protocol.md](13-evidence-protocol.md) | The accepted evidence protocol (D-13): which records matter, evaluation, answering, update windows, recovery |
| [14-integration-baseline.md](14-integration-baseline.md) | Every external provider: access, rights, V1 plan (real, simulated, deferred, excluded), and how simulation is replaced |
| [15-m4-m5-roadmap.md](15-m4-m5-roadmap.md) | The approved Figma design reconciled with the repository; M4 packages and acceptance criteria; wake-word feasibility; the voice track (ADR-0013); M5 external dependencies and release gates |
| [16-voice-migration.md](16-voice-migration.md) | Voice migration plan for ADR-0013 (proposed): what is kept, replaced and deleted, the phases, the B5 disposition and the test rewrite |

Decision records: [`../decisions/`](../decisions/) 0001–0013. ADR-0001 was accepted by the owner on
2026-11-22 and ADR-0002 to ADR-0004 on 2026-11-23. On 2026-12-11 the owner accepted ADR-0006 as amended by ADR-0010
at the architectural level (detailed evidence protocol: ADR-0011, accepted 2026-12-13) and ADR-0009 for the D-4 retention values;
on 2026-12-13 the rest of ADR-0009; on 2026-12-19 ADR-0012, with the owner's decisions recorded in it. ADR-0005, ADR-0007 and ADR-0008 remain `proposed`; ADR-0013 (voice, amended 2026-12-20) is `proposed` and awaits the owner's final approval. Each record's status line is authoritative.

## Scope guard for V1

In: personal workspace plus operator-provisioned shop association, Garage, durable conversations,
evidence display, feedback, account deletion, Brain review through operator commands, one
staging and one production environment, an independent nightly database dump. Added by the owner on
2026-12-19 (ADR-0012, roadmap 15): shop jobs with technician observations and completion summaries,
user-created shops, shop invitations, a demonstration shop for rehearsing onboarding, and the manager
dashboard on iPhone and the web (M4-13).

Deferred: SSO, an organization layer above shops, analytics suites, usage billing, a generic job
queue, OpenTelemetry collectors, rank fusion or reranking unless the R3 comparison adopts it
([12-m2-roadmap.md](12-m2-roadmap.md)), HA/multi-region, Brain upload UI, phone
camera input, a paid VIN-decode vendor. A PR that adds a table or service not required by a P0 row
in [11-traceability-matrix.md](11-traceability-matrix.md) needs written justification.
