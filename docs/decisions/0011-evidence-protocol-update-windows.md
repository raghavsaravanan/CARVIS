# 0011. Evidence protocol: PostgreSQL only, changed in update windows

- **Status:** accepted (owner, 2026-12-13; roadmap D-13)
- **Date:** 2026-12-13
- **Resolves:** roadmap D-13; F1 to F3 of [`07-brain.md`](../architecture/07-brain.md)
- **Supersedes:** none. **Amends** [ADR-0006](0006-brain-ownership-and-restore-safety.md) and
  [ADR-0010](0010-brain-knowledge-model-and-retrieval.md): the Qdrant projection, tombstones, control record and
  reconciliation are not part of V1 answers

## Context

A spoken value must be reviewed, published, right for this car and not contradicted, also while evidence changes and after a
database restore. Evidence changes a few times a week, by hand.

## Options considered

| Option | Assessment |
| --- | --- |
| Two live stores compared on every answer | No pause for changes, but every answer needs both, and new inconsistent cases kept appearing in review |
| PostgreSQL without a pin | Simplest, but a restored old database would speak withdrawn values unnoticed |
| The pin in another service | No deployment per change, but one more service that every answer needs. Can be added later |
| PostgreSQL, a pin in the app's settings, changes only in a window | Chosen |

## Decision

The protocol is [`13-evidence-protocol.md`](../architecture/13-evidence-protocol.md), revision 16.1, with every changed requirement in
its section 9 and every point in its section 11. Where any architecture document, ADR-0006 or ADR-0010 still says otherwise, it
prevails.

**Limits of the acceptance (owner).**

- The remaining safety risks (sections 5, 7 and 11) are accepted **only for isolated Stage S testing with synthetic evidence**.
- Real technician use needs the separate release gate and the owner's explicit approval. The gate includes successful live Vapi
  validation, withdrawal incident procedures and the real-evidence conditions (documented rights, a qualified reviewer).
  Recorder's detail, not the owner's words: the validation includes a test that late replies are discarded, and the incident
  procedures are tried out.
  - **Note (owner, 2026-12-20):** accepting [ADR-0013](0013-voice-conversation-architecture.md), the owner decided that its
    V-gate (roadmap 15, VC-12) replaces "live Vapi validation" here (gate G16). Every other condition stands, including the
    test that late replies are discarded (ADR-0013 A13).
- The acceptance authorizes no real source, no activation and no external action.
- The three corrections of 16.1 after the reviewed revision 16 (one update per number in the register; `load` checks before it stores; one
  wording) had no design review of their own. Their implementation is independently reviewed and tested.

**Completion requirements for B7d (owner).** Recorder's detail: B7e's compiler carries number 3.

1. Common technician shorthand, plurals and conversational filler are understood.
2. An unclear question gets a natural clarification, and a confirmation continues it.
3. Every technical answer names its subject.
4. Contextual follow-ups work, and a vehicle change resets them.
5. Understanding is measured on an evaluation suite of natural questions, with zero answers about a wrong part.

The voice model may propose a meaning; only the server's reviewed list decides it. The existing targets stay (PRD §13:
first feedback within 2 s at p95 under defined test conditions; a verified answer within 8 s at p95 for supported warm-path
queries) and are not lowered because Qdrant is deferred.

## Consequences

Each change of evidence stops technical answers for some minutes, for every shop. The register must be kept safe and backed up. Until B7f's
switch the existing path keeps serving; rolling back after it means removing the pin, so no technical answers, never an answer without the
gate.

## Verification

The acceptance cases of section 8, each guard also switched off once; the five requirements above; the existing spoken-output gate (D-14),
Stage S separation (D-20) and tenant isolation.
