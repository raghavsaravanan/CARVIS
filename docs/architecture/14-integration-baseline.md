# V1 integration baseline

**Status:** proposed for owner approval (2026-12-18). Once approved, this is the single list of external providers for V1 and how each one is used.
It applies P-09 ([PRD §5](../PRD.md)): *integrate what we can legitimately access within the approved scope, simulate what we cannot,
and design so that an authorized integration can replace a simulation.* It records decisions already made; it does not reopen them.
The decisions it relies on are in [12-m2-roadmap.md](12-m2-roadmap.md) ("Owner decisions") and the decision records.
Rights detail for each data source is kept in the private source register, outside Git (M3 preparation).

**Access** is **C** when confirmed (a credential, code or an official page read on 2026-12-18), **A** when assumed, **N** when absent.
**Plan** is one of:

- **Real:** integrated for V1.
- **Simulated:** Stage S fixtures only.
- **Deferred:** after V1 or until a named trigger.
- **Excluded:** not in V1 without a new decision.
- **Retire:** being removed.

## 1. Technology providers

| Provider | Function in V1 | Access | Code status | Credentials (names only) | Plan |
| --- | --- | --- | --- | --- | --- |
| Vapi (with Daily WebRTC; Deepgram, an OpenAI model, ElevenLabs and Azure configured inside the assistant) | Voice transport and tool calls | C (keys in local config) | Legacy `/vapi-tool` is live. Version 2 ingress is built (B5c, B5d), but `settings.py` refuses to enable it until B5e | `VAPI_WEBHOOK_SECRET`(`_PREVIOUS`), `VAPI_PRIVATE_KEY`, `VAPI_ASSISTANT_ID`, `VAPI_CREDENTIAL_ID`, `CARVIS_VAPI_INGRESS`; iOS `PublicKey`, `AssistantID` | **Real.** Live validation is B5e (D-9 limits); ADR-0005 waits for that evidence. **Legacy under ADR-0013 (proposed 2026-12-20):** no further evaluation; replaced through the voice track and removed at its cutover (roadmap 15, VC-13) |
| Supabase (PostgreSQL and Auth) | The single store and the identity issuer | A (no staging project yet) | Backend done: migrations 0001–0017, JWT verifier. **iOS has no Supabase or Sign in with Apple client yet (M4)** | `CARVIS_AUTH_ISSUER`, `CARVIS_AUTH_AUDIENCE`, `CARVIS_AUTH_JWKS_URL`, `CARVIS_*DATABASE_URL`, `BACKUP_DATABASE_URL` | **Real** (D-1, D-2, ADR-0001/0002) |
| Render | API hosting and a cron job | A | Staging spec in `backend/ops/staging/render.yaml`, not applied. The root `render.yaml` is the old free prototype | set on the service | **Real**, staging only, at most $40 a month (D-7) |
| Cloudflare R2 | Encrypted nightly dumps | A | `ops/staging/backup.sh`, never run | `RCLONE_CONFIG_R2_*`, `AGE_RECIPIENT`, `BACKUP_TARGET` | **Real** (D-5) |
| LlamaParse (LlamaCloud) | Operator-side parsing of licensed PDFs into draft entries | C (key in local config) | `brain/sources.py` adapter behind a registration and permission gate (B7b-2). Never on a technician path | `LLAMA_CLOUD_API_KEY`, `CARVIS_PARSER_VERSION` | **Real, operator only** (ADR-0010; approved as baseline parser by merging #59, 2026-12-18). Its first live call is for the first rights-cleared source. Move `llama-cloud-services` to `llama-cloud` before that |
| Qdrant Cloud and fastembed (Hugging Face model download) | The prototype's verifier and search | C (key in local config) | Legacy serving path; must be reachable at boot | `QDRANT_URL`, `QDRANT_API_KEY`, `CARVIS_QDRANT_COLLECTION`, `CARVIS_INGEST_COLLECTION`, `FASTEMBED_CACHE_PATH` | **Retire** as evidence authority at B7f (ADR-0011). A discovery index is deferred (D-15) |
| NVIDIA Nemotron / NIM (OpenAI as alternate) | Camera and vision questions | C (key in local config) | Legacy routes only, 404 outside local | `NVIDIA_API_KEY`, `OPENAI_API_KEY`, `VISION_*`, `NEMOTRON_*` | **Deferred** (PRD deferrals; contract: phone camera deferred). The code stays behind the boundary |
| SpacetimeDB | None | C (token in local config) | Legacy vision routes and module | `SPACETIMEDB_URI`, `SPACETIMEDB_TOKEN`, `SPACETIMEDB_DB_NAME` | **Retire** in B9, after the read-only export (D-6, ADR-0007) |
| Meta Wearables DAT SDK, Apple Speech wake | Glasses; hands-free wake | C (SDK in app) | `ios/.../Glasses`, `Speech/VoiceListener.swift` | none | **Excluded** from V1 (Meta shown as "Coming Soon"; contract §0) |
| Apple Developer, TestFlight, Sign in with Apple | Distribution and sign-in | N (unconfirmed) | none | owner's account | **Real** in M4 and M5; an owner action |
| Error tracker, uptime check, iOS crash reports | Operations (PRD §15.2, contract M5) | N | none | none | **Open:** vendor not chosen, needed for M5 (decision in the PR) |

## 2. Automotive data providers

| Provider | Access | Rights for an AI or voice product | Plan |
| --- | --- | --- | --- |
| NHTSA vPIC (VIN decode) | C: public API, no key; built in `garage/vpic.py`, `POST /v1/vehicles/decode` | Federal public data; identity context only, never repair evidence | **Real** (approved 2026-11-25) |
| NHTSA recalls, manufacturer communications, complaints; Transport Canada recalls | C: public | Notices only, never procedures or values | **Deferred** to after M4 (D-18) |
| EPA FuelEconomy.gov | C: public | Context only (variant hints) | **Deferred** to after M4 (approved in principle 2026-11-24; never scheduled; no V1 journey needs it) |
| **MOTOR DaaS** | **No account, contract or key of our own** (repo, private register, local config and mail checked 2026-12-18). MOTOR publishes a shared sandbox key on its site | Sandbox terms: internal evaluation by employees and contractors only; no republishing; no storage right beyond use; not for commercial release. Production needs a license | **Preferred initial commercial provider** (owner, decision 15, 2026-12-18), with no paid license committed. One proof-of-concept adapter maps MOTOR's documented specification shape to draft entry files and is tested only on independently written synthetic responses. A sandbox call happens only with the owner's acceptance of the sandbox terms, in memory, never stored, never sent to a model. Not a V1 or M4 dependency |
| ALLDATA | N: partner enquiry only, no public API | None published; the pilot shop's subscription is not permission to copy or index | **Excluded** without a license (PRD; contract §6.5) |
| Mitchell 1 ProDemand | N: launch-only integrations, partner request form | None for content | **Excluded** without a license |
| HaynesPro WorkshopData | N: licensed web services, no sandbox | License-based | **Excluded** without a license |
| Tekmetric | N (A: approval-gated API with sandbox) | Shop records, not repair evidence | **Deferred** (PRD: after demand and shop authorization) |
| OEM service portals (Toyota TIS, Subaru, NASTF directory) | N | Terms prohibit copying or indexing without written permission | **Excluded** without written permission |
| CarAPI, Smartcar, CarMD, Shopmonkey | A: self-serve or partner | AI-use terms unverified | **Excluded** from V1. Not in scope; noted only so they are not rediscovered |

No authorized source of real repair evidence exists today. That is the external M3 gate ([12-m2-roadmap.md](12-m2-roadmap.md), M3).
It is not missing engineering.

## 3. How simulation maps to the canonical contracts and is replaced

One path serves both synthetic and real evidence. Only the source and the workspace's `synthetic` flag differ.

1. **Canonical contract:** draft entry files loaded by `brain.entries` (B7b-1) become the evidence tables of
   [03](03-data-model.md) (`source_documents`, revisions, fragments, `evidence_records`). These are reviewed and published only through
   `brain.updates` (B7c) and answered only through `brain.answer` (B7d, B7e).
2. **Stage S today:**
   - synthetic workspaces only (`workspaces.synthetic`, immutable);
   - the reserved make `simmotors` (migration 0011);
   - `source_documents_synthetic_only` rejects every real document;
   - every answer starts "Simulated data." and is never labeled verified (B7f adds `simulated: true` to the API).
3. **Replacing a simulation with an authorized provider needs no schema change.**
   - A licensed source is registered with its rights row before transmission (B7b-2).
   - It is parsed by an adapter that writes the same draft entry files: the LlamaParse adapter for licensed PDFs, or a structured
     adapter for an API such as MOTOR's specification data (the decision-15 proof of concept; production adds credentials, a
   `licensed` rights row and the contract widenings the proof of concept reports).
   - Then it goes through the same review and publication steps, in a non-synthetic workspace.
4. **What must exist before the first real source:**
   - the **Source removal** package (roadmap), which also drops `source_documents_synthetic_only`;
   - a qualified reviewer;
   - the real-evidence release gate.

   Stage S results never count as real coverage or as §14.3 or §15 evidence (PRD §14.0).
5. **Legacy Qdrant staging data** (`staging_synthetic.py`, "2030 Carvis Testbed") exists only because the legacy path must boot.
   It is not a Stage S evidence source, and it goes when Qdrant serving retires.

## 4. Engineering still needed for the approved V1 experience

| Item | Package | State |
| --- | --- | --- |
| Live voice validation and switching on version 2 ingress | B5e | Owner decisions 1–5 (staging, call script) |
| Brain activation switch, `simulated` labels, acceptance | B7f | Built, in review; activation needs the owner's yes |
| Account deletion | B8c | Owner decisions 7–9 |
| Legacy route authentication, SpacetimeDB retirement | B9 | After B5e and the export |
| Staging, backups, restore drill | B10 | Owner decisions 1–3 and accounts |
| Source removal | roadmap row | **Not started.** Required before the first real source (M3), not for Stage S |
| iOS `/v1` client, Supabase sign-in, Sign in with Apple | M4-3, M4-12 (D-3 cutover) | M4-3: client, email-code sign-in, Keychain, workspace choice and coverage, off unless configured. Sign in with Apple is built but off: it needs the paid Apple Developer Program. Cutover in M4-12 |
| Error tracker, uptime check, crash reports | M5 | Vendor decision |

No generalized connector framework is built. Apart from the single MOTOR proof-of-concept adapter (decision 15), no connector is built
for ALLDATA, Mitchell 1, HaynesPro, Tekmetric or any other unlicensed provider.
