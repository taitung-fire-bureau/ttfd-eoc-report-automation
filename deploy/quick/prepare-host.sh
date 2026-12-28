#!/usr/bin/env bash
# Prerequisites only. This does not deploy the application or copy existing data.
# Run --check without sudo; run --install interactively with sudo.
set -Eeuo pipefail
export LC_ALL=C

mode="${1:---check}"
if [[ $# -gt 1 || ( "$mode" != --check && "$mode" != --install ) ]]; then
    echo "Usage: bash prepare-host.sh [--check|--install]" >&2
    exit 2
fi

fail() { echo "STOP: $*" >&2; exit 1; }
[[ -r /etc/os-release ]] || fail "Cannot identify this operating system."
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || fail "This script is for Ubuntu 24.04 only."
id eocapp >/dev/null 2>&1 || fail "Expected deployment account eocapp is missing."
ip -4 -o addr show | awk '{split($4, parts, "/"); print parts[1]}' | grep -Fxq <內網IP> \
    || fail "Expected server address <內網IP> is not assigned to this host."

echo "Target: $(hostname), Ubuntu $VERSION_ID, $(dpkg --print-architecture)"
echo "Deployment account: eocapp"
echo "Mode: $mode"

# Do not remove a container runtime another service may depend on.
conflicts=()
for package in docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc; do
    status="$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)"
    if [[ "$status" == 'install ok installed' ]]; then conflicts+=("$package"); fi
done
[[ ${#conflicts[@]} -eq 0 ]] || fail "Existing packages require review first: ${conflicts[*]}"

if command -v docker >/dev/null 2>&1; then
    docker --version
    docker compose version || fail "Docker exists without the Compose plugin; review before changing it."
    docker buildx version || fail "Docker exists without Buildx; review before changing it."
    docker_ready=1
else
    echo "Docker Engine, Buildx and Compose will be installed from Docker's official apt repository."
    docker_ready=0
fi

if [[ "$mode" == --check ]]; then
    echo "CHECK_OK: no system changes made."
    exit 0
fi
[[ "$EUID" -eq 0 ]] || fail "Use sudo bash prepare-host.sh --install in your own terminal."

# Avoid restarting unrelated services automatically during package installation.
export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=l

if [[ "$docker_ready" -eq 0 ]]; then
    # Stop if another installation already owns Docker's apt configuration.
    for existing in /etc/apt/sources.list.d/docker.list /etc/apt/sources.list.d/docker.sources; do
        [[ ! -e "$existing" ]] || fail "Existing Docker apt source needs review: $existing"
    done
    for existing in /etc/apt/keyrings/docker.asc /etc/apt/keyrings/eoc-quick-docker.asc; do
        [[ ! -e "$existing" ]] || fail "Existing Docker signing key needs review: $existing"
    done

    apt-get update
    apt-get install -y --no-remove --no-install-recommends ca-certificates curl
    install -d -m 0755 /etc/apt/keyrings
    # Stage the verified HTTPS download before installing it as an apt trust key.
    scratch="$(mktemp -d)"
    trap 'rm -f -- "$scratch/docker.asc" "$scratch/docker.sources"; rmdir -- "$scratch"' EXIT
    curl --proto '=https' --tlsv1.2 -fsSL --connect-timeout 15 --max-time 120 \
        https://download.docker.com/linux/ubuntu/gpg -o "$scratch/docker.asc"
    grep -q 'BEGIN PGP PUBLIC KEY BLOCK' "$scratch/docker.asc" || fail "Unexpected signing key format."
    cat > "$scratch/docker.sources" <<EOF
# Managed by deploy/quick/prepare-host.sh
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/eoc-quick-docker.asc
EOF
    install -m 0644 "$scratch/docker.asc" /etc/apt/keyrings/eoc-quick-docker.asc
    install -m 0644 "$scratch/docker.sources" /etc/apt/sources.list.d/docker.sources
    apt-get update
    apt-get install -y --no-remove --no-install-recommends \
        docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

systemctl enable --now docker
docker info --format 'Docker server: {{.ServerVersion}}'
docker compose version
docker buildx version
echo "HOST_READY: Docker is ready. The report application has NOT been deployed yet."
echo "No user was added to the docker group. Continue using sudo for Docker administration."
