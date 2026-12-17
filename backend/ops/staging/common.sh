# Shared by the staging operations scripts (M2 B10). POSIX sh; sourced, not run.
#
# The TLS rule of the API (db.conninfo, docs/backend/configuration.md) for these scripts: outside CARVIS_ENV=local a
# database address must name sslmode exactly once, as verify-full, so the server's certificate and host name are
# checked. No address is ever printed.

fail() {
  echo "$*" >&2
  exit 1
}

require_setting() {  # name value
  [ -n "$2" ] || fail "$1 is not set."
}

require_verified_tls() {  # name value
  [ "${CARVIS_ENV:-production}" = local ] && return 0
  count=$(printf '%s' "$2" | grep -o 'sslmode=' | wc -l | tr -d ' ')
  case "$2" in
    *sslmode=verify-full|*sslmode=verify-full\&*|*"sslmode=verify-full "*) ;;
    *) fail "$1 must use sslmode=verify-full outside local." ;;
  esac
  [ "$count" = 1 ] || fail "$1 must name sslmode exactly once."
  export PGGSSENCMODE=disable
}

carvis_psql() {  # url, then psql arguments
  url=$1
  shift
  psql --no-psqlrc --no-password --quiet --tuples-only --no-align -v ON_ERROR_STOP=1 --dbname="$url" "$@"
}
