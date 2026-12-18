#!/bin/sh
# Restore a decrypted nightly dump into a new, empty database (M2 B10; runbook docs/backend/staging-runbook.md).
#
#   RESTORE_DATABASE_URL=... sh restore.sh carvis-YYYYMMDDTHHMMSSZ.dump
#
# RESTORE_DATABASE_URL is the migration login of the new database (on Supabase its postgres login, which is not a
# superuser), sslmode=verify-full outside CARVIS_ENV=local. First run `alembic upgrade <revision>` there, with the
# revision of the dump: the migrations make the roles, tables, policies and grants, and this script loads only rows.
#
# One transaction, as carvis_owner: suspend user triggers, forced row security and foreign-key timing; load every row;
# check every table's count against the dump; set the transaction stamps (xid8) to 0; put everything back and check
# that it is exactly as before. Any failure rolls back all of it. No superuser right is needed.
set -eu
umask 077
here=$(cd "$(dirname "$0")" && pwd)
. "$here/common.sh"
[ $# -eq 1 ] || fail "usage: restore.sh DUMP_FILE"
dump=$1
[ -f "$dump" ] || fail "restore refused: $dump is not a file."
url=${RESTORE_DATABASE_URL:-}
require_setting RESTORE_DATABASE_URL "$url"
require_verified_tls RESTORE_DATABASE_URL "$url"

work=$(mktemp -d "${TMPDIR:-/tmp}/carvis-restore.XXXXXX")
trap 'rm -rf "$work"' EXIT
trap 'exit 1' INT TERM HUP

# The revisions must match: the rows fit only the schema they were dumped from.
pg_restore --data-only --schema=carvis_migrations --table=alembic_version --file="$work/version.sql" "$dump" \
  || fail "restore refused: the dump cannot be read."
want=$(awk '/^COPY /{on=1; next} /^\\\.$/{on=0} on' "$work/version.sql")
have=$(carvis_psql "$url" --command='SELECT version_num FROM carvis_migrations.alembic_version') \
  || fail "restore refused: the database has no migration version; run the migrations first."
[ -n "$want" ] || fail "restore refused: the dump has no migration version."
[ "$want" = "$have" ] || fail "restore refused: the dump is at $want, the database at $have. Migrate it to $want first."

# The whole load is written out first, so a dump that fails halfway never reaches the database.
pg_restore --data-only --schema=carvis --file="$work/data.sql" "$dump" || fail "restore refused: the dump cannot be read."
expected=$(awk '
  /^COPY carvis\./ { name = $2; sub(/^carvis\./, "", name); rows[name] = 0; on = 1; next }
  /^\\\.$/ { on = 0; next }
  on { rows[name]++ }
  END { printf "{"; sep = ""; for (n in rows) { printf "%s\"%s\": %d", sep, n, rows[n]; sep = ", " } printf "}" }
' "$work/data.sql")

set -- --single-transaction -v expected="$expected"
if [ -n "${CARVIS_TEST_FAIL_AT:-}" ] && [ "${CARVIS_ENV:-}" = local ]; then
  set -- "$@" -v fail_at="$CARVIS_TEST_FAIL_AT"
fi
carvis_psql "$url" "$@" --file="$here/restore-begin.sql" --file="$work/data.sql" --file="$here/restore-end.sql" \
  > /dev/null || fail "restore failed: nothing was changed."
echo "restored at revision $want; rows per table:"
printf '%s\n' "$expected" | tr -d '{}"' | tr ',' '\n' | sed 's/^ *//' | sort
