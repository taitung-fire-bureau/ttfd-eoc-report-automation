#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ ${EUID} -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
SOURCE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
ROOT=/opt/eoc-quick
[[ $(. /etc/os-release; echo "$ID:$VERSION_ID") == ubuntu:24.04 ]] || { echo 'Unexpected OS'; exit 1; }
ip -4 address show | grep -q '<內網IP>/' || { echo 'Wrong target IP'; exit 1; }
[[ -f "$SOURCE/release-manifest.json" && -f "$SOURCE/runtime.env" ]] || { echo 'Release manifest or protected runtime.env missing'; exit 1; }
docker info >/dev/null
docker compose version
# Refuse to overwrite an existing deployment; upgrades require an explicit backup/rollback plan.
[[ ! -e "$ROOT/compose.yaml" ]] || { echo 'Existing deployment: use a reviewed upgrade procedure.'; exit 1; }
if ss -lntH | awk '{print $4}' | grep -Eq ':(80|443|3000)$'; then echo 'A target port is occupied; inspect before installing.'; exit 1; fi
python3 - "$SOURCE" <<'PY'
import hashlib,json,sys,socket,urllib.parse
from pathlib import Path
root=Path(sys.argv[1]); manifest=json.loads((root/'release-manifest.json').read_text())
for name,digest in manifest['files'].items():
    target=(root/name).resolve()
    assert root.resolve() in target.parents, 'Unsafe manifest path'
    assert hashlib.sha256(target.read_bytes()).hexdigest()==digest, 'Release integrity mismatch: '+name
print('RELEASE_VERIFIED', manifest['release_id'])
values=dict(line.split('=',1) for line in (root/'runtime.env').read_text().splitlines() if '=' in line)
db=urllib.parse.urlparse(values['EOC_BOARD_DB_URL'])
try:
    with socket.create_connection((db.hostname,db.port or 3306),timeout=8): pass
except OSError:
    raise SystemExit('BOARD_DB_UNREACHABLE: allow this server on the existing board DB ingress before installing.')
PY
release=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["release_id"])' "$SOURCE/release-manifest.json")
[[ $release =~ ^quick-[a-f0-9]{7}-[a-f0-9]{16}$ ]] || exit 1
install -d -m 700 "$ROOT" "$ROOT/releases" "$ROOT/evidence" "$ROOT/backups" "$ROOT/tls"
dest="$ROOT/releases/$release"
[[ ! -e "$dest" ]] || { echo 'Release directory already exists; inspect partial installation before resuming.'; exit 1; }
install -d -m 700 "$dest"
cp -a "$SOURCE/backend" "$SOURCE/dashboard" "$SOURCE/docx_template" "$SOURCE/deploy" "$SOURCE/release-manifest.json" "$dest/"
install -m 600 "$SOURCE/runtime.env" "$ROOT/runtime.env"
python3 - "$ROOT/runtime.env" <<'PY'
import secrets,sys
from pathlib import Path
p=Path(sys.argv[1]); text=p.read_text()
assert 'JWT_SECRET=' not in text, 'Do not reuse a development signing key'
assert 'EOC_BOARD_DB_URL=' in text and 'CWA_API_TOKEN=' in text, 'Required source credentials missing'
p.write_text(text.rstrip()+'\nJWT_SECRET='+secrets.token_hex(48)+'\n')
PY
install -d -o 1000 -g 1000 -m 700 "$ROOT/state" "$ROOT/state/dashboard" "$ROOT/state/backend" "$ROOT/state/reports"
install -m 600 "$SOURCE/deploy/quick/compose.yaml" "$ROOT/compose.yaml"
printf 'EOC_IMAGE=eoc-quick:%s\n' "$release" > "$ROOT/.env"
# Base images are pinned by tag + sha256 digest inside the Dockerfile itself; refuse anything else and keep evidence.
grep -E '^FROM ' "$dest/deploy/quick/Dockerfile" > "$ROOT/evidence/base-image-digest.txt"
[[ -s "$ROOT/evidence/base-image-digest.txt" ]] || { echo 'No base image found in Dockerfile'; exit 1; }
if grep -vq '@sha256:[a-f0-9]\{64\}' "$ROOT/evidence/base-image-digest.txt"; then echo 'Unpinned base image in Dockerfile'; exit 1; fi
docker build -f "$dest/deploy/quick/Dockerfile" -t "eoc-quick:$release" "$dest"
docker image inspect "eoc-quick:$release" --format '{{.Id}}' > "$ROOT/evidence/image-id.txt"
apt-get update
apt-get install -y --no-install-recommends nginx openssl
if [[ ! -f "$ROOT/tls/server.crt" ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 365 \
    -keyout "$ROOT/tls/server.key" -out "$ROOT/tls/server.crt" \
    -subj '/CN=<內網IP>' -addext 'subjectAltName=IP:<內網IP>' \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' 2>/dev/null
fi
chmod 600 "$ROOT/tls/server.key"
# The loopback upstream speaks TLS too: nginx verifies this certificate (nginx.conf) and the container
# mounts it read-only at /app/tls (compose.yaml). Loopback-only name; regenerate before it expires.
install -d -o 1000 -g 1000 -m 700 "$ROOT/tls/upstream"
if [[ ! -f "$ROOT/tls/upstream/upstream.crt" ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 3650 \
    -keyout "$ROOT/tls/upstream/upstream.key" -out "$ROOT/tls/upstream/upstream.crt" \
    -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' 2>/dev/null
fi
chown 1000:1000 "$ROOT/tls/upstream/upstream.key" "$ROOT/tls/upstream/upstream.crt"
chmod 600 "$ROOT/tls/upstream/upstream.key"
chmod 644 "$ROOT/tls/upstream/upstream.crt"
cd "$ROOT"
docker compose run --rm --no-deps app node quick-bootstrap.cjs
docker compose up -d --wait --wait-timeout 120
install -m 644 "$SOURCE/deploy/quick/nginx.conf" /etc/nginx/sites-available/eoc-quick
# Only remove the distro default symlink if it is exactly the stock default site.
if [[ -L /etc/nginx/sites-enabled/default && $(readlink -f /etc/nginx/sites-enabled/default) == /etc/nginx/sites-available/default ]]; then
  unlink /etc/nginx/sites-enabled/default
fi
[[ -e /etc/nginx/sites-enabled/eoc-quick ]] || ln -s /etc/nginx/sites-available/eoc-quick /etc/nginx/sites-enabled/eoc-quick
nginx -t
systemctl enable nginx
systemctl reload-or-restart nginx
# Host nginx terminates TLS; Docker publishes only loopback, so UFW controls this ingress.
ufw allow from <內網IP>/24 to <內網IP> port 443 proto tcp comment 'EOC quick-report intranet HTTPS'
ufw allow from <內網IP> to <內網IP> port 443 proto tcp comment 'EOC quick-report commissioning client'
install -m 755 "$SOURCE/deploy/quick/backup.sh" "$ROOT/backup.sh"
install -m 755 "$SOURCE/deploy/quick/verify-host.sh" "$ROOT/verify-host.sh"
install -m 644 "$ROOT/tls/server.crt" /home/<deploy-user>/eoc-deploy/eoc-quick-server.crt
install -o eocapp -g eocapp -m 600 "$ROOT/state/dashboard/initial-credentials.json" /home/<deploy-user>/eoc-deploy/initial-credentials.json
openssl x509 -in "$ROOT/tls/server.crt" -noout -fingerprint -sha256
acceptance_status=0
python3 "$SOURCE/deploy/quick/acceptance.py" --base-url https://<內網IP> --allowed-host <內網IP> --ca "$ROOT/tls/server.crt" \
  --credentials "$ROOT/state/dashboard/initial-credentials.json" --output "$ROOT/evidence/acceptance-initial.json" || acceptance_status=$?
install -o eocapp -g eocapp -m 600 "$ROOT/evidence/acceptance-initial.json" /home/<deploy-user>/eoc-deploy/acceptance-initial.json
if [[ $acceptance_status -eq 0 ]]; then bash "$ROOT/verify-host.sh" || acceptance_status=$?; fi
echo 'DEPLOYED: https://<內網IP> (trust the verified certificate on each client)'
echo 'Account credentials: sudo cat /opt/eoc-quick/state/dashboard/initial-credentials.json (view privately; do not paste into chat)'
exit "$acceptance_status"
