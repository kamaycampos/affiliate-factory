"""Factory HQ runner: runs the kit's own .github/workflows/*.yml on our server.

The workflow files stay the one description of what a factory does; this file reads
them from the member's main branch at every trigger, so a kit update that changes a
workflow reaches HQ by itself. Supported: schedule, workflow_dispatch, push (branches,
paths), concurrency groups, jobs with needs/if/outputs/env/timeout, strategy.matrix
(list or include), steps with run/shell python|bash, id, if, env, continue-on-error,
GITHUB_OUTPUT / GITHUB_ENV, and the actions checkout, setup-python, cache,
upload-artifact, download-artifact.

Two lanes. HEAVY (clip building, transcription, anything that writes fixed /tmp paths)
runs ONE job at a time on the whole server and owns /tmp. LIGHT (posting, cadence,
updates) runs several at once, each with its own TMPDIR.
"""
import fnmatch
import glob
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import traceback
import uuid

import yaml

from core import (DATA, HERE, LOCAL, Member, members, now_iso, read_json, write_json,
                  file_lock, public_base, git_env_for_jobs)
from expr import interpolate, condition, evaluate, to_str

LIGHT = {"post", "cadence", "kit_update", "check_keys", "shared_manifest", "factory_test"}
SKIP = {"pulse"}                       # HQ's own clock replaces the heartbeat
LIGHT_WORKERS = int(os.environ.get("HQ_LIGHT_WORKERS", "4"))
BIN = os.path.join(HERE, "bin")
WCACHE = os.environ.get("HQ_WCACHE", "/opt/wcache")
KEEP_RUNS = 400

_heavy_q, _light_q = queue.Queue(), queue.Queue()
_state_lock = threading.Lock()
_running = {}        # (slug, group) -> run_id
_pending = {}        # (slug, group) -> run dict (one waiting run per group, newest wins)
_procs = {}          # run_id -> Popen of the step running now (for cancel)
_cancelled = set()   # run ids stopped by hand: no further step or job starts
# Where jobs work (big temporary files). Not the volume: only logs and stored files live there.
WORK = os.environ.get("HQ_WORK") or os.path.join(DATA, "work")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ workflows

def wf_name(fname):
    return os.path.splitext(os.path.basename(fname))[0]


def load_workflow(m, name, ref="main"):
    for ext in (".yml", ".yaml"):
        raw = m.show(ref, f".github/workflows/{name}{ext}")
        if raw is not None:
            wf = yaml.load(raw, Loader=yaml.BaseLoader)    # keep every value a string, like Actions
            if "on" not in wf and True in wf:
                wf["on"] = wf.pop(True)
            return wf
    return None


def list_workflows(m, ref="main"):
    return sorted(wf_name(f) for f in m.ls(ref, ".github/workflows") if f.endswith((".yml", ".yaml")))


def triggers(wf):
    on = wf.get("on") or {}
    if isinstance(on, str):
        return {on: {}}
    if isinstance(on, list):
        return {k: {} for k in on}
    return {k: (v or {}) for k, v in on.items()}


# ------------------------------------------------------------------ cron

def _cron_field(spec, value, lo, hi):
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = map(int, part.split("-"))
        else:
            a = b = int(part)
        if a <= value <= b and (value - a) % step == 0:
            return True
    return False


def cron_match(expr, t):
    mi, h, dom, mon, dow = expr.split()
    wd = (t.tm_wday + 1) % 7                      # cron: Sunday = 0
    day_ok = _cron_field(dom, t.tm_mday, 1, 31)
    dow_ok = _cron_field(dow.replace("7", "0"), wd, 0, 6)
    if dom != "*" and dow != "*":
        day_ok = day_ok or dow_ok
    else:
        day_ok = day_ok and dow_ok
    return (_cron_field(mi, t.tm_min, 0, 59) and _cron_field(h, t.tm_hour, 0, 23)
            and _cron_field(mon, t.tm_mon, 1, 12) and day_ok)


def glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern[i:i + 2] == "**":
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile("^" + out + "$")


def _any(patterns, values):
    pats = patterns if isinstance(patterns, list) else [patterns]
    return any(glob_re(p).match(v) for p in pats for v in values)


# ------------------------------------------------------------------ run records

def _runs_path(m):
    return os.path.join(m.runs_dir, "runs.json")


def record(m, run):
    p = _runs_path(m)
    with file_lock(p):
        runs = read_json(p, [])
        for i, r in enumerate(runs):
            if r["id"] == run["id"]:
                runs[i] = {k: v for k, v in run.items() if not k.startswith("_")}
                break
        else:
            runs.insert(0, {k: v for k, v in run.items() if not k.startswith("_")})
        for old in runs[KEEP_RUNS:]:
            shutil.rmtree(os.path.join(m.runs_dir, old["id"]), ignore_errors=True)
        write_json(p, runs[:KEEP_RUNS])


def run_list(m, workflow=None, limit=20):
    runs = read_json(_runs_path(m), [])
    if workflow:
        w = wf_name(workflow)
        runs = [r for r in runs if r["workflow"] == w]
    return runs[:limit]


# ------------------------------------------------------------------ dispatch

def dispatch(m, name, event="workflow_dispatch", inputs=None, ref="main", payload=None):
    """Queue a workflow run. Returns the run dict, or None when the workflow does not apply."""
    name = wf_name(name)
    if name in SKIP:
        return None
    wf = load_workflow(m, name, ref)
    if not wf:
        raise FileNotFoundError(f"no workflow {name} on {ref}")
    trig = triggers(wf)
    if event not in trig and event != "hq_manual":
        return None
    defaults = {}
    for k, spec in ((trig.get("workflow_dispatch") or {}).get("inputs") or {}).items():
        d = (spec or {}).get("default", "")
        t = (spec or {}).get("type", "string")
        defaults[k] = (str(d).lower() == "true") if t == "boolean" else d
    given = {}
    for k, v in (inputs or {}).items():
        t = (((trig.get("workflow_dispatch") or {}).get("inputs") or {}).get(k) or {}).get("type")
        given[k] = (str(v).lower() == "true") if t == "boolean" else v
    run = {"id": time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6], "workflow": name,
           "event": event, "ref": ref, "inputs": {**defaults, **given}, "status": "queued",
           "conclusion": None, "createdAt": now_iso(), "updatedAt": now_iso(),
           "_payload": payload or {}}
    conc = wf.get("concurrency")
    group = (conc.get("group") if isinstance(conc, dict) else conc) or f"wf:{name}"
    group = to_str(interpolate(str(group), {"github": {"repository": m.repo(), "workflow": name}}))
    key = (m.slug, group)
    run["_key"] = key
    with _state_lock:
        if key in _running:
            old = _pending.get(key)
            if old:
                old["status"], old["conclusion"] = "completed", "cancelled"
                record(m, old)
            _pending[key] = run
            record(m, run)
            return run
        _running[key] = run["id"]
    record(m, run)
    (_light_q if name in LIGHT else _heavy_q).put((m.slug, run))
    return run


def _finish(m, run):
    key = run["_key"]
    nxt = None
    with _state_lock:
        nxt = _pending.pop(key, None)
        if nxt:
            _running[key] = nxt["id"]
        else:
            _running.pop(key, None)
    if nxt:
        (_light_q if nxt["workflow"] in LIGHT else _heavy_q).put((m.slug, nxt))


def cancel(m, run_id):
    _cancelled.add(run_id)
    with _state_lock:
        for key, pend in list(_pending.items()):
            if pend["id"] == run_id:
                _pending.pop(key)
                pend["status"], pend["conclusion"] = "completed", "cancelled"
                record(m, pend)
                return True
    p = _procs.get(run_id)
    if p:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except Exception:
            pass
        return True
    return False


def on_push(m, ref, old, new):
    """A push reached origin.git (from the member's computer, not from a job)."""
    if not ref.startswith("refs/heads/") or set(new) == {"0"}:
        return []
    branch = ref[len("refs/heads/"):]
    if set(old) == {"0"}:
        r = m.git_cmd("diff-tree", "--no-commit-id", "--name-only", "-r", new, check=False)
        r2 = m.git_cmd("diff", "--name-only", "main", new, check=False)
        changed = (r2.stdout or r.stdout).decode().split()
    else:
        changed = m.git_cmd("diff", "--name-only", old, new, check=False).stdout.decode().split()
    started = []
    for name in list_workflows(m, new):
        if name in SKIP:
            continue
        wf = load_workflow(m, name, new) or {}
        push = triggers(wf).get("push")
        if push is None:
            continue
        if push.get("branches") and not _any(push["branches"], [branch]):
            continue
        if push.get("paths") and not _any(push["paths"], changed):
            continue
        r = dispatch(m, name, "push", ref=branch, payload={"ref_name": branch})
        if r:
            started.append(name)
    return started


# ------------------------------------------------------------------ executing one run

class Job:
    def __init__(self, m, run, jid, spec, ctx_base, rundir, heavy):
        self.m, self.run, self.jid, self.spec = m, run, jid, spec
        self.ctx_base, self.rundir, self.heavy = ctx_base, rundir, heavy
        self.outputs, self.result = {}, "skipped"


def _mask(text, secrets):
    for v in secrets.values():
        if v and len(v) >= 6:
            text = text.replace(v, "***")
    return text


def _parse_kv_file(path):
    out = {}
    if not os.path.exists(path):
        return out
    lines = open(path, errors="replace").read().splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)<<(.+)$", ln)
        if m:
            k, delim, buf = m.group(1), m.group(2), []
            i += 1
            while i < len(lines) and lines[i] != delim:
                buf.append(lines[i])
                i += 1
            out[k] = "\n".join(buf)
        elif "=" in ln:
            k, v = ln.split("=", 1)
            out[k.strip()] = v
        i += 1
    return out


def _clear_tmp():
    if os.environ.get("HQ_OWN_TMP") != "1":      # only inside the HQ container, never on a shared computer
        return
    for p in glob.glob("/tmp/*") + glob.glob("/tmp/.[!.]*"):
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
        except Exception:
            pass


def _run_job_instance(job, matrix, logf, secrets, idx):
    m, run = job.m, job.run
    jdir = os.path.join(WORK, m.slug, run["id"], f"{job.jid}{'-' + str(idx) if idx is not None else ''}")
    ws, home, tmp = os.path.join(jdir, "ws"), os.path.join(jdir, "home"), os.path.join(jdir, "tmp")
    for d in (ws, home, tmp):
        os.makedirs(d, exist_ok=True)
    if os.path.isdir(WCACHE):
        os.symlink(WCACHE, os.path.join(home, "wcache"))
    if job.heavy:
        _clear_tmp()
    ctx = dict(job.ctx_base)
    ctx["matrix"] = matrix or {}
    ctx["steps"] = {}
    ctx["job"] = {"status": "success"}
    status = "success"
    started = time.time()
    timeout = float(job.spec.get("timeout-minutes") or 360) * 60
    ref = run["ref"]

    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("HQ_ADMIN", "RAILWAY_")):
            env.pop(k)
    env.update(git_env_for_jobs())
    env.update({
        "HOME": home, "CI": "true", "HQ": "1", "HQ_JOB": run["id"], "HQ_MEMBER": m.slug,
        "HQ_DATA": DATA, "HQ_API": LOCAL, "HQ_TOKEN": m.token or "",
        "PATH": BIN + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
        "GITHUB_REPOSITORY": m.repo(), "GITHUB_WORKSPACE": ws, "GITHUB_REF_NAME": ref,
        "GITHUB_REF": f"refs/heads/{ref}", "GITHUB_RUN_ID": run["id"], "GITHUB_ACTIONS": "true",
        "GITHUB_EVENT_NAME": run["event"], "GITHUB_SERVER_URL": public_base(),
        "GH_TOKEN": "hq", "GH_REPO": m.repo(),
        "STORE_BASE": f"{public_base()}/s/{m.slug}",
        "PANEL_BASE": f"{public_base()}/p/{m.slug}",
        "KT_LOCK_URL": f"{LOCAL}/raw/{m.slug}/main/state/manifest.json",
        "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": os.path.join(HERE, "py") + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
    })
    if not job.heavy:
        env["TMPDIR"] = tmp
    for k, v in (job.ctx_base.get("_wf_env") or {}).items():
        env[k] = to_str(interpolate(v, ctx))
    for k, v in (job.spec.get("env") or {}).items():
        env[k] = to_str(interpolate(v, ctx))

    for n, step in enumerate(job.spec.get("steps") or []):
        name = step.get("name") or step.get("uses") or (step.get("run") or "").strip().split("\n")[0][:60]
        if run["id"] in _cancelled:
            status = "cancelled"
            logf.write("\n!! cancelled by hand\n")
            break
        sid = step.get("id") or f"_{n}"
        ctx["steps"][sid] = {"outputs": {}, "outcome": "skipped", "conclusion": "skipped"}
        try:
            ok_to_run = condition(step.get("if"), ctx, status)
        except Exception as e:
            logf.write(f"!! step if could not be read ({e}); skipped\n")
            ok_to_run = False
        if not ok_to_run:
            logf.write(f"\n--- {name}: skipped\n")
            continue
        left = timeout - (time.time() - started)
        if left <= 0:
            status = "failure"
            logf.write("!! job timed out\n")
            break
        logf.write(f"\n--- {name}\n")
        logf.flush()
        out_file, env_file, sum_file = (os.path.join(jdir, f"{x}_{n}") for x in ("out", "env", "sum"))
        senv = dict(env)
        for k, v in (step.get("env") or {}).items():
            senv[k] = to_str(interpolate(v, ctx))
        senv.update({"GITHUB_OUTPUT": out_file, "GITHUB_ENV": env_file, "GITHUB_STEP_SUMMARY": sum_file})
        rc = 0
        uses = (step.get("uses") or "").split("@")[0]
        w = {k: to_str(interpolate(v, ctx)) for k, v in (step.get("with") or {}).items()}
        try:
            if uses == "actions/checkout":
                r = w.get("ref") or ref
                p = subprocess.run(["git", "clone", "-q", "--branch", r, m.git, ws + ".new"],
                                   capture_output=True, text=True)
                if p.returncode == 0:
                    shutil.rmtree(ws, ignore_errors=True)
                    os.rename(ws + ".new", ws)
                    subprocess.run(["git", "-C", ws, "remote", "set-url", "origin", m.git])
                    subprocess.run(["git", "-C", ws, "fetch", "-q", "--tags", "origin"])
                    logf.write(f"checked out {r} at {subprocess.run(['git','-C',ws,'rev-parse','--short','HEAD'],capture_output=True,text=True).stdout.strip()}\n")
                else:
                    logf.write(p.stderr)
                    rc = 1
            elif uses in ("actions/setup-python", "actions/cache"):
                logf.write("(provided by the HQ image)\n")
            elif uses == "actions/upload-artifact":
                dst = os.path.join(job.rundir, "artifacts", w["name"])
                src = w["path"]
                if os.path.isdir(src):
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                elif os.path.exists(src):
                    os.makedirs(dst, exist_ok=True)
                    shutil.copy2(src, dst)
                else:
                    logf.write(f"no files at {src}; nothing uploaded\n")
                    os.makedirs(dst, exist_ok=True)
                logf.write(f"artifact {w['name']} saved\n")
            elif uses == "actions/download-artifact":
                adir = os.path.join(job.rundir, "artifacts")
                dest = w.get("path") or ws
                names = sorted(os.listdir(adir)) if os.path.isdir(adir) else []
                pat = w.get("pattern") or w.get("name") or "*"
                got = [a for a in names if fnmatch.fnmatch(a, pat)]
                for a in got:
                    if w.get("name") and not w.get("pattern"):
                        shutil.copytree(os.path.join(adir, a), dest, dirs_exist_ok=True)
                    else:
                        shutil.copytree(os.path.join(adir, a), os.path.join(dest, a), dirs_exist_ok=True)
                logf.write(f"{len(got)} artifact(s) into {dest}\n")
            elif uses:
                logf.write(f"!! action {uses} is not supported on HQ\n")
                rc = 1
            elif step.get("run") is not None:
                script = to_str(interpolate(step["run"], ctx))
                shell = step.get("shell") or (job.spec.get("defaults") or {}).get("run", {}).get("shell") or "bash"
                sf = os.path.join(jdir, f"step_{n}.{'py' if shell == 'python' else 'sh'}")
                open(sf, "w").write(script)
                cmd = ["python3", sf] if shell == "python" else ["bash", "--noprofile", "--norc", "-eo", "pipefail", sf]
                cwd = os.path.join(ws, step["working-directory"]) if step.get("working-directory") else ws
                p = subprocess.Popen(cmd, cwd=cwd, env=senv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     start_new_session=True)
                _procs[run["id"]] = p
                killer = threading.Timer(left, lambda: os.killpg(p.pid, signal.SIGKILL))
                killer.start()
                try:
                    for line in iter(p.stdout.readline, b""):
                        logf.write(_mask(line.decode("utf-8", "replace"), secrets))
                        logf.flush()
                    rc = p.wait()
                finally:
                    killer.cancel()
                    _procs.pop(run["id"], None)
        except Exception:
            logf.write(_mask(traceback.format_exc(), secrets))
            rc = 1
        outs = _parse_kv_file(out_file)
        env.update(_parse_kv_file(env_file))
        if os.path.exists(sum_file):
            with open(os.path.join(job.rundir, "summary.md"), "a") as sf_:
                sf_.write(open(sum_file, errors="replace").read() + "\n")
        outcome = "success" if rc == 0 else "failure"
        ctx["steps"][sid] = {"outputs": outs, "outcome": outcome,
                             "conclusion": "success" if (rc == 0 or str(step.get("continue-on-error")).lower() == "true") else "failure"}
        if rc != 0:
            logf.write(f"!! step failed (exit {rc})\n")
            if str(step.get("continue-on-error")).lower() != "true":
                status = "failure"
                ctx["job"]["status"] = "failure"
    # job outputs
    outs = {}
    for k, v in (job.spec.get("outputs") or {}).items():
        try:
            outs[k] = to_str(interpolate(v, ctx, status))
        except Exception:
            outs[k] = ""
    shutil.rmtree(ws, ignore_errors=True)        # disk: the workspace is never needed again
    shutil.rmtree(home, ignore_errors=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if job.heavy:
        _clear_tmp()
    return status, outs


def execute(m, run):
    rundir = os.path.join(m.runs_dir, run["id"])
    os.makedirs(rundir, exist_ok=True)
    run["status"], run["updatedAt"] = "in_progress", now_iso()
    record(m, run)
    heavy = run["workflow"] not in LIGHT
    secrets = m.secrets()
    conclusion = "success"
    with open(os.path.join(rundir, "log.txt"), "a", encoding="utf-8") as logf:
        logf.write(f"=== {run['workflow']} ({run['event']}) on {m.slug}, {run['createdAt']}\n")
        try:
            wf = load_workflow(m, run["workflow"], run["ref"]) or load_workflow(m, run["workflow"])
            ctx_base = {
                "secrets": secrets, "vars": m.vars(), "inputs": run["inputs"],
                "github": {"repository": m.repo(), "token": "hq", "ref_name": run["ref"],
                           "ref": f"refs/heads/{run['ref']}", "event_name": run["event"],
                           "repository_owner": "hq", "workflow": run["workflow"], "run_id": run["id"],
                           "event": {"inputs": run["inputs"], **run.get("_payload", {})}},
                "env": {}, "needs": {}, "_wf_env": wf.get("env") or {},
            }
            jobs = wf.get("jobs") or {}
            done = {}
            order = list(jobs)
            while len(done) < len(jobs):
                progressed = False
                for jid in order:
                    if jid in done:
                        continue
                    spec = jobs[jid] or {}
                    needs = spec.get("needs") or []
                    needs = [needs] if isinstance(needs, str) else needs
                    if any(n not in done for n in needs):
                        continue
                    progressed = True
                    if run["id"] in _cancelled:
                        done[jid] = ("cancelled", {})
                        conclusion = "cancelled"
                        continue
                    ctx = dict(ctx_base)
                    ctx["needs"] = {n: {"result": done[n][0], "outputs": done[n][1]} for n in needs}
                    upstream = "success" if all(done[n][0] in ("success",) for n in needs) else "failure"
                    if any(done[n][0] == "skipped" for n in needs) and upstream == "failure" \
                            and all(done[n][0] in ("success", "skipped") for n in needs):
                        upstream = "skipped"
                    try:
                        go = condition(spec.get("if"), ctx, "success" if upstream == "success" else "failure")
                    except Exception as e:
                        logf.write(f"!! job {jid}: if not readable ({e})\n")
                        go = False
                    if not go:
                        logf.write(f"\n===== job {jid}: skipped\n")
                        done[jid] = ("skipped", {})
                        continue
                    job = Job(m, run, jid, spec, ctx, rundir, heavy)
                    mat = (spec.get("strategy") or {}).get("matrix")
                    combos = [None]
                    if mat is not None:
                        mat = interpolate(mat, ctx) if isinstance(mat, str) else mat
                        if isinstance(mat, dict):
                            inc = mat.get("include")
                            inc = interpolate(inc, ctx) if isinstance(inc, str) else inc
                            keys = {k: (interpolate(v, ctx) if isinstance(v, str) else v)
                                    for k, v in mat.items() if k not in ("include", "exclude")}
                            if keys:
                                combos = [{}]
                                for k, vals in keys.items():
                                    vals = vals if isinstance(vals, list) else [vals]
                                    combos = [{**c, k: v} for c in combos for v in vals]
                            else:
                                combos = []
                            if inc:
                                combos += [dict(x) for x in inc]
                        if not combos:
                            done[jid] = ("skipped", {})
                            logf.write(f"\n===== job {jid}: empty matrix\n")
                            continue
                    results, outs = [], {}
                    for i, combo in enumerate(combos):
                        logf.write(f"\n===== job {jid}{(' ' + json.dumps(combo)) if combo else ''}\n")
                        logf.flush()
                        st, o = _run_job_instance(job, combo, logf, secrets, i if combo is not None else None)
                        results.append(st)
                        outs.update(o)
                        logf.write(f"===== job {jid}: {st}\n")
                    res = "success" if all(r == "success" for r in results) else "failure"
                    done[jid] = (res, outs)
                    if res == "failure":
                        conclusion = "failure"
                if not progressed:
                    raise RuntimeError("jobs wait on each other in a circle")
        except Exception:
            logf.write(_mask(traceback.format_exc(), secrets))
            conclusion = "failure"
    shutil.rmtree(os.path.join(WORK, m.slug, run["id"]), ignore_errors=True)
    if run["id"] in _cancelled:
        conclusion = "cancelled"
        _cancelled.discard(run["id"])
    run["status"], run["conclusion"], run["updatedAt"] = "completed", conclusion, now_iso()
    record(m, run)
    log(f"{m.slug} {run['workflow']} -> {conclusion}")


def _worker(q):
    while True:
        slug, run = q.get()
        m = Member(slug)
        try:
            if run.get("conclusion") == "cancelled":
                continue
            execute(m, run)
        except Exception:
            traceback.print_exc()
        finally:
            _finish(m, run)


# ------------------------------------------------------------------ the clock

def _tick(t):
    for m in members():
        if m.load().get("paused"):
            continue
        try:
            for name in list_workflows(m):
                if name in SKIP:
                    continue
                wf = load_workflow(m, name) or {}
                for s in (triggers(wf).get("schedule") or []):
                    if cron_match(s.get("cron", ""), t):
                        dispatch(m, name, "schedule")
                        break
        except Exception:
            traceback.print_exc()


def prune():
    """Keep the volume from filling (GitHub releases had no limit; our disk has one).
    1. A clip posted more than 14 days ago leaves the store (it lives on the platforms now).
    2. Other stored files nobody refers to (old variants, stories) leave after 30 days.
    Kevin's episodes are never pruned here: the stocker's index would still call them stocked."""
    import calendar
    now = time.time()
    for m in members():
        man = {}
        try:
            raw = m.show("main", "state/manifest.json")
            for c in (json.loads(raw).get("clips", []) if raw else []):
                man[c["file"].replace("/", "--")] = c
        except Exception:
            continue
        d = m.store("media")
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            p = os.path.join(d, n)
            age = now - os.path.getmtime(p)
            c = man.get(n)
            posted = c and c.get("posted_at")
            try:
                posted_ts = calendar.timegm(time.strptime(str(posted)[:19], "%Y-%m-%dT%H:%M:%S")) if posted else None
            except ValueError:
                posted_ts = None
            old_post = posted_ts and now - posted_ts > 14 * 86400
            orphan = c is None and age > 30 * 86400
            if old_post or orphan:
                try:
                    os.unlink(p)
                    log(f"prune {m.slug} media {n}")
                except OSError:
                    pass


def clock():
    last = None
    while True:
        t = time.gmtime()
        stamp = time.strftime("%Y%m%d%H%M", t)
        if stamp != last:
            last = stamp
            _tick(t)
            if t.tm_min == 23:
                try:
                    prune()
                except Exception:
                    traceback.print_exc()
        time.sleep(5)


def recover():
    """After a restart: runs that were mid-flight are marked failed, so nothing hangs 'in progress'.
    Work files of runs that died with the old container are thrown away."""
    shutil.rmtree(WORK, ignore_errors=True)
    for p in glob.glob(os.path.join(DATA, "**", "*.part-upload*"), recursive=True):
        try:
            os.unlink(p)
        except OSError:
            pass
    for m in members():
        for d in glob.glob(os.path.join(m.runs_dir, "*", "*")):
            if os.path.isdir(d) and os.path.basename(d) != "artifacts":
                shutil.rmtree(d, ignore_errors=True)
        for r in read_json(_runs_path(m), []):
            if r.get("status") != "completed":
                r["status"], r["conclusion"], r["updatedAt"] = "completed", "failure", now_iso()
                record(m, r)


def start():
    recover()
    threading.Thread(target=_worker, args=(_heavy_q,), daemon=True, name="heavy").start()
    for i in range(LIGHT_WORKERS):
        threading.Thread(target=_worker, args=(_light_q,), daemon=True, name=f"light{i}").start()
    threading.Thread(target=clock, daemon=True, name="clock").start()
