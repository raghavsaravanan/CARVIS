#!/bin/sh
# Nightly encrypted dump of the CARVIS schemas (M2 B10; ADR-0008, D-5). The plain dump exists only in a private
# temporary directory, which is removed on every exit; only the age-encrypted file leaves the machine.
#
#   BACKUP_DATABASE_URL  the read-only backup login (pg_read_all_data, BYPASSRLS), sslmode=verify-full
#   AGE_RECIPIENT        the public line of the owner's age key; the private key never reaches this machine
#   BACKUP_TARGET        an rclone destination, for example r2:carvis-staging-backups (RCLONE_CONFIG_R2_* set)
set -eu
umask 077
here=$(cd "$(dirname "$0")" && pwd)
. "$here/common.sh"
url=${BACKUP_DATABASE_URL:-}
require_setting BACKUP_DATABASE_URL "$url"
require_setting AGE_RECIPIENT "${AGE_RECIPIENT:-}"
require_setting BACKUP_TARGET "${BACKUP_TARGET:-}"
require_verified_tls BACKUP_DATABASE_URL "$url"

work=$(mktemp -d "${TMPDIR:-/tmp}/carvis-backup.XXXXXX")
trap 'rm -rf "$work"' EXIT
trap 'exit 1' INT TERM HUP
name="carvis-$(date -u +%Y%m%dT%H%M%SZ).dump"

pg_dump --dbname="$url" --no-password --format=custom --schema=carvis --schema=carvis_migrations \
  --file="$work/$name" || fail "backup failed: pg_dump"
pg_restore --list "$work/$name" > "$work/list" || fail "backup failed: the dump cannot be read"
grep -q ' TABLE DATA carvis_migrations alembic_version ' "$work/list" \
  || fail "backup failed: the dump has no migration version"
grep -q ' TABLE DATA carvis users ' "$work/list" || fail "backup failed: the dump has no CARVIS tables"
age --encrypt --recipient "$AGE_RECIPIENT" --output "$work/$name.age" "$work/$name" || fail "backup failed: age"
rm -f "$work/$name"
rclone copyto --s3-no-check-bucket "$work/$name.age" "$BACKUP_TARGET/$name.age" || fail "backup failed: upload"
echo "backup stored: $name.age"
