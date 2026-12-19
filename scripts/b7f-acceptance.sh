#!/usr/bin/env bash
# The acceptance runs of the B7f release gate (M2): regression, protocol cases, adversarial questions, the safety oracle at
# scale, and latency under synthetic load. Local only: it starts its own disposable PostgreSQL 16 container on a free
# port, removes it at the end, and contacts no provider and no other database. It activates nothing.
#
# Usage: scripts/b7f-acceptance.sh LOG_DIR [STAGE...]
#   LOG_DIR  an existing, empty directory outside the repository (docs/development-workflow.md, "Local run hygiene").
#   STAGE    regression, cases, adversarial, oracle or latency; all of them by default, in that order.
#
# Settings: CARVIS_PYTHON (default .venv/bin/python), CARVIS_ACCEPTANCE_IMAGE (default the CI image),
# CARVIS_ORACLE_SEEDS (default "1 2 3 4 5") with CARVIS_ORACLE_WORLDS each (default 20000, so 100,000 worlds), and the
# CARVIS_LATENCY_* settings of backend/tests/latency_b7f.py.
#
# Exit 0: every stage passed. Exit 1: a stage failed (see LOG_DIR/summary.txt). Exit 2: usage or setup error.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
usage() { echo "usage: scripts/b7f-acceptance.sh LOG_DIR [regression|cases|adversarial|oracle|latency]..." >&2; exit 2; }
[[ $# -ge 1 ]] || usage
logs="$1"; shift
[[ -d "${logs}" && -z "$(ls -A "${logs}")" ]] || { echo "LOG_DIR must be an existing, empty directory" >&2; exit 2; }
logs="$(cd "${logs}" && pwd)"
case "${logs}/" in "${root}/"*) echo "LOG_DIR must be outside the repository" >&2; exit 2 ;; esac
stages=("$@")
[[ ${#stages[@]} -gt 0 ]] || stages=(regression cases adversarial oracle latency)
for stage in "${stages[@]}"; do
  case "${stage}" in regression|cases|adversarial|oracle|latency) ;; *) usage ;; esac
done

python="${CARVIS_PYTHON:-${root}/.venv/bin/python}"
image="${CARVIS_ACCEPTANCE_IMAGE:-postgres:16@sha256:3950ad7c3148ca2175ef1b6c36c9efbf78957ae8fbe8b3a5d7c35af50500382f}"
[[ -x "${python}" ]] || { echo "no Python at ${python}; set CARVIS_PYTHON" >&2; exit 2; }
command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }
"${root}/scripts/check-disk-space.sh" "${root}" || exit 2

# --- an own PostgreSQL 16, removed on every exit ---------------------------------------------------------------------
name="carvis-b7f-acceptance-$$"
password="$("${python}" -c 'import secrets; print(secrets.token_hex(16))')"
port="$("${python}" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
trap 'docker rm -f "${name}" >/dev/null 2>&1 || true' EXIT
docker run -d --name "${name}" -p "127.0.0.1:${port}:5432" -e POSTGRES_PASSWORD="${password}" "${image}" >/dev/null
for _ in $(seq 60); do
  docker exec "${name}" pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1 && break
  sleep 1
done
docker exec "${name}" pg_isready -U postgres -h 127.0.0.1 >/dev/null || { echo "PostgreSQL did not start" >&2; exit 2; }
export CARVIS_TEST_POSTGRES_URL="postgresql://postgres:${password}@127.0.0.1:${port}/postgres"
export CARVIS_REQUIRE_POSTGRES=1 PYTHONDONTWRITEBYTECODE=1

cd "${root}"
summary="${logs}/summary.txt"
{ echo "commit $(git rev-parse HEAD)"; echo "image ${image}"; echo "started $(date -u +%Y-%m-%dT%H:%M:%SZ)"; } > "${summary}"
failed=0
record() {  # record STAGE STATUS
  echo "$1 $([[ $2 -eq 0 ]] && echo passed || echo "FAILED ($2)")" >> "${summary}"
  [[ $2 -eq 0 ]] || failed=1
}
pytest() { "${python}" -m pytest -q -p no:cacheprovider "$@"; }
brain_files=(test_b7a2_decisions.py test_b7b_loader.py test_b7c_updates.py test_b7d_scope.py test_b7e_answers.py
             test_b7e_answer_path.py test_b7e_safety_oracle.py test_b7e_stage_s.py)

for stage in "${stages[@]}"; do
  rc=0
  case "${stage}" in
    regression)  # every CI shard, each with its JUnit check: nothing skipped, nothing failed
      for shard in unit db-1 db-2 db-3 db-4 db-5 db-6 db-7 db-8 db-9 db-10 db-11; do
        s=0
        # shellcheck disable=SC2046 # the shard's files, one word each
        pytest --junitxml="${logs}/${shard}.xml" $("${python}" scripts/ci-plan.py shard "${shard}") \
          > "${logs}/regression-${shard}.log" 2>&1 || s=$?
        if ! "${python}" scripts/ci-plan.py junit "${logs}/${shard}.xml" >> "${logs}/regression-${shard}.log" 2>&1; then
          [[ ${s} -ne 0 ]] || s=1
        fi
        [[ ${s} -eq 0 ]] || rc=1
        record "regression:${shard}" "${s}"
      done
      continue ;;
    cases)  # protocol 13, section 8: every test named for a case, on real PostgreSQL
      pytest -rA -k "case_" "${brain_files[@]/#/backend/tests/}" > "${logs}/cases.log" 2>&1 || rc=$?
      grep -oE "PASSED [^ ]+::test_case_[0-9a-z_]+" "${logs}/cases.log" | sed -E 's/.*::test_case_([0-9]+[a-z]?)_.*/\1/' \
        | sort -uV > "${logs}/cases-named.txt" || true ;;
    adversarial)
      pytest -s backend/tests/test_b7f_adversarial.py backend/tests/test_b5d_tool_webhook.py -k "adversarial or authority" \
        > "${logs}/adversarial.log" 2>&1 || rc=$? ;;
    oracle)  # case 33 at scale; each seed repeats exactly
      for seed in ${CARVIS_ORACLE_SEEDS:-1 2 3 4 5}; do
        s=0
        CARVIS_ORACLE_SEED="${seed}" CARVIS_ORACLE_WORLDS="${CARVIS_ORACLE_WORLDS:-20000}" \
          pytest backend/tests/test_b7e_safety_oracle.py > "${logs}/oracle-seed-${seed}.log" 2>&1 || s=$?
        [[ ${s} -eq 0 ]] || rc=1
        record "oracle:seed-${seed}" "${s}"
      done
      continue ;;
    latency)
      CARVIS_LATENCY_REPORT="${logs}/latency.json" pytest -s backend/tests/latency_b7f.py > "${logs}/latency.log" 2>&1 \
        || rc=$? ;;
  esac
  record "${stage}" "${rc}"
done
echo "finished $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "${summary}"
cat "${summary}"
exit "${failed}"
