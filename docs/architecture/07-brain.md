# 07 — CARVIS Brain: ownership, evidence lifecycle, knowledge model, restore safety

## Ownership

PostgreSQL is the only source of truth for source documents, revisions, evidence state, review
decisions and coverage, and the only store that V1 answers read ([13](13-evidence-protocol.md) §2). Qdrant serves today's
prototype until B7f; a search over it may come back after V1, only to propose a subject (requirement 8). It never holds
identity, decisions or transactions.
Global versus shop-specific access is explicit: every source and record names its `brain_scopes` row (global or one
workspace), and the server derives the scopes of an answer ([04](04-identity-tenancy-rls.md) "Authorization"). A document's one `source_rights` row is mandatory before review and publication (contract D-10: a
subscription is not permission to process or present content). Operators work with commands and their own database
login (13 §6); no internal API, no mechanic-facing administration.

The existing ingestion and review tooling (`backend/ingest.py`, `backend/migrate_v2.py`) is kept for the prototype's path
until B7f. New evidence arrives as entry files, and the database records who decided (13 §6.1 and §6.2).

## Serve-time rule (mandatory requirements)

**The accepted protocol is [13-evidence-protocol.md](13-evidence-protocol.md) (owner, 2026-12-13, [ADR-0011](../decisions/0011-evidence-protocol-update-windows.md)).**
It rules every detail: which records matter (§3), evaluation (§4), answering (§5), changing evidence (§6), restores (§7) and the
acceptance cases (§8). "13 §n" below means its section n; where a text here is less exact, 13 prevails.

Status: the owner approved the requirements below on 2026-11-22, and on 2026-12-13 with the changes that 13 §9 names. They are
written here as changed. ADR-0006 and ADR-0010 are accepted at the architectural level (roadmap D-8), as amended by ADR-0011.

**Current implementation unchanged.** The existing prototype and retrieval path
(`backend/spec_retrieval.py`, the legacy Qdrant verified path and its tests) keep serving exactly as
today until B7f's reviewed activation switch, where the legacy routes are on at all ([12](12-m2-roadmap.md) "Legacy
containment"). Nothing here authorizes a new serving path, a gate
bypass or a production fallback. The new PostgreSQL-first Brain serves nothing until it satisfies
the accepted protocol and its acceptance cases.

No search decides which records are considered: a record that a search misses must never hide a conflict, a withdrawal or
a missing procedure step.

### Mandatory serve-time requirements

1. **Authoritative scope, from PostgreSQL.** The full potentially applicable scope for the resolved query (confirmed vehicle
   snapshot, server-derived `brain_scopes`, subject, operation, property and position) is read: every record of the
   subject, with words mapped by the reviewed term list, across all revisions and sources, **plus everything that a needed
   record requires** (procedure steps, prerequisites, values, linked warnings) and its peers. It is read in the transaction
   that also records the turn; the same head at both ends means that its statements saw one state. A record whose
   applicability depends on an attribute the snapshot lacks is included as *undetermined*, never
   dropped and never a wildcard; a record a known attribute excludes never interferes with the
   answer. The scope is never truncated: over 256 records the query refuses with `clarification` ("narrow the component and
   operation") (13 §3).
2. **One copy, checked when read.** V1 has no second copy of the evidence, so nothing is compared between stores. Every
   record in a use, published or not, is checked when it is read: its digest, the content contract, and the columns that
   found it against its content. A record that fails refuses with `unverified` (13 §4, S3).
3. **State-specific treatment.** A record's state, its applicability and its integrity are separate checks (13 §4).
   - `pending` and `rejected` records neither authorize nor block and do not count toward the scope bound.
   - A verified but unpublished record is never spoken. It blocks only through a contradiction with, or as a requirement
     of, a published record: an unpublished requirement is always `incomplete`; a contradiction is `conflict` once
     the record is applicable, and until that is determined the outcome is that of the next point. Undetermined
     applicability alone never blocks for an unrelated unpublished record.
   - A published record with undetermined applicability yields `clarification` while the user can supply a missing detail, and
     `unsupported` if not. A conflict or a gap that is certain anyway is reported first.
   - A withdrawal with a non-blocking reason (`incorrect_extraction`, `superseded`, `rights`) removes the record before
     anything is evaluated. Whatever requires it is `incomplete`.
   - A `suspect_conflict` withdrawal (`conflict`) and a `quarantined` record (`unverified`) block within the potentially
     applicable scope, whether the record is applicable or undetermined.
4. **Fail closed, availability first.** PostgreSQL unreadable or too slow, no pin, an open update window, or a newest head that is
   not the pin refuses with `brain_unavailable` before any other evaluation; never a guess. Qdrant is not needed for a technical
   answer.
5. **No decision comes between reading and release.** The head is compared with the pin first and last in the answer's
   transaction. Every decision, of every kind, needs a committed `open` and then waits 30 seconds in the database; an answer that
   sees the `open` refuses, and one that does not is sent within 5 seconds or not at all (13 §5; what is left: requirement 6).
6. **Last check and residual.** The head is read last. What can still go wrong is stated in 13 §5, §7 and §11. **It is accepted
   for isolated Stage S testing with synthetic evidence only (owner, 2026-12-13, ADR-0011); real technician use needs the
   separate release gate and the owner's explicit approval.** An answer already sent is not recalled when its evidence is withdrawn
   later: its evidence reference then renders "source withdrawn" in history, and the operator runbook treats a withdrawal of
   safety-critical evidence as an incident to notify affected recent users. Withdrawn evidence is never reused in any later
   answer. Delivery-side recall is a future enhancement.
7. **Deterministic outcomes.** Every input has exactly one outcome: the first stage of 13 §4 that applies.
8. **Discovery never authorizes.** Lexical or dense discovery may only propose a subject or
   operation mapping, which re-enters requirement 1, or order equivalent citations inside the
   evaluated set. It never adds a record, removes one, or chooses the scope.
9. **No bypass.** If the gate cannot run, the outcome is `brain_unavailable`. It cannot be disabled by a flag; rolling back
   after B7f means removing the pin, so no technical answers (ADR-0011).
10. **Existing checks stay mandatory.** Python verification stays authoritative; the gate adds
    checks and never relaxes one. The existing `evaluate_candidates` safety checks (schema and
    evidence validation, variant clarification, revision and value conflict, procedure grouping and
    ordered completeness) remain mandatory. The current implementation does not implement these
    requirements; B7e extends it, or the gate around it, without relaxing any existing check.

### Protocol findings F1 to F3 (resolved)

- **F1, a record missing from the projection:** cannot arise; there is no second copy.
- **F2, non-overlapping blocking states:** a record's class depends on its one state, so each blocking state keeps its
  own outcome, also while applicability is undetermined (13 §4; cases 1 and 3).
- **F3, decisions other than withdrawals:** closed for every kind of decision by the update window and the head
  (requirement 5; cases 2 and 4 to 7), apart from the residual of requirement 6.

### Protocol gate

**Cleared on 2026-12-13** within the limits of ADR-0011: the dependent packages may be built. B7f's activation additionally
requires the acceptance cases of 13 §8 to pass on real PostgreSQL and the owner's explicit approval. The acceptance
authorizes no real source, no activation and no external action.

### Per-record invariant

An evidence record may be spoken only if **all** of the following hold:

1. **State:** its latest decision is `publish`, in an update history whose newest head is the pin.
2. **Digest:** its content has the digest of the record and of that decision, and passes the content contract; the columns
   that found it agree with the content.
3. **Rights:** its document's right allows storing and excerpts and has not ended. `verify`, `reapprove` and `publish` refuse
   otherwise, and `end_rights` withdraws every record of the document for good (13 §6.1). Serving checks `allow_excerpt`
   again (B7e): an answer speaks a record's body, which holds its source's words (a specification's conditions, warnings and
   notes; the prose of procedures, steps and warnings), so the compiler refuses as `unverified` any answer that would speak a
   record whose document's rights do not allow excerpts, or whose rights it cannot read (`Record.excerpt` is false unless
   the database says otherwise). A record's `source` block (excerpt, header, section, table) and its fragments' text are
   never read by the compiler, so they reach no answer; the turn's text is the only text that the history, the export and
   the webhook's reply carry. **Any future path that gives out a source's words** (a displayed excerpt, a quoted table
   cell, an evidence card) must check `allow_excerpt` for that source in the same transaction and fail closed; whether a
   provider's model may receive one is `allow_external_model` (13 §9).
4. **Evaluation:** it is applicable, everything it requires is published, nothing contradicts it, and the existing
   `evaluate_candidates` checks pass (requirement 10).

Every other case has its outcome in 13 §4. The prototype's path keeps its own checks (`verification_status`,
`verification_digest == evidence_digest()`) until B7f.

## Changing evidence, withdrawing and restoring

The commands, the roles and what the database enforces are in 13 §6, restores and recovery in 13 §7. What every package and
runbook must keep:

- **Evidence changes only in an update window,** all decisions of an update or none, each appended with the login that made
  it and bound to the record's digest. The publisher's login made none of the records' latest reviews.
- **A withdrawal is in effect from its commit,** and `brain open` stops all technical answers at once. A command that fails or dies
  never turns an answer back on, except as 13 §7 states for a database that is set back unnoticed while a window is open.
- **An update is in the register before it goes to the database,** so the next command finds every decision that a failed
  transaction or a restore has lost, and no pin is shown until it is back or given up by name.
- **Nothing is deleted, but an ended source is erased.** Decisions and records are never removed. When a document's right
  ends (`end_rights`, after which every record of it is withdrawn), the same transaction erases its text everywhere in the
  database: title, publisher, provenance, revision label, fragments, the records' content down to what finds them and
  what they block, and the answers that cited them ([03](03-data-model.md), "Immutability rules"). Historical
  `evidence_references` remain and render "source withdrawn". A quarantined or suspect record of another document that
  requires or contradicts an erased one still blocks, because its subject, applicability and requirements survive.
- **The register and the backups.** `brain erase` deletes the entry files of ended documents from the register once no
  backup can bring them back: `CARVIS_BACKUP_DAYS` (default 14, the staging bucket's lifetime) plus one day after the
  `end_rights`. Until then `replay` after a restore loads and erases them again, and `check` reports text that stayed in
  the database or a file that is overdue. A file of an ended document is never loaded again (`load` refuses it, and the
  database refuses every new row of an ended document). Set `CARVIS_BACKUP_DAYS` to the longest life of any backup.
- **Outside copies are the operator's** ([staging runbook](../backend/staging-runbook.md), "Source removal"): drafts,
  registration files, originals and their page files, parser services, and `source_rights.reference`, which must name
  the agreement without repeating the title. **Before serving after a restore, run `brain replay`:** until then the
  restored database holds the text again (history and export would show it).
- **Residual:** an erased row's old version stays in PostgreSQL's dead tuples and write-ahead log until vacuum and WAL
  recycling, and in physical backups (PITR) for their retention.
- **Remove the pin before ANY PostgreSQL restore or PITR.** After a failover, restart the API before the next window.
  Without a pin technical questions get `brain_unavailable`; sign-in, Garage, history and feedback keep working.
- **Trust never comes back by itself.** After a restore either the heads prove that the whole history is there, or
  every record is quarantined until a reviewer has decided again and every lost one is accounted for, or answers stay off.
- **The reason of a withdrawal is a safety decision.** `incorrect_extraction` and `superseded` remove a contradiction, so the
  other record may be spoken; `suspect_conflict` keeps blocking. So only a reviewer withdraws.

As built (B7a-2): the database enforces 13 §6.1 itself ([04](04-identity-tenancy-rls.md) "Deciding about evidence").
Two limits, both failing safe: `publish` needs everything that the record requires to be published for every kind
of record, not only a procedure or warning; and an update's text may have at most 4 MB, so a `recover`, which names every record, works up to
about 30,000 records. The commands of 13 §6 and §7 are `python -m brain.updates` (B7c, [configuration](../backend/configuration.md));
`brain.entries load` does not register a file, so operators load with `brain.updates load`.

## Scope schema generation

The new path uses the record's `scope_id` in PostgreSQL (B7a-1), where the prototype uses the Qdrant payload's `shop_id`,
as an additive schema generation, activated only through the full acceptance suite
(the synthetic `backend/tests/fixtures/synthetic-acceptance.json` plus new global/shop cases). The existing
"no cross-vehicle or shop fallback" tests are extended to global-versus-shop.

## Knowledge model (logical)

Physical tables are those of B7a-1 (`0011_knowledge`) and B7a-2 (`0016_evidence_decisions`, the decisions), [03](03-data-model.md), and the content contract is
`backend/brain/contracts.py`; this is the logical contract they must satisfy ([ADR-0010](../decisions/0010-brain-knowledge-model-and-retrieval.md)).

- **Source document and revision:** origin, rights basis and permitted processing and presentation,
  `global` or workspace scope, source hash, revision, integrity.
- **Source fragment:** original text, table, row, page, section, warning or figure locator, parser
  and extraction version, exact link to the source revision.
- **Entity and terminology:** canonical component, system, tool or identifier (`vocabulary`); one
  list of reviewed aliases for every shop, kept in B7d's code and reviewed like it, not as evidence (B7a design); typed relationships. An actuator is not an alias for its whole system.
- **Applicability:** explicit configuration (market, engine, transmission, trim, equipment, build or
  VIN constraints where required). Unknown is never a wildcard; a VIN decode is not sufficient for
  every variant.
- **Specification:** subject, operation, property, position, raw and decimal value, unit, range,
  limit, tolerance or ordered torque-angle sequence, conditions and warnings, at source precision. In a table the raw
  value is the whole cell of a named column, with the one unit that its cell, header or unit column gives. The row stands
  directly under that header (Markdown's one rule line may stand between) in one cited fragment, so a fragment serves one row until B7b-2 keeps a table's structure. A form that the contract does not know is refused.
  Only deterministic, explicitly supported unit conversions.
- **Procedure:** prerequisites, tools, warnings, ordered steps, conditional branches, dependencies
  and linked specifications; completeness is checked as a group.
- **Manufacturer communication (conditional V1 enhancement):** type, attribution, applicability,
  date or revision, documented conditions and limits. A TSB is not a recall; neither proves a fault
  or an open campaign on an individual vehicle; no automatic diagnosis.
- **Reviewed relationships**, only as needed: `part_of`, `alias_of`, `applies_to`, `requires`,
  `precedes`, `references`, `supersedes`. A statistical association is discovery only, never proof.
- Review decisions, evidence versions, immutable answer evidence references and coverage entries
  (existing entities; [03-data-model.md](03-data-model.md)).

Only accepted evidence authorizes a technical claim. Verified facts, attributed manufacturer
communications, technician observations, shop records, visual hypotheses, statistical associations,
AI inference and pending extractions stay distinguishable; observation or assistant history is never
proof that a repair was performed.

## Knowledge construction (operator only)

Register the source and its permitted processing **before** upload or any third-party transmission;
parse into page-, section- and table-aware fragments; normalize without losing the original
representation; extract typed `pending` records; resolve reviewed terminology and dependencies;
validate layout, values, applicability, revisions, conflicts and completeness; a qualified reviewer
compares against the original; digest-bound review decision; the publisher publishes, both in an update window (13 §6);
publish the coverage manifest; monitor gaps and supersede or withdraw.

**Coverage manifest and audit report (B7e, as built).** `python -m brain.coverage [--json]` is internal and operator-only (the
app's `GET /v1/coverage`, M4-2, applies the same rules to one workspace's scopes as `carvis_app` and shows only subjects, never
sources, counts or gaps; [05](05-api-v1.md)). It connects as `brain.updates` does (`CARVIS_OPERATOR_DATABASE_URL`, a login with `carvis_reviewer` or
`carvis_publisher`, whose row-level security lets them read every knowledge row; no new role) and reads in one
`REPEATABLE READ` transaction of a read-only session. Per scope it reports the published, servable subjects by vehicle
(make, model, years, variants), kind and subject; the records by the state of their latest decision (pending, verified,
rejected, published, quarantined, suspect, withdrawn, erased); each source with its rights basis, `allow_store`,
`allow_excerpt`, revisions and the end of its right; and the gaps it can define: subjects with records but none published,
procedures whose steps are not exactly 1 to `step_count` (or, once published, have a step that is not), records whose
content no longer passes the contract or its digests, and published records that cannot be spoken because they, or
anything they require directly or not (steps, values, prerequisites, warnings), are not published, not readable, or of a
source whose rights do not allow excerpts (a document without a rights row counts as not allowing them). Only a published
record with none of these counts as covered. It prints no source text and no rights `reference`. A synthetic
scope is reported as "simulated — not coverage": its subjects are listed apart and never counted as covered. A listed
subject is not a promise that every question about it is answered; the gate decides per question (13 §4). A dashboard
remains optional (V1 contract D-09).

- Structured JSON or CSV maps directly through the validated schema (JSON since B7b-1: a draft becomes an entry
  file, which `python -m brain.entries` loads, synthetic sources only). Digital PDFs use the existing
  LlamaParse adapter; complex or scanned tables use review and exact source transcription. Diagrams
  keep their location and references, never an automatic mechanical interpretation.
- No cloud parser and no external model receives a source, shop data or restricted content without
  source-specific permission. Docling is a conditional alternative, adopted only if measured
  extraction quality or cost warrants it.
- Normalization preserves technical forms (`3.5 L`, `P0302`, `10.5 Ω`, `M12 × 1.5`, `90° + 45°`),
  left/right and front/rear, sign, decimal, range and tolerance, units, row and column association,
  warning scope and heading context; ingestion and query normalization use the same rules.
- As built (B7b-2): `python -m brain.ingestion` ([configuration](../backend/configuration.md)) registers the original
  (`brain.sources`), parses it behind one permission gate (LlamaParse needs `allow_cloud_parse` and
  `allow_external_model`, since its parsing modes may run a model), normalizes without rewriting (`brain.normalize`),
  maps words with B7d's reviewed list and tokenizer (`brain.terms`: a text resolves whole or not at all) and extracts
  typed records into the same draft file (`brain.extract`), never across a page break and never with a guessed value,
  variant or step link. The content contract reads limits (`max.`, `min.`, `≤`, `≥`) and torque-then-torque-or-angle
  sequences (`20 N·m + 90°`); every neighbouring form stays refused. Every text of the source (section, table, excerpt,
  header and value column) and the value may hold only ASCII and a few unit and sign characters, so no lookalike such
  as Cyrillic `mах`, a fullwidth `Ｆｉｎａｌ` header or `90º` hides a limit word, a stage word or an angle; it also
  refuses a negation beside the value (`not max. 12 mm`), `nm` with a lowercase `n` (only `N` names newton metres) and
  a torque or sequence beside a further stage (an angle or a stage word in its row, or a stage word in its excerpt). The
  stage words are built from the prose check's vocabulary: every number word (`first`, `a quarter`, `twice`) and every
  turn word (`turn`, `rotation`, `revolution`, `click`, `twist`). These lists are a net, not proof: headers are not read
  for limit words or negations, and plain-ASCII stage markers without a stage word (`+ 90`, `90 grad`) pass them. One
  fragment still serves one table row. Query normalization is unchanged: what both sides share is the term list and its
  tokenizer.
- The original source is the evidence, not the generated extraction. Synthetic fixtures are never
  published to a real pilot scope.
- **Stage S synthetic evidence (PRD P-09, §14.0; owner direction 2026-11-24).** Synthetic evidence may be
  served to validate the experience only through a server-issued Stage S mode bound to a dedicated synthetic
  workspace: never part of any real workspace's or the global scope resolution; labeled "simulated" in spoken
  and displayed output and durably in turns, history, evidence cards and feedback; never shown as verified;
  never counted as coverage or as Stage R or C evidence. The owner approved this direction on 2026-12-11 (roadmap
  D-20). B7a-1 encodes the partition in the schema: an immutable marker on the workspace, scope, source and record, a reserved
  fictional make, and `brain_scope_ids`, which never returns real and synthetic scopes together. Serving and labels come with B7e and B7f: the spoken "Simulated data.", `"simulated": true` in the tool result, and in `/v1`
  `simulated: true` on conversations and turns with evidence `status: simulated` ([05](05-api-v1.md)).

## Retrieval layers

1. **Structured exact retrieval** over the authoritative scope (above), with words mapped by the reviewed term list (13 §3). The
   only layer in V1.
2. **Technical lexical matching** beyond that list, for discovery of the subject and operation.
3. **Dense semantic discovery** (existing `BAAI/bge-small-en-v1.5` embeddings) as an optional,
   measured enhancement.

Layers 2 and 3 only help find the scope or choose a citation; they never authorize, add or remove
evidence. Adopting layer 2, layer 3 or any rank fusion requires the bounded R3 comparison
([12-m2-roadmap.md](12-m2-roadmap.md), "R3", deferred until after M4).

## Outcomes and response compiler

Outcomes: `verified`, `clarification`, `unsupported`, `incomplete`, `conflict`, `unverified`,
`brain_unavailable`. `unsupported` is the canonical name for the no-match refusal, which the
legacy path reports today as code `unavailable` (`SpecificationRefusal` default). The legacy code
and its API behavior stay unchanged until B7f's reviewed switch; B7e defines the versioned mapping
from `unavailable` to `unsupported`. A partial answer is allowed only for separable parts of a multipart question,
each independently verified and labeled as covering only that part. A procedure is never delivered
partially: a missing required step or dependency makes it `incomplete`, which refuses (CAR-043).
Ambiguity is never resolved by guessing. A vehicle switch invalidates derived facts and pending
responses: a vehicle switch ends the conversation, each request is evaluated against the immutable snapshot and
call generation captured when it began (query mapping, authoritative scope, verification), configuration is read
only from that snapshot, and the answer is released only if the call is still current at release
([03-data-model.md](03-data-model.md), "Vehicle context rules"; B7d, B7e).

A deterministic compiler builds each answer from approved facts, units, conditions and citations
into one versioned answer from which both the spoken and the displayed output derive. An LLM may
classify the question's intent and slots for the resolver below; it never phrases, paraphrases, summarizes or generates
the delivery of technical guidance (owner, 2026-12-20; [ADR-0013](../decisions/0013-voice-conversation-architecture.md)),
and it cannot override the gate or supply a critical value, unit, condition, step or refusal. The compiled text is
spoken verbatim through a pure, versioned spoken form. Each answer records the exact source and record versions;
withdrawn evidence remains in history marked withdrawn and is never reused as active guidance.
Source deletion and retention rights are respected; revocation metadata is kept without retaining
restricted content.

## Follow-up query resolution (ADR-0013, accepted 2026-12-20)

Contextual follow-ups ("and the rear?") are a V1 requirement (CAR-022). They are resolved **before** the answer
transaction, where protocol 13 §5 already places question understanding ("outside any database transaction"). The
evidence rules do not change.

**Inputs to the resolver** (all server-side, tenant-scoped):
- the transcript of the utterance, after the inbound normalizer;
- the model's structured intent: slot keys from the reviewed vocabulary, each marked as heard or inherited, with a
  confidence;
- the voice session's last resolved subject (slot keys) and pending clarification.

**Contract.**
1. The Brain receives one standalone question. A standalone utterance is passed as its transcript. An utterance with
   inherited slots is passed as a deterministic rendering of the merged slots from the reviewed vocabulary; no model
   writes it.
2. Only subject slots are carried: component, position (axle, side), operation, property. **The vehicle is always the
   conversation's confirmed snapshot**; neither the model nor the resolver can name, change or add a vehicle, variant
   or configuration attribute. A heard attribute that differs from the snapshot goes to the existing vehicle-conflict
   handling.
3. The resolver never carries or adds a value, unit, condition, step or citation. It carries keys, not answers, and a
   previous answer is never reused: every follow-up runs the full transaction.
4. Every slot the model marks as heard must appear in the transcript through the reviewed term list; an inherited slot
   must exist in the session context. Low confidence, more than one plausible carry-over, or a failed check gives a
   clarification instead of a question.
5. The Brain's own mapping, gate and refusals then decide exactly as for a typed question; if the resolved question
   does not map, the Brain clarifies or refuses with its fixed text.
6. The turn records the transcript and the resolved question, and the card shows which question was answered.

**Additive compiler output.** The compiled text carries segment metadata: sentence boundaries, and which segments are
warnings, cautions or conditions. It changes no text; it lets voice resume at a segment start and never let a warning
go unheard silently (ADR-0013 §4). Resuming or repeating follows 13 §5 "Repeats": the stored text only if the new
evaluation cites the same records, versions and digests and compiles the same text; otherwise the new refusal, or
`unverified` if it would be another answer.

## Spoken-output integrity (V1 release gate)

Approved by the owner on 2026-11-22 as a mandatory V1 release gate (roadmap D-14). Actual technical
speech must preserve the server-approved facts, units, qualifications and refusal outcomes,
including after interruption, retry and vehicle switch. A prompt instruction is not assurance: the
gate is validated against real spoken output on staging (B5, D-9; a live staging call still needs
its own owner approval) and on physical devices (M5). If the voice provider cannot deliver
controlled critical content reliably, CARVIS adds a controlled speech-delivery path or blocks
technical voice release; verification is never relaxed. ADR-0013 (accepted 2026-12-20) is that controlled path: signed speech
tickets carrying the Brain's turn ID, a pure versioned spoken form with vendor normalization off, and the V-gate
(roadmap 15, VC-12) as the live validation.

## Tests

**The acceptance cases are those of 13 §8**, each for the package it names: on real PostgreSQL, asserting what the user hears, and that no
unverified value is ever spoken. Each guard of 13 §4 to §7 is also switched off once, and the suite must then fail. B7f is not
activated before all of them pass. They replace the twelve two-store cases that stood here.

### Authoritative-scope acceptance requirements

B7d and B7e acceptance must also cover, in the same way:

- each of the ten mandatory serve-time requirements, including a conflicting record far down any ranking, a missing step or dependency
  (never a partial procedure), both bounds (256 records in the scope, 32 citations), and unknown applicability;
- each state class of requirement 3, including inert `pending` and `rejected` records, non-interfering unpublished evidence,
  conflicting unpublished evidence that is undetermined and then applicable, a required unpublished record, and each
  withdrawal reason;
- A and a conflicting B: both published ⇒ refuse; B withdrawn `superseded` ⇒ answer from A; B withdrawn
  `suspect_conflict` ⇒ still refuse; one removed and one quarantined record ⇒ refuse; every answering record removed ⇒ `unsupported`;
- PostgreSQL down, or slower than the limits of 13 §5 ⇒ `brain_unavailable`, also while Qdrant still answers;
- global versus shop scope isolation, and refusal of evidence without rights.
