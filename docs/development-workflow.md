# CARVIS development workflow

CARVIS uses `raghavsaravanan/CARVIS` as its authoritative repository and `main` as its only
permanent integration branch. The original HackUTD repository is a historical upstream reference;
never push CARVIS product work to it or merge upstream changes automatically.

Expected remotes and push behavior:

```text
origin    https://github.com/raghavsaravanan/CARVIS.git
upstream  https://github.com/tejaspalukuri/CARVIS.git (fetch)
upstream  DISABLED (push)
push.default = current
remote.pushDefault = origin
gh default repository = raghavsaravanan/CARVIS
```

Confirm these with `git remote -v`, `git config --get push.default`,
`git config --get remote.pushDefault`, and `gh repo set-default --view`. The push settings are
recommended safety defaults; tooling such as `/carvis-continue` verifies the `origin` URL and pushes
to `origin` explicitly instead of relying on them. `upstream` is fetch/reference-only by policy; do
not push to it. Fetching upstream never authorizes an automatic merge into the personal fork.

Because this checkout is a fork with an `upstream` remote, `gh` resolves a bare `gh pr …` command
to `tejaspalukuri/CARVIS` unless a default repository is set (verified 2026-11-22). Always pass
`--repo raghavsaravanan/CARVIS` to `gh` commands that read or create pull requests, even with the
default set. The local configuration is restored with:

```bash
git remote set-url --push upstream DISABLED
gh repo set-default raghavsaravanan/CARVIS
```

These protect only this machine's Git configuration. The maintainer's GitHub account can still
push to `tejaspalukuri/CARVIS` by URL, so an agent holding that account's credentials is
restrained there by policy, not by permissions.

Read `AGENTS.md` and the scoped instructions under `backend/`, `backend/spacetimedb/`, or `ios/`
before changing files. Product scope comes from [`PRD.md`](PRD.md) and the
[V1 Product Experience Contract](product/v1-product-experience-contract.md); see the
[documentation map](README.md) for precedence and the
[decision-record convention](decisions/README.md).

## Branch and pull-request flow

Use a short-lived branch from the latest approved `origin/main`:

```text
Read issue and requirements
        ↓
Check main, branch, and worktree state
        ↓
Create a short-lived branch from origin/main
        ↓
Implement only the assigned scope
        ↓
Run relevant tests and inspect the diff
        ↓
Commit the candidate locally
        ↓
Review packet (scripts/review-scope.sh) and independent review of that candidate
        ↓
Fix as new commits, rerun checks, renew review
        ↓
Revalidate against origin/main, then push to origin
        ↓
Open a draft PR targeting main; CI
        ↓
Human-approved squash merge
```

Branch prefixes are `feat/`, `fix/`, `refactor/`, `docs/`, `chore/`, and `test/`. Do not create
permanent `develop`, `staging`, backend, frontend, or agent-named branches. A general instruction
to finish work never authorizes merging, deployment, production mutation, or history rewriting.

Normal setup from a clean worktree:

```bash
git fetch origin main
git switch --create feat/<scope> origin/main
git status --short --branch
```

Push the matching branch to the personal fork and open a draft PR:

```bash
git push --set-upstream origin HEAD
gh pr create --draft --repo raghavsaravanan/CARVIS --base main --head "$(git branch --show-current)"
```

GitHub `main` protection requires an up-to-date pull request, resolved conversations, linear
history, and the `Backend and hygiene`, `Swift pure checks`, and `SpacetimeDB typecheck` checks.
Force pushes and branch deletion are disabled. Squash merge is the only merge method enabled. The
solo repository requires no approval count, and administrators retain an emergency bypass
(`enforce_admins` is off), so an administrator credential can still push to `main` directly.
These settings were read from the GitHub API on 2026-11-22.

## Worktrees and agent work

Every task gets a fresh bounded branch in its own worktree. Prepare a new checkout with
`scripts/bootstrap-worktree.sh` before running checks.

The detached `.worktrees/platform` and `.worktrees/ios` checkouts created by earlier versions of
this document are no longer the recommended layout. They stay in place until the owner removes
them; do not start new work in them, and never edit one from another worktree.

Do not assign two agents the same file. Agree on shared API/schema changes before either side
implements against them. Platform work owns authentication, database migrations, backend policy,
tenant isolation, and CARVIS Brain backend. iOS work owns SwiftUI, navigation, application state,
UX states, and integration with approved contracts. Neither side changes the other's product or
data contract independently.

## Agent workflow

Adopted by the owner on 2026-12-16 for M2 and M3. **Quality comes from design and executable checks; review is one
confirming pass, not a negotiation.** Claude is the coordinator and implementer, and a fresh Claude subagent reviews.
Codex reviews only when the owner asks for it. Pick the model by the work: Opus for design and class A, Sonnet for
mechanical work and class B reviews where it suffices; one fresh session per pull request or small group, handing over
through a short `checkpoints/HANDOFF.md`.

### Roles and authority

| Role | Does | Never |
| --- | --- | --- |
| Owner | Merges every pull request; approves architecture decisions, live provider calls, purchases, provisioning, real data, activation and history rewrites; answers reserved decisions in one batch a week | Delegates those approvals |
| Implementer (coordinator) | Designs, builds, tests and opens pull requests for the approved roadmap; commissions each review; fixes blocking findings | Merges, deploys, contacts live providers, or lowers a class without the owner |
| Reviewer | Reviews one pinned candidate once and reports findings | Edits, commits, pushes, or reads the implementer's conclusions first |

Within M2 and M3 the owner's standing authorization covers commit, push to `origin`, opening pull requests for
roadmap work, and marking the next mergeable pull request ready for review (2026-12-12, 2026-12-16, 2026-12-17). It
never covers merging, activation, deployment, or any live, paid or production action. Interrupt the owner only for a
merge-ready pull request, a reserved decision, an external authorization or a genuine blocker.

### Risk classes

The class is set by what a mistake could cause. `scripts/review-scope.sh` still reports a path floor as tiers
T1 to T4; class A is T4, class B is T3, class C is T1 or T2. Choose the higher class when in doubt; only the owner
lowers one.

| | A: answer path | B: data and security | C: everything else |
| --- | --- | --- | --- |
| Covers | Question reading, record lookup, evaluation, the answer compiler, the pin check, evidence tables, evidence tenant isolation | Migrations, auth, roles, tenancy, privacy, retention | APIs without evidence, operator tooling, CI, scripts, docs, fixtures |
| Tests | Unit and real-PostgreSQL tests naming the protocol's acceptance cases; the safety oracle (below) | Real-PostgreSQL tests, isolation and authorization negatives, migration up and down | Success and failure tests |
| Mutation check | Every changed guard of the answer gate | Every changed auth, tenant and limit check | Each new guard |
| Review | One independent pass (Opus) | One independent pass (Sonnet or Opus) | The implementer's own `/carvis-pr-review` |
| Design review | Only for an architecture decision (below) | As A | None |

**Safety oracle (class A).** An independent definition of "may speak" (protocol 13, section 4), written apart from the
product code, runs in CI over thousands of random evidence situations through the real evaluation and compiler. Any
answer that cites an unpublished, contradicted, incomplete, inapplicable or wrong-vehicle record fails the build. The
oracle is reviewed once, when it is written; afterwards it checks every change.

**Release gates keep full rigor.** B7f activation, the real-evidence release gate and live voice validation
additionally need two independent reviewers (one adversarial), the live validation, and the owner's explicit
approval. The owner accepted D-13's remaining risks for isolated Stage S with synthetic evidence only (ADR-0011).

### One loop per package

1. **Design, at most one page, in the pull request body:** what it does; each invariant with the test that proves it;
   what is left out on purpose. A separate design review, one reviewer and one pass before coding, is needed only for
   an **architecture decision**: a new table family or role, a new external dependency, or a change to an accepted
   protocol or ADR.
2. **Build test-first for the invariants.** Run the affected tests locally; CI runs the full suite.
3. **Commit, then one review pass (classes A and B).** The reviewer gets the diff (`scripts/review-scope.sh` exit 0),
   the design note and the contracts it touches, nothing else, and writes at most one page.
   The reviewer runs the integration branch's copy of the packet script, so a candidate cannot weaken its own review,
   and accepts only exit 0 with the last line `REVIEWABLE: <candidate> …`. Never pipe it into `bash`:

   ```bash
   if git cat-file -e origin/main:scripts/review-scope.sh 2>/dev/null; then
     rs="$(mktemp "${TMPDIR:-/tmp}/review-scope.XXXXXX")" \
       && git show origin/main:scripts/review-scope.sh > "${rs}" \
       && bash "${rs}" --tier <Tn> <base> <candidate>
     rc=$?; rm -f "${rs}"
   else   # main has no copy yet (the change that adds it): read scripts/review-scope.sh first
     bash scripts/review-scope.sh --tier <Tn> <base> <candidate>
     rc=$?
   fi
   ```
4. **Fix without a second round.** Each blocking finding is fixed with a regression test (and, for A and B, its
   mutation check); CI confirms. A second review happens only when a fix changes the design, and that is a redesign,
   not a round.
5. **Pull request**, one at a time (owner, 2026-12-18): with green CI and a five-line plain summary. Packages are built in
   parallel, but only one pull request is open for the owner at a time. Just before it opens, it is rebased onto the latest
   `main`, so it always targets `main` and has no conflicts; the next one opens after it merges. No stacked pull requests.
   The repository deletes a merged head branch automatically.

**Stop rule.** A second blocking finding in the same area means the design is too complex: simplify it, rather than
patch it, and say so in the pull request. Stop for the owner only for a decision reserved to the owner, a scope change
beyond the roadmap, or a disagreement about a rule.

### Findings and severity

A finding **blocks only with a failing test or an exact reproduction** (a command and its output, or `path:line` with
a concrete failure scenario), and only when it shows one of:

1. a reachable wrong result, crash, hang, data loss or misclassified outcome;
2. a broken security, privacy, tenancy, evidence-integrity or automotive-safety guarantee, including authority taken
   from caller input, a privilege beyond the role model, exposure of secrets or personal data, or a missing
   fail-closed path;
3. such a defect in code not yet wired that an approved package will activate unchanged;
4. a broken accepted decision, owner decision or acceptance criterion, or a weakened mandatory gate;
5. documentation that claims a security or contract behavior the code does not have.

Everything else is nonblocking: listed in the pull request as deferred, never fixed within the task. Fix a blocking
defect for its whole class (every path implementing the same rule), not only the reported line.

### Records and tokens

- The pull request is the record: base and candidate SHAs, class, the review (reviewer, model, verdict, findings
  fixed and deferred), checks run with their labels (mocked, local, simulator, device, live, production).
- No separate review files, prototypes or long checkpoint notes. Between sessions, `checkpoints/HANDOFF.md` holds the
  state in a few lines. One fresh session per pull request or small group of pull requests.
- Reviewers get a narrow brief. Mechanical work (rebases, doc updates, fixtures, searches) goes to Sonnet subagents,
  which return results, not file dumps.
- Measured per batch: review passes per pull request (target 1), days from finished branch to pull request (at most
  1), CI green on the first push, zero wrong answers in the safety oracle.

### Worker launch profiles (reference)

Restriction classes:

- **Enforced**: the operating system denies the action (Codex's sandbox), or GitHub does (branch
  protection, repository permissions).
- **Mode-based**: the agent's own plan, ask or approval mode. The agent enforces it and a person can
  bypass it with one keypress ("Run Everything", "always allow"); it is not a security boundary.
- **Instruction-only**: `AGENTS.md`, skills and task specs. Agents usually follow them; nothing
  enforces them.

Profiles tested on 2026-11-21 and 2026-11-22 with Orca 1.4.269 and Codex CLI 0.171.0. Launch a
restricted profile with `orca terminal create --worktree <selector> --command "<command>"`, then
`orca orchestration worker-start --task <id> --terminal <handle>`; `worker-start --agent` has no
permission option and inherits the user's own settings for that agent.

| Profile | Command | Filesystem | Network and GitHub | Orca reporting | Use |
| --- | --- | --- | --- | --- | --- |
| Codex isolated | `codex --cd <scratch> --sandbox workspace-write --ask-for-approval never -c 'projects."<scratch>".trust_level="trusted"'` | Enforced: writes only to `<scratch>` and temporary directories; reads anywhere | Enforced: no network, so no GitHub API, push or DNS | None: the Orca CLI is blocked. The worker writes its report in `<scratch>` and ends its turn; Orca escalates "stopped without reporting" with the last output line. The coordinator reads the report, then settles with `orca orchestration worker-abandon --dispatch <id>` and `task-update --status completed --result "<summary>"` (`worker-stop` reports `stop_unknown` for these terminals). Tested 2026-11-22 | Cross-model review of T3 and T4; can run `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider` read-only |
| Codex connected | the isolated command plus `-c sandbox_workspace_write.network_access=true` | Enforced, as above | **Not restricted**: the user's GitHub credentials in the keyring work (`gh api`, authenticated `git push --dry-run` both succeeded); clearing `GH_*` variables is bypassed by `env -u` | `worker_done` works | T1 and T2 review, and any task whose worker must report through Orca |
| Codex read-only | `--sandbox read-only` | Enforced, no writes at all | No network | Blocked, and no scratch to write a report | Do not use |
| Claude worker | `orca orchestration worker-start --agent claude` | Inherits the user's Claude settings, which may bypass permission prompts | Inherits | Works | Implementer; restrictions are instruction-only. A restricted Claude profile is untested |
| Cursor | `cursor-agent --mode plan --trust` | Mode-based: no edit tool, but approved shell commands can write | Mode-based | Needs a person to approve each `orca` call | Supervised only |
| Antigravity | `agy --mode plan` | Mode-based, as Cursor | Mode-based | Needs approvals; Orca cannot read its transcript, so a missing `worker_done` loses the report | Supervised only; the workspace-trust prompt has no command-line override |

Never answer another agent's approval prompt, choose "Run Everything", or persist an
"always allow" rule on the owner's behalf. Briefs for approval-gated agents must not set targets
that need extra commands to check (a word count caused an approval loop).

Known residual risks, as of 2026-11-22: the maintainer's GitHub account can push to
`tejaspalukuri/CARVIS` by URL; `main` protection does not apply to administrators; any agent
running as the user with network access can use the user's GitHub credentials. Treat these as
procedural controls until the owner changes them.

### Concurrency and recovery

- Work in parallel worktrees, one package each, with disjoint files. One pull request open at a time (step 5 of "One loop per
  package"); the coordinator keeps the queue.
- A lost worker: confirm it stopped before anyone touches its worktree. Partial work stays on its branch; nothing is
  reset, stashed or deleted to recover.

## Required checks

Run the narrowest relevant checks first. In a fresh checkout, run `scripts/bootstrap-worktree.sh`
first; `--check` validates without installing. `scripts/verify.sh` is the complete local baseline
and includes the iOS Simulator build when full Xcode is selected. It does not run the
runtime-lockfile check, which needs PyPI access; run `scripts/check-runtime-lock.sh` when
dependencies change. GitHub CI runs these checks without provider credentials or production access:

- an isolated runtime-lockfile install and import check (`scripts/check-runtime-lock.sh`);
- backend tests and compilation;
- repository hygiene and secret-path checks;
- the review-packet tests (`scripts/tests/review-scope-test.sh`);
- pure Swift tests;
- SpacetimeDB TypeScript type checking;
- the workflow-script tests (`scripts/tests/check-disk-space-test.sh`, `scripts/tests/ci-scripts-test.sh`,
  `scripts/tests/ci-workflow-test.py`);
- documentation links and stale paths (`scripts/check-docs.sh`);
- the manager web dashboard's pure modules (`node --test web/tests/*.test.mjs`, in Hygiene, on the runner's Node).

**CI structure.**

- **Jobs:**
  - `Plan` sorts the changed paths into categories (`scripts/ci-plan.py`).
  - `Hygiene` always runs.
  - The backend tests run as a unit job without PostgreSQL, plus twelve database shards, each on its own PostgreSQL
    service: `Backend tests (unit)` and `Backend tests (db-1)` to `(db-12)`.
  - The database shards run PostgreSQL 17, matching Supabase staging and production, with the PostgreSQL 17 client
    installed from the PGDG apt repository (signing key pinned by sha256 and fingerprint).
  - The rest are `Runtime lockfile`, `Swift tests` and `SpacetimeDB module typecheck`.
- **Required checks:** `Backend and hygiene`, `Swift pure checks` and `SpacetimeDB typecheck` are gate jobs that
  always run (`scripts/ci-gate.py`). A gate passes only when every job it needs succeeded, or was skipped while the
  plan reported that its category did not change. A failure, a cancellation, a missing job or a failed plan fails the
  gate. GitHub counts a skipped job as passing, so required names never belong to work jobs.
- **Full runs:** everything runs on `main`, on the weekly schedule, on manual dispatch, and for any change to
  `.github/`, the CI scripts or this document. Anything that cannot be classified also runs everything.
- **Docs-only pull requests:** only `README.md` and `docs/**.md` count as documentation. Such pull requests run only
  the plan, hygiene (which includes the documentation checks) and the gates. Their review tier is unchanged.
- **Shards:** every collected test must belong to exactly one shard (`ci-plan.py partition`), and no shard may skip
  a test (`ci-plan.py junit`). A real-PostgreSQL test file names its shard in its first line, `# ci-shard: db-N`
  (pick the shortest shard of the latest CI run); `scripts/ci-plan.py` lists no files. `partition` fails on a
  database file without that header. Left out anyway, the file runs in the unit job, which requires PostgreSQL but
  has none, so it fails.

Changes to the workflow scripts also need their manual, network-using tests:
`scripts/tests/bootstrap-worktree-test.sh` (package registries) and
`scripts/tests/preflight-test.sh` (GitHub, read-only).

Full Xcode builds, signing, TestFlight, physical iPhone audio, Meta hardware, and live-provider
checks remain explicit local/release validations. Never describe mocks or simulator results as
physical-device or live-provider evidence.

### Local run hygiene

Long local runs (the full baseline, real-database suites, mutation runs, Docker containers) can
fail in ways that corrupt work in progress, so they follow these rules:

- **Disk-space preflight.** Run `scripts/check-disk-space.sh` before substantial local testing;
  `scripts/verify.sh` runs it first. It is read-only. It exits 1 below the minimum (10 GiB by
  default; `--min-gib N` or `CARVIS_MIN_FREE_GIB` changes it) and 2 on a usage error. Below the
  minimum, stop and ask the owner to free space. Never prune Docker images, volumes, caches or any
  other data automatically: deleting anything outside the task's own temporary files is the owner's
  decision.
- **Persistent logs.** Mutation backups and long logs go to a checkpoint folder outside the repository,
  not to a temporary or session scratch directory that a restart or cleanup can remove.
- **Mutation backup and restore.** Before mutating a file, copy it to the checkpoint and record its
  hash. After each mutation, restore the original and verify the restored file's hash against the
  recorded one before the next mutation; a mismatch stops the run. At the end, compare `git status`
  and `git diff` with their state before the run.
- **Recovery after an interrupted run.** If a run stops partway (crash, full disk, lost session),
  do not stash, reset, check out or re-run anything first. Compare every mutated file against its
  backup and hash, restore from the backup any file that differs, confirm `git diff` matches the
  pre-run state, and record the incident in the pull request. Restart stopped services, such as
  a scratch database container, only after the worktree is verified.

## AI completion checklist

- [ ] Read the issue, PRD requirement, root instructions, and applicable scoped instructions.
- [ ] Confirm repository, branch, remotes, tracking branch, worktree, and pre-existing changes.
- [ ] Keep the task bounded; do not mix cleanup with product work.
- [ ] Preserve Vapi/FastAPI/Qdrant verification, optional Meta adapters, and SpacetimeDB boundaries.
- [ ] Do not trust caller-supplied identity, tenant, shop, vehicle, or session authority.
- [ ] Keep credentials, local databases, manuals, captures, transcripts, and customer data out of Git.
- [ ] Run relevant success, refusal, isolation, cancellation, and recovery tests.
- [ ] Check free disk space before long local runs; keep logs and mutation backups in the checkpoint.
- [ ] State the risk class (A, B or C) and meet its tests, mutation check and review.
- [ ] Class A: the acceptance cases are named in tests and the safety oracle passes.
- [ ] Commit the candidate; review classes A and B once, with `scripts/review-scope.sh` exiting 0.
- [ ] Fix blocking findings (failing test or reproduction) for their class; list deferred ones.
- [ ] Inspect the complete diff and list all unavailable validation.
- [ ] Open the PR with green CI; never merge or deploy.

`CODEOWNERS` is intentionally omitted while there is one confirmed maintainer. Revisit it when a
second maintainer has accepted ownership; do not create a required self-review loop for a solo
repository.
