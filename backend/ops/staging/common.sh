# Shared by the staging operations scripts (M2 B10). POSIX sh; sourced, not run.
#
# The TLS rule of the API (db.conninfo, docs/backend/configuration.md) for these scripts: outside CARVIS_ENV=local a
# database address must be a postgresql:// URL whose query names sslmode exactly once, as verify-full, written so that
# libpq reads it exactly as this check does. So the server's certificate and host name are checked. No address is ever
# printed.

fail() {
  echo "$*" >&2
  exit 1
}

require_setting() {  # name value
  [ -n "$2" ] || fail "$1 is not set."
}

require_verified_tls() {  # name value
  [ "${CARVIS_ENV:-production}" = local ] && return 0
  # Only a postgresql:// URL whose query libpq reads exactly as written: no percent-encoding, space or fragment there
  # (libpq decodes names and lets a later duplicate win), no service (which brings its own settings), and sslmode once,
  # as verify-full. The key=value form is refused: it allows spaces around "=".
  case "$2" in
    postgresql://*\?*|postgres://*\?*) ;;
    *) fail "$1 must be a postgresql:// URL with sslmode=verify-full outside local." ;;
  esac
  query=${2#*\?}
  case "$query" in
    *%*|*" "*|*"	"*|*#*|*\?*) fail "$1 breaks the TLS rule (sslmode=verify-full): write its parameters plainly, without %, space, # or a second ?." ;;
  esac
  modes=0
  old_ifs=$IFS
  IFS='&'
  for parameter in $query; do
    case "$parameter" in
      sslmode=verify-full) modes=$((modes + 1)) ;;
      sslmode=*) fail "$1 must use sslmode=verify-full outside local." ;;
      service=*) fail "$1 breaks the TLS rule (sslmode=verify-full): it must not name a service." ;;
    esac
  done
  IFS=$old_ifs
  [ "$modes" = 1 ] || fail "$1 must name sslmode=verify-full exactly once."
  unset PGSERVICE PGSERVICEFILE PGSSLMODE
  export PGGSSENCMODE=disable
}

carvis_psql() {  # url, then psql arguments
  url=$1
  shift
  psql --no-psqlrc --no-password --quiet --tuples-only --no-align -v ON_ERROR_STOP=1 --dbname="$url" "$@"
}
