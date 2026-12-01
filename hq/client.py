#!/usr/bin/env python3
"""The member's side of Factory HQ. Their Claude runs this on their computer.

    python3 hq/client.py connect <hq-address> <member> <token>   # once, at setup
    python3 hq/client.py status          # what ran lately, what failed
    python3 hq/client.py keys            # the address of their paste box (open it in Chrome)
    python3 hq/client.py transcript-key  # prints the key `plan` reads transcripts with
    python3 hq/client.py run <workflow>  # start a factory job now (factory, post, check_keys...)
    python3 hq/client.py log <run-id>    # one run's log

`connect` writes the token to ~/.factory-hq/<member>.token (only this user can read it),
makes git use it for the factory's address, and from then on `gh secret set`, `gh
variable set` and `gh workflow run` (with hq/bin first on PATH) reach HQ too.
"""
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.expanduser("~/.factory-hq")


def conf():
    try:
        return json.load(open(os.path.join(ROOT, "hq.json")))
    except (OSError, ValueError):
        sys.exit("This copy is not connected to Factory HQ (no hq.json).")


def token(member):
    t = os.environ.get("HQ_TOKEN")
    if t:
        return t
    try:
        return open(os.path.join(DIR, f"{member}.token")).read().strip()
    except OSError:
        sys.exit(f"No HQ token on this computer. Run: python3 hq/client.py connect <address> {member} <token>")


def call(method, path, body=None):
    c = conf()
    req = urllib.request.Request(f"{c['hq']}/m/{c['member']}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token(c['member'])}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            try:
                return json.loads(raw)
            except ValueError:
                return raw.decode(errors="replace")
    except urllib.error.HTTPError as e:
        sys.exit(f"HQ said {e.code}: {e.read().decode(errors='replace')[:300]}")


def connect(addr, member, tok):
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    p = os.path.join(DIR, f"{member}.token")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, tok.encode())
    os.close(fd)
    addr = addr.rstrip("/")
    # git asks this little helper for the password of the factory's address: the token.
    helper = f"!f() {{ echo username={member}; echo password=$(cat {p}); }}; f"
    subprocess.run(["git", "config", "--global", f"credential.{addr}/git/{member}.git.helper", ""], check=False)
    subprocess.run(["git", "config", "--global", "--add", f"credential.{addr}/git/{member}.git.helper", helper], check=True)
    print(f"Connected to Factory HQ as {member}. Factory: {addr}/git/{member}.git  Panel: {addr}/p/{member}/")


def setup(passfile, folder="my-factory"):
    """Read the pass Kamay sent, connect, and fetch the member's own factory into ./my-factory."""
    vals = {}
    for line in open(passfile, encoding="utf-8"):
        k, _, v = line.strip().partition("=")
        if v:
            vals[k.strip()] = v.strip()
    if not all(vals.get(k) for k in ("hq", "member", "token")):
        sys.exit("That pass file is not complete (needs hq=, member=, token=).")
    connect(vals["hq"], vals["member"], vals["token"])
    if os.path.isdir(folder):
        print(f"{folder} is already here.")
        return
    url = f"{vals['hq'].rstrip('/')}/git/{vals['member']}.git"
    subprocess.run(["git", "clone", "-q", url, folder], check=True)
    print(f"Your factory is in ./{folder}")


def main():
    a = sys.argv[1:]
    if a and a[0] == "setup" and len(a) >= 2:
        return setup(a[1], *(a[2:3]))
    if not a:
        sys.exit(__doc__)
    cmd = a[0]
    if cmd == "connect" and len(a) == 4:
        return connect(a[1], a[2], a[3])
    if cmd == "status":
        for r in call("GET", "/runs?limit=15"):
            print(f"{r['createdAt']}  {r['workflow']:<14} {r['event']:<18} {r.get('conclusion') or r['status']:<10} {r['id']}")
        return
    if cmd == "keys":
        print(call("GET", "/info")["keys_page"])
        return
    if cmd == "transcript-key":
        print(call("GET", "/transcript-key")["key"])
        return
    if cmd == "run" and len(a) >= 2:
        inputs = dict(x.split("=", 1) for x in a[2:] if "=" in x)
        r = call("POST", "/dispatch", {"workflow": a[1], "inputs": inputs})
        print(f"started {a[1]}: {r.get('id', 'not started - no such job or not runnable by hand')}")
        return
    if cmd == "log" and len(a) == 2:
        print(call("GET", f"/runs/{a[1]}"))
        return
    if cmd == "info":
        print(json.dumps(call("GET", "/info"), indent=1))
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
