#!/usr/bin/env python3
"""Factory HQ: one server for every member's factory (replaces GitHub Actions, releases and Pages).

    python3 hq/server.py                 # web + clock + runners (what Railway starts)
    python3 hq/server.py add <slug>      # make a member (prints their token once)

Web paths
  /                               HQ status (no secrets)
  /s/<slug>/<tag>/<asset>         the member's stored files (clips for Instagram, state log)
  /p/<slug>/...                   the member's control panel (docs/ of their main branch)
  /raw/<slug>/<ref>/<path>        a file of their factory as it is on that branch
  /git/<slug>.git                 their factory as a git remote (password = member token)
  /m/<slug>/...                   API for the member's Claude and for jobs (Bearer member token)
  /keys/<slug>/<token>            the paste box: their keys go in here, from their browser
  /admin/...                      Kamay's view (Bearer admin token)
"""
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import runner                                                     # noqa: E402
from core import (DATA, HERE, KIT, UPSTREAM, PORT, LOCAL, Member, members, hq_conf, public_base,  # noqa: E402
                  read_json, write_json, file_lock, now_iso, git_env_for_jobs)

MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css",
        ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".svg": "image/svg+xml", ".mp4": "video/mp4", ".webp": "image/webp",
        ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8", ".ico": "image/x-icon",
        ".woff2": "font/woff2", ".ttf": "font/ttf", ".pdf": "application/pdf", ".srt": "text/plain"}
# The names a member may set from the paste box or with `gh secret set` (anything else is refused).
SECRET_NAMES = {"OFFER_URL", "IG_USER_ID", "IG_ACCESS_TOKEN", "FB_PAGE_ID", "FB_ACCESS_TOKEN",
                "YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "TT_CLIENT_KEY", "TT_CLIENT_SECRET",
                "TT_REFRESH_TOKEN", "KT_PLATFORMS", "KT_SLOTS", "KT_CTA_KEYWORDS", "PIXABAY_KEY",
                "UPLOADPOST_API_KEY", "UPLOADPOST_USER"}
VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,40}$")


def mime(path):
    return MIME.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


# ------------------------------------------------------------------ members

def internal_token():
    return hq_conf().setdefault("internal", hmac.new(hq_conf()["admin_token"].encode(), b"internal", "sha256").hexdigest())


def install_hook(m):
    """The push hook lives in the image (hq/hooks); the repo only points at it."""
    subprocess.run(["git", "--git-dir", m.git, "config", "core.hooksPath", os.path.join(HERE, "hooks")], check=True)
    old = os.path.join(m.git, "hooks", "post-receive")
    if os.path.exists(old):
        os.unlink(old)


def personalize_tree(ws, m):
    """What personalize.py does, for HQ: their name + panel address written in, plus hq.json."""
    pages = f"{public_base().split('://', 1)[-1]}/p/{m.slug}"
    env = dict(os.environ, PAGES_HOST=pages)
    subprocess.run([sys.executable, "personalize.py", "--repo", m.repo(), "--no-keys"], cwd=ws, env=env,
                   check=True, capture_output=True)
    write_json(os.path.join(ws, "hq.json"), {
        "hq": public_base(), "member": m.slug, "store": f"{public_base()}/s/{m.slug}",
        "panel": f"{public_base()}/p/{m.slug}/", "git": f"{public_base()}/git/{m.slug}.git"})


def add_member(slug, display=""):
    m = Member(slug)
    if m.exists():
        raise ValueError(f"{slug} already exists")
    os.makedirs(m.dir, exist_ok=True)
    tok = secrets.token_urlsafe(24)
    write_json(m.json_path, {"slug": slug, "name": display or slug, "token": tok, "created": now_iso(),
                             "secrets": {}, "vars": {"KT_TZ": "America/New_York"}, "paused": False}, 0o600)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", m.git], check=True)
    subprocess.run(["git", "--git-dir", m.git, "config", "http.receivepack", "true"], check=True)
    install_hook(m)
    ws = tempfile.mkdtemp(prefix="seed-")
    try:
        src = os.environ.get("HQ_SEED") or UPSTREAM
        br = os.environ.get("HQ_SEED_BRANCH")
        subprocess.run(["git", "clone", "-q", "--depth", "1", *(["--branch", br] if br else []), src, ws], check=True)
        shutil.rmtree(os.path.join(ws, ".git"))
        personalize_tree(ws, m)
        env = dict(os.environ, HQ_JOB="seed", **git_env_for_jobs())
        for c in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", f"Factory HQ: {slug} starts"],
                  ["push", "-q", m.git, "main"]):
            subprocess.run(["git", *c], cwd=ws, env=env, check=True, capture_output=True)
    finally:
        shutil.rmtree(ws, ignore_errors=True)
    return m, tok


# ------------------------------------------------------------------ handler

class H(BaseHTTPRequestHandler):
    server_version = "FactoryHQ/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        p = self.path.split("?")[0]
        if not p.startswith(("/s/", "/p/")):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % a))

    # -- helpers
    def send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def js(self, obj, code=200):
        self.send(code, json.dumps(obj, indent=1), "application/json")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def jbody(self):
        try:
            return json.loads(self.body() or b"{}")
        except json.JSONDecodeError:
            return {}

    def bearer(self):
        a = self.headers.get("Authorization", "")
        if a.startswith("Bearer "):
            return a[7:].strip()
        if a.startswith("Basic "):
            import base64
            try:
                return base64.b64decode(a[6:]).decode().split(":", 1)[1]
            except Exception:
                return ""
        return ""

    def is_admin(self):
        t = self.bearer()
        return bool(t) and hmac.compare_digest(t, hq_conf()["admin_token"])

    def member_auth(self, slug):
        try:
            m = Member(slug)
        except ValueError:
            return None
        if not m.exists():
            return None
        t = self.bearer()
        if self.is_admin() or (t and m.token and hmac.compare_digest(t, m.token)):
            return m
        return None

    def file(self, path, cache="public, max-age=300"):
        if not os.path.isfile(path):
            return self.send(404, "not found")
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if (a and b) else size - 1
            end = min(end, size - 1)
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mime(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", cache)
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # -- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.route("GET")
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            self.send(500, "server error")

    def do_POST(self):
        try:
            self.route("POST")
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            self.send(500, "server error")

    def route(self, method):
        u = urllib.parse.urlsplit(self.path)
        path, q = u.path, dict(urllib.parse.parse_qsl(u.query))
        parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
        if not parts:
            return self.home()
        head = parts[0]
        if head == "client.py":
            return self.file(os.path.join(HERE, "client.py"), "no-cache")
        if head == "health":
            return self.send(200, "ok")
        if head == "s" and len(parts) == 4:
            return self.store(parts[1], parts[2], parts[3])
        if head == "p" and len(parts) >= 2:
            if len(parts) == 2 and not path.endswith("/"):
                return self.send(301, "", headers={"Location": path + "/"})
            return self.pages(parts[1], "/".join(parts[2:]))
        if head == "raw" and len(parts) >= 4:
            return self.raw(parts[1], parts[2], "/".join(parts[3:]))
        if head == "git" and len(parts) >= 2:
            return self.git(parts[1], "/" + "/".join(parts[2:]), u.query, method)
        if head == "keys" and len(parts) == 3:
            return self.keys(parts[1], parts[2], method)
        if head == "internal":
            return self.internal(parts[1:], method)
        if head == "m" and len(parts) >= 3:
            return self.member_api(parts[1], parts[2:], q, method)
        if head == "admin":
            return self.admin(parts[1:], q, method)
        self.send(404, "not found")

    # -- public
    def home(self):
        ms = members()
        self.send(200, f"<!doctype html><meta name=viewport content='width=device-width'><title>Factory HQ</title>"
                       f"<body style='font:16px system-ui;margin:40px'><h1>Factory HQ</h1>"
                       f"<p>{len(ms)} factories running. Server time {now_iso()}.</p>", "text/html; charset=utf-8")

    def store(self, slug, tag, asset):
        try:
            m = Member(slug)
        except ValueError:
            return self.send(404, "not found")
        if not m.exists() or "/" in asset or asset.startswith(".") or not re.match(r"^[a-z]+$", tag):
            return self.send(404, "not found")
        if tag == "sources" and asset.startswith("tt_"):
            return self.send(404, "not found")        # a member's TikTok token stays on the server
        self.file(m.store_list(tag).get(asset, ""), "public, max-age=60")

    def pages(self, slug, rel):
        try:
            m = Member(slug)
        except ValueError:
            return self.send(404, "not found")
        if not m.exists():
            return self.send(404, "not found")
        rel = rel.strip("/")
        if ".." in rel.split("/"):
            return self.send(404, "not found")
        cands = [f"docs/{rel}"] if rel else []
        cands += [f"docs/{rel}/index.html".replace("//", "/") if rel else "docs/index.html"]
        for c in cands:
            data = m.show("main", c)
            if data is not None and not data.startswith(b"tree "):
                return self.send(200, data, mime(c), {"Cache-Control": "no-cache"})
        self.send(404, "not found")

    def raw(self, slug, ref, rel):
        try:
            m = Member(slug)
        except ValueError:
            return self.send(404, "not found")
        if not m.exists() or ".." in rel or rel.startswith(("my_brand/BRAND", ".")):
            return self.send(404, "not found")
        data = m.show(ref, rel)
        if data is None:
            return self.send(404, "not found")
        self.send(200, data, mime(rel))

    def git(self, repo, rest, query, method):
        slug = repo[:-4] if repo.endswith(".git") else repo
        m = self.member_auth(slug)
        if not m:
            return self.send(401, "password needed", headers={"WWW-Authenticate": 'Basic realm="Factory HQ"'})
        env = dict(os.environ, GIT_PROJECT_ROOT=m.dir, GIT_HTTP_EXPORT_ALL="1", PATH_INFO="/origin.git" + rest,
                   QUERY_STRING=query, REQUEST_METHOD=method, REMOTE_USER=slug, REMOTE_ADDR="member",
                   CONTENT_TYPE=self.headers.get("Content-Type", ""),
                   GIT_HTTP_MAX_REQUEST_BUFFER="200M", HQ_INTERNAL=internal_token(), HQ_LOCAL=LOCAL)
        env.pop("HQ_JOB", None)
        enc = self.headers.get("Content-Encoding")
        if enc:
            env["HTTP_CONTENT_ENCODING"] = enc
        if self.headers.get("Git-Protocol"):
            env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
        data = self.body() if method == "POST" else b""
        env["CONTENT_LENGTH"] = str(len(data))
        p = subprocess.run(["git", "http-backend"], input=data, env=env, capture_output=True)
        out = p.stdout
        sep = out.find(b"\r\n\r\n")
        sl = 4
        if sep < 0:
            sep, sl = out.find(b"\n\n"), 2
        hdr, payload = out[:sep].decode(errors="replace"), out[sep + sl:]
        code, headers = 200, {}
        for line in hdr.splitlines():
            k, _, v = line.partition(":")
            if k.lower() == "status":
                code = int(v.strip().split()[0])
            elif k:
                headers[k.strip()] = v.strip()
        ctype = headers.pop("Content-Type", "application/octet-stream")
        headers.pop("Content-Length", None)
        self.send(code, payload, ctype, headers)

    # -- the paste box
    def keys(self, slug, token, method):
        try:
            m = Member(slug)
        except ValueError:
            return self.send(404, "not found")
        if not m.exists() or not m.token or not hmac.compare_digest(token, m.token):
            return self.send(404, "not found")
        saved = []
        if method == "POST":
            form = dict(urllib.parse.parse_qsl(self.body().decode(errors="replace"), keep_blank_values=True))
            vals = {k: v.strip() for k, v in form.items() if k in SECRET_NAMES and v.strip()}
            if vals:
                m.update(lambda d: d.setdefault("secrets", {}).update(vals))
                saved = sorted(vals)
        have = set(m.load().get("secrets", {}))
        rows = "".join(
            f"<label><b>{n}</b> {'<span class=ok>saved</span>' if n in have else ''}"
            f"<input name='{n}' type='password' autocomplete='off' placeholder="
            f"'{'paste to replace' if n in have else 'paste here'}'></label>"
            for n in sorted(SECRET_NAMES))
        note = f"<p class=ok>Saved: {', '.join(saved)}. You can close this page.</p>" if saved else ""
        self.send(200, f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Your keys</title><style>body{{font:16px system-ui;margin:0 auto;max-width:560px;padding:24px 16px;color:#111;background:#fff}}
label{{display:block;margin:12px 0}}input{{display:block;width:100%;box-sizing:border-box;padding:10px;font:15px monospace;margin-top:4px;border:1px solid #bbb;border-radius:8px}}
button{{padding:12px 20px;font-size:16px;border:0;border-radius:8px;background:#111;color:#fff;margin-top:12px}}.ok{{color:#0a7d32}}</style>
<h1>Your keys</h1><p>Paste only the key your Claude asked for, then click Save. Keys are kept on your factory's server and never shown again.</p>{note}
<form method=post>{rows}<button>Save</button></form>""", "text/html; charset=utf-8")

    # -- internal (git hook)
    def internal(self, parts, method):
        if not hmac.compare_digest(self.headers.get("X-HQ-Internal", ""), internal_token()):
            return self.send(403, "no")
        if parts and parts[0] == "push" and len(parts) == 2:
            m = Member(parts[1])
            started = []
            for u in self.jbody().get("updates", []):
                if len(u) == 3:
                    started += runner.on_push(m, u[2], u[0], u[1])
            return self.send(200, ("Factory HQ started: " + ", ".join(started)) if started else "Factory HQ: saved")
        self.send(404, "not found")

    # -- member API (their Claude, their jobs, Kamay)
    def member_api(self, slug, parts, q, method):
        m = self.member_auth(slug)
        if not m:
            return self.js({"error": "wrong or missing token"}, 401)
        what = parts[0]
        if what == "dispatch" and method == "POST":
            b = self.jbody()
            try:
                r = runner.dispatch(m, b.get("workflow", ""), "workflow_dispatch", b.get("inputs") or {}, b.get("ref") or "main")
            except FileNotFoundError as e:
                return self.js({"error": str(e)}, 404)
            return self.js({k: v for k, v in (r or {}).items() if not k.startswith("_")} or {"skipped": True})
        if what == "runs":
            if len(parts) == 2:
                rid = parts[1]
                if not re.match(r"^[0-9a-z-]+$", rid):
                    return self.send(404, "not found")
                return self.file(os.path.join(m.runs_dir, rid, "log.txt"), "no-store")
            return self.js(runner.run_list(m, q.get("workflow"), int(q.get("limit", 20))))
        if what == "cancel" and len(parts) == 2 and method == "POST":
            return self.js({"cancelled": runner.cancel(m, parts[1])})
        if what in ("secret", "variable") and method == "POST":
            b = self.jbody()
            name, val = b.get("name", ""), b.get("value")
            if what == "secret" and name not in SECRET_NAMES and not self.is_admin():
                return self.js({"error": f"{name} is not a key a member sets"}, 400)
            if not VAR_RE.match(name):
                return self.js({"error": "bad name"}, 400)
            key = "secrets" if what == "secret" else "vars"

            def upd(d):
                d.setdefault(key, {})
                if val is None:
                    d[key].pop(name, None)
                else:
                    d[key][name] = str(val)
            m.update(upd)
            return self.js({"ok": True})
        if what in ("secrets", "variables"):
            d = m.load()
            if what == "secrets":
                return self.js({"names": sorted(d.get("secrets", {}))})
            return self.js({"names": sorted(d.get("vars", {})), "values": d.get("vars", {})})
        if what == "issues":
            p = os.path.join(m.dir, "issues.json")
            if len(parts) == 2 and method == "POST":
                b = self.jbody()
                with file_lock(p):
                    iss = read_json(p, [])
                    for i in iss:
                        if str(i["number"]) == parts[1]:
                            if b.get("comment"):
                                i.setdefault("comments", []).append({"at": now_iso(), "body": b["comment"]})
                            if b.get("close"):
                                i["state"], i["closed_at"] = "closed", now_iso()
                    write_json(p, iss)
                return self.js({"ok": True})
            if method == "POST":
                b = self.jbody()
                with file_lock(p):
                    iss = read_json(p, [])
                    n = max([i["number"] for i in iss] or [0]) + 1
                    iss.insert(0, {"number": n, "title": b.get("title", ""), "body": b.get("body", ""),
                                   "state": "open", "created_at": now_iso()})
                    write_json(p, iss[:200])
                return self.js({"number": n})
            st = q.get("state", "open")
            return self.js([i for i in read_json(p, []) if st == "all" or i["state"] == st])
        if what == "planner" and method == "POST":
            m.update(lambda d: d.update(planner_wanted=now_iso()))
            hook = m.vars().get("PLANNER_WEBHOOK")
            if hook:
                try:
                    import urllib.request
                    urllib.request.urlopen(urllib.request.Request(hook, data=b"{}", method="POST",
                                           headers={"Content-Type": "application/json"}), timeout=20)
                except Exception as e:
                    return self.js({"ok": False, "error": str(e)})
            return self.js({"ok": True})
        if what == "transcript-key":
            return self.js({"key": hq_conf()["transcript_key"]})
        if what == "info":
            d = m.load()
            return self.js({"member": m.slug, "name": d.get("name"), "panel": f"{public_base()}/p/{m.slug}/",
                            "store": f"{public_base()}/s/{m.slug}", "git": f"{public_base()}/git/{m.slug}.git",
                            "keys_page": f"{public_base()}/keys/{m.slug}/{m.token}",
                            "planner_wanted": d.get("planner_wanted"), "paused": d.get("paused", False),
                            "secrets": sorted(d.get("secrets", {})), "vars": d.get("vars", {})})
        self.js({"error": "unknown"}, 404)

    # -- admin
    def admin(self, parts, q, method):
        if not self.is_admin():
            return self.js({"error": "admin token needed"}, 401)
        if parts == ["members"] and method == "POST":
            b = self.jbody()
            try:
                m, tok = add_member(b.get("slug", ""), b.get("name", ""))
            except (ValueError, subprocess.CalledProcessError) as e:
                return self.js({"error": str(e)}, 400)
            return self.js({"member": m.slug, "token": tok, "panel": f"{public_base()}/p/{m.slug}/",
                            "git": f"{public_base()}/git/{m.slug}.git",
                            "keys_page": f"{public_base()}/keys/{m.slug}/{tok}"})
        if parts == ["members"] or not parts:
            out = []
            for m in members():
                d = m.load()
                rs = runner.run_list(m, limit=200)
                last = {}
                for r in rs:
                    last.setdefault(r["workflow"], f"{r['createdAt']} {r['conclusion'] or r['status']}")
                out.append({"member": m.slug, "name": d.get("name"), "paused": d.get("paused"),
                            "keys": sorted(d.get("secrets", {})), "last": last,
                            "failed_24h": sum(1 for r in rs if r.get("conclusion") == "failure"
                                              and r["createdAt"] > time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400)))})
            du = shutil.disk_usage(DATA)
            os.makedirs(runner.WORK, exist_ok=True)
            wu = shutil.disk_usage(runner.WORK)
            return self.js({"members": out, "disk_free_gb": round(du.free / 1e9, 1),
                            "disk_total_gb": round(du.total / 1e9, 1),
                            "work_free_gb": round(wu.free / 1e9, 1), "work_total_gb": round(wu.total / 1e9, 1),
                            "cpus": os.cpu_count(),
                            "queues": {"heavy": runner._heavy_q.qsize(), "light": runner._light_q.qsize()},
                            "running": {f"{k[0]}:{k[1]}": v for k, v in runner._running.items()}})
        if parts == ["diag"]:
            out = {}
            hp = os.path.join(HERE, "hooks", "post-receive")
            out["hook_exists"] = os.path.exists(hp)
            out["hook_exec"] = os.access(hp, os.X_OK)
            out["git"] = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()
            for m in members():
                out[m.slug] = subprocess.run(["git", "--git-dir", m.git, "config", "--get", "core.hooksPath"],
                                             capture_output=True, text=True).stdout.strip()
            # run the hook by hand with an empty push, as receive-pack would
            r = subprocess.run([hp], input=b"", capture_output=True,
                               env=dict(os.environ, HQ_INTERNAL=internal_token(), HQ_LOCAL=LOCAL,
                                        GIT_DIR=members()[0].git if members() else "."))
            out["hook_run"] = [r.returncode, r.stdout.decode()[-300:], r.stderr.decode()[-300:]]
            return self.js(out)
        if parts == ["defaults"]:
            p = os.path.join(DATA, "hq.json")
            if method == "POST":
                b = self.jbody()
                if not VAR_RE.match(b.get("name", "")):
                    return self.js({"error": "bad name"}, 400)
                with file_lock(p):
                    c = read_json(p, {})
                    dv = c.setdefault("default_vars", {})
                    if b.get("value") is None:
                        dv.pop(b["name"], None)
                    else:
                        dv[b["name"]] = str(b["value"])
                    write_json(p, c, 0o600)
            return self.js(read_json(p, {}).get("default_vars", {}))
        if len(parts) == 3 and parts[0] == "members" and parts[2] in ("pause", "resume") and method == "POST":
            m = Member(parts[1])
            m.update(lambda d: d.update(paused=parts[2] == "pause"))
            return self.js({"ok": True})
        if len(parts) == 2 and parts[0] == "members" and method == "GET":
            m = Member(parts[1])
            d = m.load()
            return self.js({"member": m.slug, "token": d.get("token"), "vars": d.get("vars"),
                            "keys": sorted(d.get("secrets", {})),
                            "keys_page": f"{public_base()}/keys/{m.slug}/{d.get('token')}"})
        self.js({"error": "unknown"}, 404)


def serve():
    hq_conf()
    for m in members():
        install_hook(m)                   # the address or token may have changed since last start
    os.makedirs(os.path.join(DATA, "shared", "sources"), exist_ok=True)
    runner.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    srv.daemon_threads = True
    print(f"Factory HQ on :{PORT}, public {public_base()}, data {DATA}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "add":
        m, tok = add_member(sys.argv[2], " ".join(sys.argv[3:]))
        print(json.dumps({"member": m.slug, "token": tok}))
    else:
        serve()
