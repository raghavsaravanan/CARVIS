# 0005. Vapi webhook authentication and call binding

- **Status:** superseded by 0013 (ADR-0013 accepted 2026-12-20) for all future voice work
- **Date:** 2026-11-15
- **Resolves:** PRD CAR-020–027; contract §7.2
- **Supersedes:** none
- **Note (2026-12-20):** superseded by [ADR-0013](0013-voice-conversation-architecture.md) (accepted 2026-12-20). Vapi
  stays in service until the migration in [doc 16](../architecture/16-voice-migration.md) retires it, and this record's
  gates apply to any Vapi use until then.

## Context

`/vapi-tool` fails open without `VAPI_WEBHOOK_SECRET`; `bind_call` can overwrite another session's
mapping; the webhook path trusts a payload-supplied session ID and caller-supplied `shop_id`
([`../architecture/01-current-state.md`](../architecture/01-current-state.md)).

## Options considered

| Option | Assessment |
| --- | --- |
| LLM- or client-echoed call token as authority | **Rejected**: both are attacker-influenced |
| Trust the client-supplied `vapi_call_id` after JWT check | Rejected: a caller can name another user's call |
| JWT-owned row ∧ provider-confirmed nonce ∧ unique unbound mapping | Chosen |
| Server creates the Vapi call and learns the ID first-hand | Preferred if the iOS SDK can join it (gate G-V5) |

## Decision

Client call metadata is correlation data only. Webhook credential: Vapi Custom Credential (HMAC if
validated, otherwise Bearer in `X-Vapi-Secret`), constant-time comparison, boot refusal without it,
two secrets for rotation. Binding requires F1 row ownership, F2 confirmation from Vapi's own record
including a single-use 60 s nonce, and F3 atomic unique bind; failure is closed (`bind_unverified`).
Webhook resolution uses the minimal `resolve_call` function and ignores payload/tool-argument
tenancy. Dedupe in `webhook_events`. Details and tests:
[`../architecture/06-vapi-ingress.md`](../architecture/06-vapi-ingress.md).

**Pending validation (implementation gates G-V1…G-V6):** credential/HMAC canonicalization and
timestamps, `GET /call/{id}` contents, `X-Call-Id`, Zero-Data-Retention behavior, SDK join of a
server-created call, retry semantics. This record stays provisional on those points until a real
staging call validates them (decision D-9).

**Provisionally approved for B5c (owner, 2026-12-13), until the live validation:** Vapi is asked twice, before and
after the bind is written, and then again whenever the last answer is 60 s old. A call whose end never
reaches CARVIS therefore stays usable for at most 60 s.

## Consequences

Two provider calls at bind time (3 s timeout each); bind failures are retryable. Rollback: the
Track A hardening (fail-closed secret, no rebind) remains independent of this record.

## Verification

Adversarial binding tests, replay/idempotency tests, fixtures captured from the staging call, gate G15.
