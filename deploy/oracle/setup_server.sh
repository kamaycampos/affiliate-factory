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
# Empty CPU_LIMIT = use the server's real cores (they change when grow.py resizes it).
sed -i '/^CPU_LIMIT=/d' /srv/hq/hq.env && echo "CPU_LIMIT=" >> /srv/hq/hq.env
mkdir -p /srv/hq/data /srv/hq/work /srv/hq/caddy
DOMAIN="$(cat /srv/hq/domain)"
printf '%s {\n  reverse_proxy hq:8080\n  request_body { max_size 4GB }\n}\n' "$DOMAIN" > /srv/hq/Caddyfile
cd /srv/hq && docker compose -f kit/deploy/oracle/docker-compose.yml up -d --build
# Grow to the full free size (2 cores / 12 GB) by itself when Oracle has room: every 15 min.
if [ -f /srv/hq/oci/config ]; then
  [ -x /srv/hq/ocivenv/bin/python ] || { apt-get install -yq python3-venv && python3 -m venv /srv/hq/ocivenv \
    && /srv/hq/ocivenv/bin/pip -q install oci; }
  printf '[Unit]\nDescription=grow Factory HQ to 2 cores/12 GB\n[Service]\nType=oneshot\nExecStart=/srv/hq/ocivenv/bin/python /srv/hq/kit/deploy/oracle/grow.py\n' > /etc/systemd/system/hq-grow.service
  printf '[Unit]\nDescription=try growing every 15 min\n[Timer]\nOnBootSec=5min\nOnUnitActiveSec=15min\n[Install]\nWantedBy=timers.target\n' > /etc/systemd/system/hq-grow.timer
  systemctl daemon-reload && systemctl enable --now hq-grow.timer
fi
