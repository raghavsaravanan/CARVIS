#!/bin/sh
# The retention alert (M2 B10): exits 1, which makes Render send its failure e-mail, when the API has not completed a
# purge pass in the last three hours, or when the database cannot be read. Needs BACKUP_DATABASE_URL (the read-only
# backup login, which bypasses row security) and, for a local test only, CARVIS_ENV=local.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
. "$here/common.sh"
url=${BACKUP_DATABASE_URL:-}
require_setting BACKUP_DATABASE_URL "$url"
require_verified_tls BACKUP_DATABASE_URL "$url"
if ! result=$(carvis_psql "$url" --file="$here/retention-check.sql"); then
  fail "retention alert: the check could not read the database."
fi
[ "$result" = ok ] || fail "retention alert: no complete retention pass in the last 3 hours."
echo "retention ok"
