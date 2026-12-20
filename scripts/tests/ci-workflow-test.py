#!/usr/bin/env python3
"""Structural test of .github/workflows/ci.yml (CI packages 2+3): the wiring that makes the gates fail closed.

Run in CI's unit job (PyYAML is in the dev lockfile) and by scripts/verify.sh. Exit 1 on any violation.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The database shards come from scripts/ci-plan.py; the workflow and ci-gate.py must have exactly these.
DB_SHARDS = list(load("ci-plan").DB_SHARDS)
REQUIRED = {"gate-backend": ("Backend and hygiene", ["plan", "hygiene", "lockfile", "unit", *DB_SHARDS]),
            "gate-swift": ("Swift pure checks", ["plan", "swift"]),
            "gate-spacetimedb": ("SpacetimeDB typecheck", ["plan", "spacetimedb"])}
CONDITIONS = {"lockfile": "needs.plan.outputs.lockfile == 'true'", "unit": "needs.plan.outputs.backend == 'true'",
              **{shard: "needs.plan.outputs.backend == 'true'" for shard in DB_SHARDS},
              "swift": "needs.plan.outputs.ios == 'true'",
              "spacetimedb": "needs.plan.outputs.spacetimedb == 'true'"}
# CI's database matches Supabase staging and production (PostgreSQL 17), with a pg_dump that can read it.
POSTGRES_IMAGE = "postgres:17@sha256:2c8b5bd9fc09bfde001dd6a6f7cd19294a20be098d555b64c945a1de8a233a49"
CLIENT_STEP = "Install the PostgreSQL 17 client"
CLIENT_NEEDLES = ("0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76  /tmp/pgdg.asc\" | sha256sum -c",
                  "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8", "postgresql-client-17",
                  "/usr/lib/postgresql/17/bin >> \"${GITHUB_PATH}\"", "set -euo pipefail",
                  "test \"${fingerprints}\" = \"B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8\"",
                  "deb [signed-by=/usr/share/keyrings/carvis-pgdg.gpg] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main",
                  "sudo rm -f /etc/apt/sources.list.d/*pgdg*",
                  "[[ \"$(/usr/lib/postgresql/17/bin/pg_dump --version)\" == *\" 17.\"* ]]")


def problems(workflow: dict) -> list[str]:
    found = []
    on = workflow.get(True, workflow.get("on")) or {}  # PyYAML reads the bare key `on` as True
    for trigger in ("pull_request", "push", "schedule", "workflow_dispatch"):
        if trigger not in on:
            found.append(f"trigger {trigger} missing")
    if (on.get("push") or {}).get("branches") != ["main"]:
        found.append("push must be limited to main")
    if "paths" in str(on) or "paths-ignore" in str(on):
        found.append("path filters on triggers leave required checks pending")
    concurrency = workflow.get("concurrency") or {}
    if concurrency.get("cancel-in-progress") != "${{ github.event_name == 'pull_request' }}":
        found.append("cancel-in-progress must apply to pull requests only")
    if concurrency.get("group") != ("ci-${{ github.workflow }}-${{ github.event_name == 'pull_request' "
                                    "&& github.ref || github.run_id }}"):
        found.append("non-pull-request runs need their own concurrency group (run_id), so no full run is replaced")
    jobs = workflow.get("jobs") or {}
    names = [job.get("name") for job in jobs.values()]
    for job_id, (name, needs) in REQUIRED.items():
        job = jobs.get(job_id) or {}
        if job.get("name") != name or names.count(name) != 1:
            found.append(f"{name} must be the name of exactly one job, {job_id}")
        if job.get("if") != "always()":
            found.append(f"{job_id} must run with if: always()")
        if sorted(job.get("needs") or []) != sorted(needs):
            found.append(f"{job_id} needs must be {needs}")
        gate_name = job_id.removeprefix("gate-")
        if not any(f"scripts/ci-gate.py {gate_name}" in (step.get("run") or "") for step in job.get("steps") or []):
            found.append(f"{job_id} must run scripts/ci-gate.py {gate_name}")
    # The gate script's job map must match the workflow: each gate's needs (apart from plan) are exactly its GATES
    # keys, and each skippable job's if: tests exactly the category the gate accepts for its skip.
    ci_gate = load("ci-gate")
    for job_id, (name, needs) in REQUIRED.items():
        gate_name = job_id.removeprefix("gate-")
        declared = set((jobs.get(job_id) or {}).get("needs") or []) - {"plan"}
        if declared != set(ci_gate.GATES.get(gate_name, {})):
            found.append(f"{job_id}: needs {sorted(declared)} differ from ci-gate.py's {sorted(ci_gate.GATES.get(gate_name, {}))}")
        for job, category in ci_gate.GATES.get(gate_name, {}).items():
            condition = (jobs.get(job) or {}).get("if")
            expected = None if category is None else f"needs.plan.outputs.{category} == 'true'"
            if condition != expected:
                found.append(f"{job}: if is {condition!r}, but ci-gate.py skips it on category {category!r}")
    for job_id, condition in CONDITIONS.items():
        if (jobs.get(job_id) or {}).get("if") != condition:
            found.append(f"{job_id} must run if {condition}")
    for job_id in ("plan", "hygiene"):
        if "if" in (jobs.get(job_id) or {}):
            found.append(f"{job_id} must always run")
    for job_id, job in jobs.items():
        for step in job.get("steps") or []:
            if "|" in (step.get("run") or "") and step.get("shell") != "bash":
                # GitHub's default Linux shell is `bash -e` without pipefail; `shell: bash` adds -o pipefail.
                found.append(f"{job_id}: a step with a pipe must set shell: bash (pipefail)")
    unit = jobs.get("unit") or {}
    if "services" in unit:
        found.append("unit must have no database service")
    unit_runs = " ".join(step.get("run") or "" for step in unit.get("steps") or [])
    for needle in ("ci-plan.py partition", "ci-workflow-test.py", "ci-plan.py shard unit", "ci-plan.py junit"):
        if needle not in unit_runs:
            found.append(f"unit must run {needle}")
    if (unit.get("env") or {}).get("CARVIS_REQUIRE_POSTGRES") != "1":
        found.append("unit must set CARVIS_REQUIRE_POSTGRES=1")
    reference = None
    extra = sorted(j for j in jobs if j.startswith("db-") and j not in DB_SHARDS)
    if extra:
        found.append(f"database jobs {extra} are not shards of scripts/ci-plan.py")
    for shard in DB_SHARDS:
        job = jobs.get(shard) or {}
        env = job.get("env") or {}
        if "postgres" not in (job.get("services") or {}):
            found.append(f"{shard} needs its own postgres service")
        elif (job["services"]["postgres"] or {}).get("image") != POSTGRES_IMAGE:
            found.append(f"{shard} postgres service must be {POSTGRES_IMAGE}")
        names = [step.get("name") for step in job.get("steps") or []]
        client = [step for step in job.get("steps") or [] if step.get("name") == CLIENT_STEP]
        tests_at = next((i for i, step in enumerate(job.get("steps") or []) if f"ci-plan.py shard {shard}" in
                         (step.get("run") or "")), None)
        if len(client) != 1 or tests_at is None or names.index(CLIENT_STEP) > tests_at:
            found.append(f"{shard} must install the PostgreSQL 17 client once, before its tests")
        elif not all(needle in (client[0].get("run") or "") for needle in CLIENT_NEEDLES):
            found.append(f"{shard}: the client step must check the PGDG key and put the 17 client first on PATH")
        if env.get("CARVIS_REQUIRE_POSTGRES") != "1" or not env.get("CARVIS_TEST_POSTGRES_URL"):
            found.append(f"{shard} must set CARVIS_REQUIRE_POSTGRES=1 and CARVIS_TEST_POSTGRES_URL")
        steps = [step.get("run") or "" for step in job.get("steps") or []]
        if not any(f"ci-plan.py shard {shard}" in run for run in steps) or not any("ci-plan.py junit" in r for r in steps):
            found.append(f"{shard} must run its shard and the junit check")
        common = [step for step in job.get("steps") or [] if "alembic -c migrations" not in (step.get("run") or "")]
        normalized = [str(step).replace(shard, "db-N") for step in common]
        if reference is None:
            reference = normalized
        elif normalized != reference:
            found.append(f"{shard} steps differ from db-1 apart from the shard name")
    db1 = [step.get("run") or "" for step in (jobs.get("db-1") or {}).get("steps") or []]
    pytest_index = next((i for i, run in enumerate(db1) if "ci-plan.py shard db-1" in run), None)
    trip_index = next((i for i, run in enumerate(db1) if "downgrade base" in run), None)
    if pytest_index is None or trip_index is None or trip_index < pytest_index:
        found.append("db-1 must run the migration round trip after its tests")
    lock = " ".join(step.get("run") or "" for step in (jobs.get("lockfile") or {}).get("steps") or [])
    if "check-runtime-lock.sh" not in lock:
        found.append("lockfile must run scripts/check-runtime-lock.sh")
    hygiene = " ".join(step.get("run") or "" for step in (jobs.get("hygiene") or {}).get("steps") or [])
    for needle in ("check-docs.sh", "review-scope-test.sh", "check-disk-space-test.sh", "ci-scripts-test.sh",
                   "git diff --check", "PRIVATE KEY", "plistlib", "node --test web/tests/"):
        if needle not in hygiene:
            found.append(f"hygiene must run {needle}")
    for job_id, job in jobs.items():
        for step in job.get("steps") or []:
            uses = step.get("uses")
            if uses and "@" in uses and len(uses.split("@", 1)[1]) != 40:
                found.append(f"{job_id}: {uses} must be pinned to a full commit SHA")
    return found


def main() -> int:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    found = problems(workflow)
    print("\n".join(found) if found else "workflow structure OK")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
