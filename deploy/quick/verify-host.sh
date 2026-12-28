#!/usr/bin/env bash
set -euo pipefail
umask 077
ROOT=/opt/eoc-quick
[[ $EUID -eq 0 ]] || exit 1
cd "$ROOT"
source .env
release=${EOC_IMAGE#eoc-quick:}
[[ $release =~ ^quick-[a-f0-9]{7}-[a-f0-9]{16}$ ]] || exit 1
script="$ROOT/releases/$release/deploy/quick/acceptance.py"
name="eoc-quick-restore-$(date -u +%Y%m%d%H%M%S)"
restore="$ROOT/restore-check/$name"
[[ ! -e "$restore" ]] || exit 1
[[ $(ss -lntH | awk '{print $4}' | grep -c ':3311$' || true) == 0 ]] || { echo 'Restore-test port occupied'; exit 1; }
# Preserve the existing service observation without probing its application.
ss -lntH | awk '{print $4}' | sort > "$ROOT/evidence/listeners-before.txt"
docker compose restart app
docker compose up -d --wait --wait-timeout 120
bash "$ROOT/backup.sh"
docker compose up -d --wait --wait-timeout 120
archive=$(find "$ROOT/backups" -maxdepth 1 -name 'state-*.tar.gz' -printf '%T@ %p\n' | sort -nr | head -1 | cut -d' ' -f2-)
[[ -n "$archive" && $archive == "$ROOT/backups/"* ]] || exit 1
install -d -m 700 "$restore"
tar -xzf "$archive" -C "$restore"
python3 - "$archive" "$restore" <<'PY'
import hashlib,sys,tarfile,json
from pathlib import Path
archive,root=sys.argv[1],Path(sys.argv[2]); count=0
with tarfile.open(archive) as source:
    for member in source:
        if not member.isfile(): continue
        target=(root/member.name).resolve()
        assert root.resolve() in target.parents
        assert hashlib.sha256(source.extractfile(member).read()).digest()==hashlib.sha256(target.read_bytes()).digest()
        count+=1
print('RESTORE_BYTES_VERIFIED',count)
PY
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; }
if docker container inspect "$name" >/dev/null 2>&1; then echo 'Restore container name already exists'; exit 1; fi
trap cleanup EXIT
docker run -d --name "$name" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 3g --cpus 2.5 --pids-limit 256 --init \
  --tmpfs /tmp:rw,noexec,nosuid,size=128m,uid=1000,gid=1000,mode=1770 \
  -p 127.0.0.1:3311:3000 --env-file "$restore/runtime.env" \
  -e PUBLIC_ORIGIN=https://127.0.0.1:3311 \
  -v "$restore/state/dashboard:/app/dashboard/data" -v "$restore/state/backend:/app/data" \
  -v "$restore/state/reports:/app/歷年處置報告_依事件" \
  -v "$ROOT/tls/upstream:/app/tls:ro" "$EOC_IMAGE" >/dev/null
for n in $(seq 1 60); do
  if [[ $(docker inspect "$name" --format '{{.State.Health.Status}}') == healthy ]]; then break; fi
  sleep 2
done
status=0
python3 "$script" --base-url https://127.0.0.1:3311 --allowed-host 127.0.0.1 --ca "$ROOT/tls/upstream/upstream.crt" \
  --credentials "$restore/state/dashboard/initial-credentials.json" \
  --output "$ROOT/evidence/acceptance-restored.json" || status=$?
install -o eocapp -g eocapp -m 600 "$ROOT/evidence/acceptance-restored.json" /home/<deploy-user>/eoc-deploy/acceptance-restored.json
cleanup
trap - EXIT
ss -lntH | awk '{print $4}' | sort > "$ROOT/evidence/listeners-after.txt"
grep -q '127.0.0.1:5000' "$ROOT/evidence/listeners-after.txt" || { echo 'Existing loopback 5000 listener missing'; exit 1; }
docker compose ps --format json > "$ROOT/evidence/compose-status.json"
echo "RESTORE_TEST_EXIT $status (isolated restored state retained for review)"
exit "$status"
