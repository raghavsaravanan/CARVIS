#!/usr/bin/env bash
# Tests for scripts/ci-plan.py (categories, shards, junit) and scripts/ci-gate.py (gate decisions). Standard library
# only; runs in CI's Hygiene job and in scripts/verify.sh. Git cases use a throwaway repository in a temp directory.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
PYTHON="${PYTHON:-python3}"
exec "$PYTHON" - "$root" <<'PY'
import importlib.util, json, os, subprocess, sys, tempfile
from pathlib import Path

root = Path(sys.argv[1])
def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), root / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module
plan, gate = load("ci-plan"), load("ci-gate")
passed = failed = 0
def check(label, condition):
    global passed, failed
    if condition: passed += 1
    else:
        failed += 1; print(f"FAIL: {label}")

ALL = {k: True for k in plan.CATEGORIES}
pr = lambda paths: plan.categorize("pull_request", paths)
# full events and fail-closed inputs
for event in ("push", "schedule", "workflow_dispatch"):
    check(f"{event} is full", plan.categorize(event, ["docs/x.md"]) == ALL)
check("no diff is full", pr(None) == ALL)
check("empty diff is full", pr([]) == ALL)
for path in (".github/workflows/ci.yml", "scripts/ci-plan.py", "scripts/ci-gate.py", "scripts/ci-helper.py",
             "scripts/check-docs.sh",
             "scripts/tests/ci-scripts-test.sh", "scripts/tests/ci-workflow-test.py", "docs/development-workflow.md"):
    check(f"{path} forces full", pr([path]) == ALL)
# categories
docs = pr(["docs/architecture/03-data-model.md", "README.md"])
check("docs-only runs nothing", not any(docs.values()))
for path in ("AGENTS.md", "CLAUDE.md", ".claude/skills/x/SKILL.md", "backend/tests/fixtures/openapi-v1.json",
             "backend/README.md", "ios/README.md", "docs/x.txt", "unknown-file"):
    out = pr([path])
    check(f"{path} is not docs", any(out.values()))
check("unknown path is backend", pr(["unknown-file"])["backend"])
check("backend change runs lockfile", pr(["backend/main.py"])["lockfile"] and pr(["backend/main.py"])["backend"])
ios = pr(["ios/Carvis/x.swift"])
check("ios-only", ios["ios"] and not ios["backend"] and not ios["lockfile"])
check("backend/README.md is backend", pr(["backend/README.md"])["backend"])
stdb = pr(["backend/spacetimedb/module/src/index.ts"])
check("spacetimedb-only", stdb["spacetimedb"] and not stdb["backend"])
deps = pr(["backend/requirements.txt"])
check("deps runs lockfile and backend", deps["deps"] and deps["lockfile"] and deps["backend"])
mixed = pr(["docs/x.md", "ios/a.swift", "backend/db/catalog.py"])
check("mixed", mixed["ios"] and mixed["backend"] and not mixed["full"])
# git paths: rename, non-ASCII, control characters, git failure
with tempfile.TemporaryDirectory() as d:
    g = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)
    g("init", "-q"); g("config", "user.email", "t@example.test"); g("config", "user.name", "t")
    (Path(d) / "backend").mkdir(); (Path(d) / "backend" / "m.py").write_text("x = 1\n")
    (Path(d) / "ios").mkdir(); g("add", "-A"); g("commit", "-qm", "a")
    base = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (Path(d) / "docs").mkdir(); g("mv", "backend/m.py", "docs/m.md"); (Path(d) / "ios" / "é.swift").write_text("")
    g("add", "-A"); g("commit", "-qm", "b")
    head = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    plan.ROOT = Path(d)
    paths = plan.changed_paths(base, head)
    check("rename lists both sides", paths is not None and "backend/m.py" in paths and "docs/m.md" in paths)
    check("non-ASCII ios path unquoted", paths is not None and "ios/é.swift" in paths)
    out = pr(paths)
    check("rename out of backend runs backend", out["backend"])
    check("non-ASCII ios path runs swift", out["ios"])
    (Path(d) / "docs" / "a\nb.md").write_text(""); g("add", "-A"); g("commit", "-qm", "c")
    head2 = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    check("control character forces full", plan.changed_paths(head, head2) is None)
    check("git failure forces full", plan.changed_paths("0" * 40, head) is None)
    plan.ROOT = root
# shard headers, on a synthetic test directory (each file names its shard in its first line)
def headers(files):
    d = Path(tempfile.mkdtemp()); tests = d / plan.TESTS; tests.mkdir(parents=True)
    base = {f"test_s{n}.py": f"# ci-shard: {shard}\nimport x\n" for n, shard in enumerate(plan.DB_SHARDS)}
    for name, text in {**base, **files}.items():
        (tests / name).write_text(text) if text is not None else None
    return d, plan.read_shards(tests)
d, (shards, problems) = headers({"test_unit.py": "def test(): pass\n",
                                  "test_extra.py": "# ci-shard: db-3\ndef test(admin_url): pass\n",
                                  "test_plain_header.py": "# ci-shard: db-12\ndef test(): pass\n"})
check("valid headers have no problems", problems == [])
check("headers map files to shards", shards["db-3"] == ["test_extra.py", "test_s2.py"]
      and shards["db-12"] == ["test_plain_header.py", "test_s11.py"])
saved_root = plan.ROOT; plan.ROOT = d
check("unit takes exactly the files without a header",
      plan.shard_args("unit") == [f"{plan.TESTS}/test_unit.py"])
check("a shard lists its files", plan.shard_args("db-3") == [f"{plan.TESTS}/test_extra.py", f"{plan.TESTS}/test_s2.py"])
plan.ROOT = saved_root
bad = {
    "a database file without a header": {"test_db.py": "def test(admin_url): pass\n"},
    "a file naming the URL without a header": {"test_db.py": "import os\nos.getenv('CARVIS_TEST_POSTGRES_URL')\n"},
    "a file naming the require switch without a header": {"test_db.py": "x = 'CARVIS_REQUIRE_POSTGRES'\n"},
    "a header on the second line": {"test_db.py": '"""doc"""\n# ci-shard: db-1\ndef test(admin_url): pass\n'},
    "two headers": {"test_db.py": "# ci-shard: db-1\n# ci-shard: db-2\n"},
    "a malformed header": {"test_db.py": "# ci-shard:db-1\n"},
    "a header with trailing text": {"test_db.py": "# ci-shard: db-1 db-2\n"},
    "an unknown shard": {"test_db.py": "# ci-shard: db-99\n"},
    "the unit shard named in a header": {"test_db.py": "# ci-shard: unit\n"},
    "an empty shard": {"test_s0.py": None},
}
for label, files in bad.items():
    d, (_, problems) = headers(files)
    check(f"headers refuse {label}", problems != [])
    plan.ROOT = d
    try:
        plan.shard_args("unit"); refused = False
    except SystemExit:
        refused = True
    plan.ROOT = saved_root
    check(f"shard refuses to run with {label}", refused)
# the real suite
shards, problems = plan.read_shards()
check("real headers have no problems", problems == [])
listed = [n for names in shards.values() for n in names]
check("unit excludes db files", not set(plan.shard_args("unit")) & {f"{plan.TESTS}/{n}" for n in listed})
# partition (needs pytest: runs in verify.sh; the CI unit job runs the real check itself)
try:
    import pytest as _pytest  # noqa: F401
    have_pytest = True
except ImportError:
    have_pytest = False
if have_pytest:
    check("partition OK on the real suite", plan.partition() == [])
    saved_read, saved_collect = plan.read_shards, plan.collect
    plan.read_shards = lambda tests=None: ({}, ["test_x.py: a real-PostgreSQL test file needs a header"])
    check("partition reports header problems", plan.partition() != [])
    plan.read_shards = saved_read
    def dropping(args, real=saved_collect):
        nodes = real(args)
        if args != plan.shard_args("db-1"):
            return nodes
        # Drop one instance of a parametrized function, so only the per-function count can reveal the loss.
        functions = [n.split("[", 1)[0] for n in nodes]
        index = next(i for i, f in enumerate(functions) if "[" in nodes[i] and functions.count(f) > 1)
        return nodes[:index] + nodes[index + 1:]
    plan.collect = dropping
    check("partition refuses a shard that loses a test", plan.partition() != [])
    plan.collect = saved_collect
else:
    print("partition tests skipped: pytest is not installed here (the CI unit job runs the check)")
# junit
with tempfile.TemporaryDirectory() as d:
    def junit(body, tests):
        path = Path(d) / "j.xml"
        path.write_text(f'<testsuites><testsuite tests="{tests}">{body}</testsuite></testsuites>'); return str(path)
    check("junit ok", plan.junit_problems(junit('<testcase classname="a" name="b"/>', 1)) == [])
    check("junit zero tests", plan.junit_problems(junit("", 0)))
    for kind in ("skipped", "error", "failure"):
        check(f"junit {kind}", plan.junit_problems(junit(f'<testcase classname="a" name="b"><{kind}/></testcase>', 1)))
    check("junit unreadable", plan.junit_problems(str(Path(d) / "missing.xml")))
# gate decisions
outputs = lambda **kw: {k: ("true" if kw.get(k, False) else "false") for k in plan.CATEGORIES}
def needs(gate_name, results, out):
    n = {"plan": {"result": "success", "outputs": out}}
    n.update({job: {"result": results.get(job, "success"), "outputs": {}} for job in gate.GATES[gate_name]})
    return n
check("all success passes", gate.decide("backend", needs("backend", {}, outputs(backend=True, lockfile=True))) == [])
# Every bad result, for every job of every gate (a job left out of a gate's map would pass these unnoticed).
every = {k: "true" for k in plan.CATEGORIES}
for gate_name, jobs in gate.GATES.items():
    for job in jobs:
        for result in ("failure", "cancelled", "neutral", "", None):
            n = needs(gate_name, {}, every)
            if result is None:
                n.pop(job)
            else:
                n[job]["result"] = result
            check(f"{gate_name}/{job} {result!r} fails", gate.decide(gate_name, n) != [])
        n = needs(gate_name, {job: "skipped"}, every)
        check(f"{gate_name}/{job} skipped while its category is true fails", gate.decide(gate_name, n) != [])
for result in ("failure", "cancelled", "neutral", ""):
    check(f"unit {result!r} fails", gate.decide("backend", needs("backend", {"unit": result}, outputs(backend=True))))
docs_only = {j: "skipped" for j in ("lockfile", "unit", *plan.DB_SHARDS)}
check("the backend gate needs every shard", set(plan.DB_SHARDS) <= set(gate.GATES["backend"]))
check("docs-only skips pass", gate.decide("backend", needs("backend", docs_only, outputs())) == [])
check("skip with category true fails", gate.decide("backend", needs("backend", docs_only, outputs(backend=True))))
check("skip under full fails", gate.decide("backend", needs("backend", docs_only, {**outputs(), "full": "true"})))
check("skip with missing category output fails", gate.decide("backend", needs("backend", docs_only, {"full": "false"})))
check("hygiene skipped fails", gate.decide("backend", needs("backend", {"hygiene": "skipped"}, outputs())))
missing = needs("backend", {}, outputs(backend=True)); missing.pop("db-3")
check("missing job fails", gate.decide("backend", missing))
for result in ("failure", "cancelled", "skipped"):
    n = needs("backend", {}, outputs(backend=True)); n["plan"]["result"] = result
    check(f"plan {result} fails", gate.decide("backend", n))
check("no plan fails", gate.decide("swift", {"swift": {"result": "skipped"}}))
check("swift skipped when no ios passes", gate.decide("swift", needs("swift", {"swift": "skipped"}, outputs())) == [])
check("swift skipped with ios fails", gate.decide("swift", needs("swift", {"swift": "skipped"}, outputs(ios=True))))
check("spacetimedb failure fails", gate.decide("spacetimedb", needs("spacetimedb", {"spacetimedb": "failure"}, outputs())))
check("unknown gate fails", gate.decide("other", needs("swift", {}, outputs())))
cli = subprocess.run([sys.executable, str(root / "scripts" / "ci-gate.py"), "backend", "not json"], capture_output=True)
check("gate CLI invalid JSON fails", cli.returncode == 1)
cli = subprocess.run([sys.executable, str(root / "scripts" / "ci-gate.py"), "backend",
                      json.dumps(needs("backend", {}, outputs(backend=True)))], capture_output=True)
check("gate CLI pass exits 0", cli.returncode == 0)
print(f"ci-scripts tests: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
PY
