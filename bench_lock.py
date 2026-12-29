#!/usr/bin/env python3
"""Process-wide exclusive lock serialising ipcbench runs.

Every entry point (runner.py, oneshot.py, scripts/run_target.sh) shares one
OS-level advisory lock (fcntl.flock) on ``results/.bench.lock``.  The lock
file is NEVER unlinked: unlinking a lock file while another process holds it
lets a third process create a new inode and acquire an independent second
lock.

Child-process convention: a process that acquired the lock exports
``BENCH_LOCK_HELD=1`` to its children.  Children must call
``skip_if_inherited()`` and must NOT try to acquire the lock again (flock is
not inherited across exec; the ancestor holds it for the whole chain).

The lock path defaults to ``<repo>/results/.bench.lock`` and can be overridden
with the ``BENCH_LOCK_PATH`` environment variable (used by tests).
"""
import errno
import fcntl
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK_PATH = os.path.join(HERE, "results", ".bench.lock")
ENV_HELD = "BENCH_LOCK_HELD"
ENV_LOCK_PATH = "BENCH_LOCK_PATH"


class LockBusy(RuntimeError):
    """Raised when another process already holds the bench lock."""

    def __init__(self, path, holder=None):
        self.path = path
        self.holder = holder if isinstance(holder, dict) else {}
        super().__init__(format_busy_message(path, self.holder))


def lock_path(path=None):
    """Explicit path if given, else $BENCH_LOCK_PATH, else the repo default."""
    if path:
        return path
    return os.environ.get(ENV_LOCK_PATH) or LOCK_PATH


def skip_if_inherited():
    """True when an ancestor already holds the bench lock (BENCH_LOCK_HELD=1)."""
    return os.environ.get(ENV_HELD) == "1"


def read_holder(path=None):
    """Return holder metadata dict written by acquire(), or None."""
    p = lock_path(path)
    try:
        with open(p, "r", errors="replace") as f:
            raw = f.read()
    except OSError:
        return None
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    candidates = []
    if lines:
        candidates.append(lines[-1])  # shell appends one JSON line per holder
    if raw.strip():
        candidates.append(raw.strip())
    for text in candidates:
        try:
            obj = json.loads(text)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def format_busy_message(path, holder=None):
    holder = holder if isinstance(holder, dict) else {}
    pid = holder.get("pid")
    cmd = holder.get("cmdline") or holder.get("prog")
    ts = holder.get("ts")
    parts = []
    if pid is not None:
        parts.append(f"pid {pid}")
    if cmd:
        parts.append(str(cmd))
    if ts:
        parts.append(f"since {ts}")
    detail = f" (held by {', '.join(parts)})" if parts else " (held by another process)"
    return f"bench lock busy: {path}{detail}"


def _current_metadata():
    argv = list(sys.argv)
    prog = os.path.basename(argv[0]) if argv and argv[0] else ""
    return {
        "pid": os.getpid(),
        "prog": prog,
        "argv": argv,
        "cmdline": " ".join(argv),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "ts_unix": time.time(),
    }


def _write_holder(fd, meta):
    data = (json.dumps(meta, ensure_ascii=False) + "\n").encode("utf-8")
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if n <= 0:
            break
        view = view[n:]


def acquire(path=None):
    """Acquire the exclusive non-blocking bench lock and return its fd.

    Creates the lock file (0644, parent dir created) if needed.  Raises
    LockBusy with holder metadata when another process holds it.  Never
    unlinks the lock file.
    """
    p = lock_path(path)
    parent = os.path.dirname(os.path.abspath(p))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(p, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        busy_errnos = (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
        if isinstance(e, BlockingIOError) or e.errno in busy_errnos:
            raise LockBusy(p, read_holder(p)) from None
        raise
    try:
        _write_holder(fd, _current_metadata())
    except OSError:
        pass  # metadata is best-effort; the lock itself is held
    return fd


def release(fd):
    """Release the lock by closing its fd (the OS drops the flock)."""
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def is_held(path=None):
    """Probe the lock without relying on /proc; never creates the lock file."""
    p = lock_path(path)
    try:
        fd = os.open(p, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return True
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)
