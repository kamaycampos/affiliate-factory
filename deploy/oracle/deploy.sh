#!/bin/bash
# From the Mac: put Factory HQ on the Oracle server and prove it answers.
#   deploy/oracle/deploy.sh <server public IP>
set -euo pipefail
IP="$1"; KEY="$HOME/.ssh/factory_hq_oracle"; U=ubuntu
DOMAIN="$(echo "$IP" | tr . -).sslip.io"; URL="https://$DOMAIN"
KIT="$(cd "$(dirname "$0")/../.." && pwd)"
TOKEN="$(python3 -c "import json;print(json.load(open('$HOME/Kamay/private/factory_hq.json'))['admin_token'])")"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 $U@$IP"
for i in $(seq 1 40); do $SSH true 2>/dev/null && break; echo "waiting for the server to accept logins ($i)"; sleep 15; done
rsync -az --delete --exclude .git --exclude '__pycache__' -e "ssh -i $KEY -o StrictHostKeyChecking=accept-new" \
  "$KIT/" "$U@$IP:/tmp/hqkit/"
printf 'HQ_ADMIN_TOKEN=%s\nHQ_PUBLIC_URL=%s\n' "$TOKEN" "$URL" | $SSH 'umask 077; cat > /tmp/hq.env'
# Oracle API key for grow.py (grows the server to full free size by itself); root-only on the server.
if [ -f "$HOME/.oci/config" ]; then
  KEYF="$(sed -n 's/^key_file *= *//p' "$HOME/.oci/config" | head -1)"; KEYF="${KEYF/#\~/$HOME}"
  { sed 's|^key_file *=.*|key_file=/srv/hq/oci/key.pem|' "$HOME/.oci/config"; } | $SSH 'umask 077; cat > /tmp/oci_config'
  $SSH 'umask 077; cat > /tmp/oci_key.pem' < "$KEYF"
  $SSH 'sudo mkdir -p -m 700 /srv/hq/oci && sudo mv /tmp/oci_config /srv/hq/oci/config && sudo mv /tmp/oci_key.pem /srv/hq/oci/key.pem && sudo chmod 600 /srv/hq/oci/*'
fi
$SSH "sudo mkdir -p /srv/hq && sudo rsync -a --delete /tmp/hqkit/ /srv/hq/kit/ && sudo mv /tmp/hq.env /srv/hq/hq.env \
  && echo $DOMAIN | sudo tee /srv/hq/domain >/dev/null && sudo bash /srv/hq/kit/deploy/oracle/setup_server.sh"
python3 - "$URL" <<'PY'
import json, sys, time, urllib.request
url = sys.argv[1]
for i in range(60):
    try:
        print("HQ answers:", urllib.request.urlopen(url + "/health", timeout=10).read().decode()[:200]); break
    except Exception as e:
        time.sleep(10)
else:
    sys.exit("HQ did not answer at " + url)
p = __import__("os").path.expanduser("~/Kamay/private/factory_hq.json")
d = json.load(open(p)); d["url"] = url; json.dump(d, open(p, "w"), indent=1)
print("saved address in ~/Kamay/private/factory_hq.json:", url)
PY
