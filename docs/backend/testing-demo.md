# Carvis demo verification

Complete [the v2 migration checklist](qdrant-v2-migration.md) before expecting numeric answers. Pending records cannot answer questions.

## Oil-change demo

Confirm the reviewed vehicle's year, make and model, and its actual transmission. Ask one exact operation:

- “Engine oil capacity with filter, 6MT.”
- “Engine oil capacity without filter, 6MT.”
- Repeat with CVT only when that is the confirmed configuration.

No real capacity document is available for this demo: the one used before has no established usage rights, so
do not use it or its records. The automated tests run the same questions on an invented vehicle (2020
`simmotors` `qzx`), where the answers are 75.3 L with a filter change and 71.3 L for oil only
([fixtures README](../../backend/tests/fixtures/README.md)). Those numbers are synthetic: never present them as a
specification. Overhaul fill is a separate operation.

Demonstrate safe clarification by omitting transmission or filter context. Demonstrate refusal by asking for an unavailable vehicle or wheel-fastener torque without a reviewed installation source.

## Wheel demo limitation

Suspension-height and camber data are not evidence for a wheel-bolt answer. Obtain an original tire/wheel installation page with documented rights, confirm vehicle applicability, and review the exact wheel-fastener record. Old Qdrant text alone is insufficient for verification.

## Vapi and app checks

Run the API with `CARVIS_ENV=local`; these routes answer 404 anywhere else. Use explicit year/make/model and transmission. The Vapi request may include these as JSON
fields, and the native iOS app can include the transmission and operation in the spoken question.

Validate HTTP 200 grounded answers with real sources, 404 vision refusals, Vapi-shaped refusal
results, provider/network error states, and actual audio output. A visual hypothesis must never
select another vehicle or an unconfirmed fastener. The current implementation's glasses route
must be confirmed on the physical phone using [iOS instructions](../ios/README.md);
phone-first audio is a separate future product milestone.

Use credentials from server environment only. No user photos, manual exports or credentials belong in Git.
