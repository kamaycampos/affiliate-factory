"""Where this factory's stored files and panel live (Factory HQ, 30 Nov 2026).

On Factory HQ the runner sets STORE_BASE and PANEL_BASE; on the member's computer the
committed hq.json says the same. Without either, the old GitHub addresses are used, so
a copy that still runs on GitHub keeps working unchanged.
"""
import json
import os

ROOT = os.path.dirname(os.path.abspath(__file__))


def conf():
    try:
        return json.load(open(os.path.join(ROOT, "hq.json")))
    except (OSError, ValueError):
        return {}


def store_base(repo):
    """<base>/<tag>/<asset> is a stored file's public address."""
    b = os.environ.get("STORE_BASE") or conf().get("store")
    return (b or f"https://github.com/{repo}/releases/download").rstrip("/")


def store_url(repo, tag, asset):
    return f"{store_base(repo)}/{tag}/{asset}"


def panel_url(repo):
    b = os.environ.get("PANEL_BASE") or (conf().get("panel") or "").rstrip("/")
    if b:
        return b + "/"
    owner, _, name = repo.partition("/")
    return f"https://{owner.lower()}.github.io/{name}/"


def on_hq():
    return bool(os.environ.get("STORE_BASE") or conf().get("store"))


def gh():
    """The `gh` this factory talks to: Factory HQ's own when connected, else GitHub's."""
    own = os.path.join(ROOT, "hq", "bin", "gh")
    return own if (conf().get("hq") and os.path.exists(own)) else "gh"
