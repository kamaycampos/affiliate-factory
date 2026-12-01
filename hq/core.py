"""Factory HQ: where every member's factory lives on our own server.

/data (HQ_DATA)
  hq.json                       admin token, public base URL
  shared/sources/               Kevin's episodes + transcripts, one copy for every member
  members/<slug>/
    member.json                 token, created, vars, secrets (file mode 600)
    origin.git                  the member's factory (bare git repo, branch main)
    store/<tag>/<asset>         what GitHub releases held: media, state (+ member-only sources files)
    runs/runs.json              run history (what `gh run list` and the panel read)
    runs/<id>/                  one folder per run: log.txt, artifacts/, job folders
    issues.json                 alarms the factory raised (was GitHub issues)
"""
import fcntl
import json
import os
import re
import secrets
import subprocess
import threading
import time
from contextlib import contextmanager

DATA = os.environ.get("HQ_DATA", "/data")
HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)                      # this kit checkout (the image's /app)
UPSTREAM = os.environ.get("HQ_UPSTREAM", "https://github.com/kamaycampos/affiliate-factory.git")
PORT = int(os.environ.get("PORT", "8080"))
LOCAL = f"http://127.0.0.1:{PORT}"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}$")
SHARED_SOURCES = os.path.join(DATA, "shared", "sources")
# Files in the "sources" tag that belong to ONE member, never shared (their TikTok token).
MEMBER_ONLY_SOURCES = re.compile(r"^tt_.*")

_lock = threading.RLock()


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}.{threading.get_ident()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


@contextmanager
def file_lock(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def hq_conf():
    p = os.path.join(DATA, "hq.json")
    with file_lock(p):
        c = read_json(p, {})
        if not c.get("admin_token"):
            c["admin_token"] = os.environ.get("HQ_ADMIN_TOKEN") or secrets.token_urlsafe(24)
            c.setdefault("factory_key", secrets.token_hex(32))
            c.setdefault("transcript_key", secrets.token_hex(32))
            write_json(p, c, 0o600)
    if os.environ.get("HQ_ADMIN_TOKEN"):
        c["admin_token"] = os.environ["HQ_ADMIN_TOKEN"]
    return c


def public_base():
    b = os.environ.get("HQ_PUBLIC_URL")
    if not b and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        b = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    return (b or LOCAL).rstrip("/")


class Member:
    def __init__(self, slug):
        if not SLUG_RE.match(slug or ""):
            raise ValueError(f"bad member name {slug!r}")
        self.slug = slug
        self.dir = os.path.join(DATA, "members", slug)
        self.git = os.path.join(self.dir, "origin.git")
        self.json_path = os.path.join(self.dir, "member.json")
        self.runs_dir = os.path.join(self.dir, "runs")

    def exists(self):
        return os.path.exists(self.json_path)

    def load(self):
        return read_json(self.json_path, {})

    def update(self, fn):
        with file_lock(self.json_path):
            m = self.load()
            fn(m)
            write_json(self.json_path, m, 0o600)
            return m

    @property
    def token(self):
        return self.load().get("token")

    def secrets(self):
        s = dict(self.load().get("secrets", {}))
        c = hq_conf()
        # One pair of keys for every member: the shared episode store is encrypted once.
        s["FACTORY_KEY"] = c["factory_key"]
        s["TRANSCRIPT_KEY"] = c["transcript_key"]
        return s

    def vars(self):
        v = dict(hq_conf().get("default_vars", {}))     # HQ-wide defaults; the member's own win
        v.update(self.load().get("vars", {}))
        return v

    def repo(self):
        return f"hq/{self.slug}"

    def store(self, tag):
        if tag == "sources":
            return SHARED_SOURCES
        return os.path.join(self.dir, "store", tag)

    def store_path(self, tag, asset, for_write=False):
        if tag == "sources" and MEMBER_ONLY_SOURCES.match(asset):
            return os.path.join(self.dir, "store", "sources-own", asset)
        return os.path.join(self.store(tag), asset)

    def store_list(self, tag):
        out = {}
        dirs = [self.store(tag)]
        if tag == "sources":
            dirs.append(os.path.join(self.dir, "store", "sources-own"))
        for d in dirs:
            if os.path.isdir(d):
                for n in os.listdir(d):
                    p = os.path.join(d, n)
                    if os.path.isfile(p) and not n.endswith((".lock", ".part-upload")) and ".tmp" not in n:
                        out[n] = p
        return out

    # ---- git helpers (read the member's main without a checkout) ----
    def git_cmd(self, *args, check=True, input=None):
        return subprocess.run(["git", "--git-dir", self.git, *args], capture_output=True,
                              input=input, check=check)

    def show(self, ref, path):
        r = self.git_cmd("show", f"{ref}:{path}", check=False)
        return r.stdout if r.returncode == 0 else None

    def ls(self, ref, path):
        r = self.git_cmd("ls-tree", "--name-only", f"{ref}:{path}", check=False)
        return r.stdout.decode().split() if r.returncode == 0 else []

    def head(self, ref="main"):
        r = self.git_cmd("rev-parse", "--verify", "-q", ref, check=False)
        return r.stdout.decode().strip() or None


def members():
    d = os.path.join(DATA, "members")
    if not os.path.isdir(d):
        return []
    return [Member(s) for s in sorted(os.listdir(d)) if SLUG_RE.match(s) and Member(s).exists()]


def find_member_by_token(token):
    if not token:
        return None
    for m in members():
        t = m.token
        if t and secrets.compare_digest(t, token):
            return m
    return None


def git_env_for_jobs():
    return {"GIT_AUTHOR_NAME": "factory-hq", "GIT_AUTHOR_EMAIL": "factory@hq.local",
            "GIT_COMMITTER_NAME": "factory-hq", "GIT_COMMITTER_EMAIL": "factory@hq.local"}
