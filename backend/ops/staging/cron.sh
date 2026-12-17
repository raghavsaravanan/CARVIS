#!/bin/sh
# The one staging cron job (M2 B10), every hour: the retention alert each time, the backup at BACKUP_HOUR_UTC (default
# 09). Exits 1 if either failed, so Render sends its failure e-mail; one failure never skips the other step.
set -u
here=$(cd "$(dirname "$0")" && pwd)
status=0
sh "$here/retention-check.sh" || status=1
if [ "${CARVIS_CRON_HOUR:-$(date -u +%H)}" = "${BACKUP_HOUR_UTC:-09}" ]; then
  sh "$here/backup.sh" || status=1
fi
exit "$status"
