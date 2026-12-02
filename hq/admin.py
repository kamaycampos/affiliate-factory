#!/usr/bin/env python3
"""Kamay's side of Factory HQ (runs on Kamay's Mac).

    python3 hq/admin.py add <member> "<Their Name>"   # new affiliate: makes their factory and
                                                       # a Desktop folder with the 2 files to send
    python3 hq/admin.py list                           # every factory: keys in, last runs, failures
    python3 hq/admin.py pause <member> | resume <member>
    python3 hq/admin.py run <member> <workflow>        # start a job for them
    python3 hq/admin.py runs <member>                  # their recent runs
    python3 hq/admin.py log <member> <run-id>
    python3 hq/admin.py default <NAME> <value>          # a setting for every factory (theirs wins)

The admin token lives in ~/Kamay/private/factory_hq.json (never in a repo or a chat).
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.request

def _saved_url():
    try:
        return json.load(open(os.path.expanduser("~/Kamay/private/factory_hq.json"))).get("url")
    except Exception:
        return None


HQ = os.environ.get("HQ_URL") or _saved_url() or "http://localhost:8080"
PRIV = os.path.expanduser("~/Kamay/private/factory_hq.json")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tok():
    return json.load(open(PRIV))["admin_token"]


def call(method, path, body=None):
    req = urllib.request.Request(HQ + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {tok()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            try:
                return json.loads(raw)
            except ValueError:
                return raw.decode(errors="replace")
    except urllib.error.HTTPError as e:
        sys.exit(f"HQ said {e.code}: {e.read().decode(errors='replace')[:400]}")


def add(slug, name):
    r = call("POST", "/admin/members", {"slug": slug, "name": name})
    folder = os.path.expanduser(f"~/Desktop/Affiliate Factory - {name or slug}")
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, "MY_FACTORY_PASS.txt")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, (f"FACTORY PASS for {name or slug}. Keep this file private: it opens your factory.\n"
                  f"Put it in your My Factory folder, next to THE_AFFILIATE_FACTORY.md.\n\n"
                  f"hq={HQ}\nmember={slug}\ntoken={r['token']}\n").encode())
    os.close(fd)
    shutil.copy(os.path.join(ROOT, "THE_AFFILIATE_FACTORY.md"), folder)
    print(f"Factory made for {name or slug}.")
    print(f"Their panel: {r['panel']}")
    print(f"Send them the 2 files in: {folder}")
    subprocess.run(["open", folder], check=False)


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    c = a[0]
    if c == "add" and len(a) >= 2:
        return add(a[1], " ".join(a[2:]))
    if c == "list":
        d = call("GET", "/admin/members")
        print(f"disk free {d['disk_free_gb']} GB · waiting: heavy {d['queues']['heavy']}, light {d['queues']['light']}")
        for m in d["members"]:
            print(f"\n{m['member']} ({m['name']}){'  PAUSED' if m['paused'] else ''} · failures 24h: {m['failed_24h']}")
            print(f"  keys: {', '.join(m['keys']) or 'none yet'}")
            for w, last in sorted(m["last"].items()):
                print(f"  {w:<14} {last}")
        return
    if c in ("pause", "resume") and len(a) == 2:
        print(call("POST", f"/admin/members/{a[1]}/{c}"))
        return
    if c == "run" and len(a) >= 3:
        inputs = dict(x.split("=", 1) for x in a[3:] if "=" in x)
        r = call("POST", f"/m/{a[1]}/dispatch", {"workflow": a[2], "inputs": inputs})
        print(r.get("id") or r)
        return
    if c == "runs" and len(a) == 2:
        for r in call("GET", f"/m/{a[1]}/runs?limit=20"):
            print(f"{r['createdAt']}  {r['workflow']:<14} {r['event']:<18} {r.get('conclusion') or r['status']:<10} {r['id']}")
        return
    if c == "default" and len(a) in (1, 3):
        print(call("POST", "/admin/defaults", {"name": a[1], "value": a[2]}) if len(a) == 3 else call("GET", "/admin/defaults"))
        return
    if c == "log" and len(a) == 3:
        print(call("GET", f"/m/{a[1]}/runs/{a[2]}"))
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
