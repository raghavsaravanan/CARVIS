## Summary

<!-- What changed and why? -->

## Related work

- Issue:
- PRD requirement(s), if applicable:

## Scope

<!-- List the files/systems changed and anything deliberately excluded. -->

Risk class (`docs/development-workflow.md`, "Risk classes"): <!-- A, B or C and the reason; not below the floor scripts/review-scope.sh reports (A = T4, B = T3) -->

Design (at most one page): <!-- what it does; each invariant and the test that proves it; what is left out -->

## Verification

- [ ] Relevant automated tests passed
- [ ] Failure paths were exercised
- [ ] Simulator, physical-device, live-provider, and production checks are labeled separately

Commands and results:

```text

```

## Evidence

<!-- Screenshots, recordings, hardware observations, or N/A with a reason. -->

## Review record

<!-- The task record (docs/development-workflow.md, "Records and tokens"). -->

- Base SHA and reviewed candidate SHA:
- Review (class A and B: reviewer, model, verdict, blocking findings fixed with their tests):
- Mutation checks (guard disabled → failing test):
- Deferred nonblocking findings:

## Risk review

- Security/privacy implications:
- Database or migration implications:
- Provider/API contract changes:
- Secrets or local-data handling:

## Rollback

<!-- How can this change be disabled or reverted safely? -->

## Completion checklist

- [ ] Existing iPhone/Vapi/FastAPI/Qdrant behavior is preserved or intentionally migrated
- [ ] Vehicle applicability and evidence/refusal boundaries remain intact
- [ ] No credentials, manuals, local databases, captures, or customer data were committed
- [ ] Documentation and API contracts were updated where required
- [ ] No production service, provider configuration, Qdrant alias, or database was mutated without approval
