"""Factory HQ: every Python a job starts sees the CPUs this server may really use.

The container reports the host's CPUs (48) while Railway lets it use 8; a tool that starts one
thread per reported CPU (whisper's -t os.cpu_count()) is then throttled to a crawl. Loaded
automatically because the runner puts this folder on PYTHONPATH."""
import os

_n = 0
try:
    _n = int(os.environ.get("CPU_LIMIT") or 0)
except ValueError:
    _n = 0
if not _n:
    try:
        q, p = open("/sys/fs/cgroup/cpu.max").read().split()
        if q != "max":
            _n = max(1, int(int(q) / int(p)))
    except (OSError, ValueError):
        _n = 0
if _n:
    os.cpu_count = lambda: _n
