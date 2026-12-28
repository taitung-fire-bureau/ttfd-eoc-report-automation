#!/usr/bin/env bash
set -euo pipefail
[[ ${EUID} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
ROOT=/opt/eoc-quick
cd "$ROOT"
umask 077
mkdir -p backups
stamp=$(date -u +%Y%m%dT%H%M%SZ)
archive="$ROOT/backups/state-$stamp.tar.gz"
[[ ! -e "$archive" ]] || exit 1
# Stop only this application so JSON/SQLite and source snapshots form one consistent backup.
docker compose -f compose.yaml stop app
trap 'docker compose -f compose.yaml start app >/dev/null' EXIT
tar -czf "$archive" state runtime.env compose.yaml .env tls
sha256sum "$archive" > "$archive.sha256"
# Verify the stored bytes and archive readability; a separate isolated restore test is still required.
sha256sum -c "$archive.sha256"
tar -tzf "$archive" >/dev/null
echo "BACKUP_CREATED $archive"
