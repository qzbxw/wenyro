#!/usr/bin/env bash
# vps_harden.sh — Ubuntu VPS deployment hardening (Wenyro Stage 15).
#
# What it does (idempotent — safe to re-run):
#   1. requires root;
#   2. ufw firewall: default deny incoming, allow outgoing, open ONLY
#      22/tcp (ssh), 80/tcp, 443/tcp (http/https), enable;
#   3. installs Docker Engine + the compose v2 plugin when missing;
#   4. `docker compose -f docker-compose.yml up -d --build`;
#   5. waits for the backend healthcheck on localhost:8000;
#   6. guards the dev-only published port 8000 in DOCKER-USER (Docker's
#      published ports bypass ufw: without this, :8000 would be reachable
#      from the internet even with ufw denying incoming);
#   7. final HTTPS check on https://wenyro.com — DNS and the Let's Encrypt
#      certificate may legitimately take minutes after the first boot, so
#      a failure prints a clear explanation and exits non-zero (re-run
#      the script once DNS has propagated).
#
# No secrets live in this file: everything secret comes from .env.
# Usage: sudo bash scripts/vps_harden.sh

set -euo pipefail

readonly SITE="https://wenyro.com"
readonly HEALTH_URL="http://localhost:8000/api/v1/health"
readonly HEALTH_TRIES=60
readonly HEALTH_SLEEP=2

log()  { printf '\n==> %s\n' "$*"; }
ok()   { printf 'OK: %s\n' "$*"; }
die()  { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# --- 1. root -----------------------------------------------------------------
if [[ ${EUID} -ne 0 ]]; then
    die "run as root: sudo bash scripts/vps_harden.sh"
fi

cd "$(dirname "$0")/.."
ok "repo root: $(pwd)"

# --- 2. ufw: only 22/80/443 ---------------------------------------------------
log "configuring ufw (deny incoming, allow 22/80/443)"
if ! command -v ufw >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq ufw
fi
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp  comment 'ssh'
ufw allow 80/tcp  comment 'http'
ufw allow 443/tcp comment 'https'
ufw --force enable
ok "ufw active; incoming limited to 22, 80, 443"

# --- 3. docker engine + compose plugin ---------------------------------------
log "checking docker"
if ! command -v docker >/dev/null 2>&1; then
    log "installing docker engine + compose plugin (official convenience script)"
    # get.docker.com installs docker-ce, containerd and the compose v2
    # plugin on every supported Ubuntu release. For an air-gapped host,
    # replace this with the manual apt repository steps from
    # docs.docker.com/engine/install/ubuntu/.
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker
fi
if ! docker compose version >/dev/null 2>&1; then
    die "docker is present but 'docker compose' (v2 plugin) is not — install docker-compose-plugin"
fi
ok "docker $(docker --version | cut -d, -f1), compose v2 plugin present"

# --- 4. secrets sanity + compose up ------------------------------------------
if [[ ! -f .env ]]; then
    die ".env missing — copy .env.example to .env and set POSTGRES_PASSWORD, JWT_SECRET (see .env.example)"
fi
log "docker compose up -d --build (this builds the backend and frontend images)"
docker compose -f docker-compose.yml up -d --build
ok "compose stack is up"

# --- 5. backend healthcheck retry loop ---------------------------------------
log "waiting for ${HEALTH_URL}"
healthy=0
for _ in $(seq 1 "${HEALTH_TRIES}"); do
    if curl -fsS --max-time 5 "${HEALTH_URL}" >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep "${HEALTH_SLEEP}"
done
if [[ ${healthy} -ne 1 ]]; then
    die "backend did not become healthy within $((HEALTH_TRIES * HEALTH_SLEEP))s — inspect: docker compose ps; docker compose logs app"
fi
ok "backend healthy: $(curl -fsS --max-time 5 "${HEALTH_URL}")"

# --- 6. DOCKER-USER guard for the dev-only published port 8000 ----------------
# Docker's published ports are NATed before ufw sees them, so the app's
# dev port mapping ("8000:8000" in docker-compose.yml, kept for local curl
# checks) would be reachable from the internet despite `default deny`.
# DOCKER-USER is the documented interception point; the conntrack match
# keeps loopback (our health curl) working.
if iptables -C DOCKER-USER -p tcp --dport 8000 -m conntrack ! --ctorigsrc 127.0.0.0/8 -j DROP >/dev/null 2>&1; then
    ok "DOCKER-USER already blocks external access to :8000"
else
    # negation must precede --ctorigsrc (nf_tables iptables rejects '!' as a value)
    iptables -I DOCKER-USER -p tcp --dport 8000 -m conntrack ! --ctorigsrc 127.0.0.0/8 -j DROP
    ok "DOCKER-USER now blocks external access to :8000 (loopback stays open)"
fi
# NOTE: an iptables rule does not survive a reboot by itself. For a
# permanent setup either persist DOCKER-USER (netfilter-persistent) or
# drop the dev "8000:8000" mapping from docker-compose.yml in production
# and rely on the internal network only.

# --- 7. final HTTPS check -----------------------------------------------------
log "checking ${SITE}"
if body="$(curl -fsS --max-time 10 "${SITE}/" 2>/dev/null)"; then
    ok "${SITE} answers over HTTPS"
    printf 'page head: %.400s\n' "${body}"
else
    die "https://wenyro.com is not reachable yet.

This is EXPECTED right after the first deploy if:
  * the DNS A-record still points elsewhere or has not propagated
    (check: dig +short wenyro.com — it must list this VPS IP);
  * Let's Encrypt has not issued the certificate yet (Caddy obtains it
    automatically on the first successful :443 hit — give it a minute and
    re-open the site, or re-run this script).

Everything else is deployed and healthy: ufw is active with only
22/80/443 open, the compose stack is running and the backend healthcheck
passes on localhost:8000."
fi

printf '\nVPS HARDEN: DONE — firewall active, stack up, https check passed.\n'
