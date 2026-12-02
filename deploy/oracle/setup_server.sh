#!/bin/bash
# Runs ON the Oracle server (Ubuntu, ARM) as root, from deploy.sh. Safe to run again.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null; then
  apt-get update -q && apt-get install -yq docker.io docker-compose-v2 iptables-persistent
  systemctl enable --now docker
fi
# Oracle's Ubuntu images block every port but 22 inside the server too: open 80/443 and keep it.
for p in 80 443; do
  iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport $p -j ACCEPT
done
netfilter-persistent save >/dev/null
mkdir -p /srv/hq/data /srv/hq/work /srv/hq/caddy
DOMAIN="$(cat /srv/hq/domain)"
printf '%s {\n  reverse_proxy hq:8080\n  request_body { max_size 4GB }\n}\n' "$DOMAIN" > /srv/hq/Caddyfile
cd /srv/hq && docker compose -f kit/deploy/oracle/docker-compose.yml up -d --build
