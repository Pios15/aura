"""One local, expiring authorization. Never inferred from repository content."""
from contextlib import contextmanager
import fcntl
import json
import math
import re
from typing import Optional
from pathlib import PurePosixPath
import signal
import time


class Expired(BaseException):
    pass


class Cancelled(BaseException):
    pass


@contextmanager
def deadline(hours, cancellation=None):
    if not math.isfinite(hours) or not 0 < hours <= 24:
        raise ValueError("Choose a positive duration up to 24 hours")
    until = time.monotonic() + hours * 3600

    def stop(signum, frame):
        if time.monotonic() >= until:
            raise Expired()
        if cancellation is not None and cancellation.exists():
            raise Cancelled()
        arm()

    def arm():
        remaining = until - time.monotonic()
        seconds = min(0.5, remaining) if cancellation is not None else remaining
        signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.000001))

    previous = signal.signal(signal.SIGALRM, stop)
    try:
        arm()
        yield until
    except Cancelled:
        raise ValueError("Session cancelled. Inspect status before resuming.") from None
    except Expired:
        raise ValueError("Authorization expired. Inspect status before resuming.") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def validate_scope(paths):
    if not isinstance(paths, list) or not paths:
        raise ValueError("Specify exact permitted file names with --allow")
    for path in paths:
        if not isinstance(path, str) or not path.isprintable() or path.startswith("-"):
            raise ValueError("Invalid permitted file name")
        parts = PurePosixPath(path.lower()).parts
        if (not parts or str(PurePosixPath(path)) != path or path.startswith("/")
                or any(c in path for c in "\\*?[]\n\r\0")
                or any(part.startswith((".", "license", "copying", "notice", "agents.",
                                       "dockerfile", "build.gradle", "settings.gradle",
                                       "requirements", "gradlew", "cargo.", "package.",
                                       "pyproject.", "androidmanifest.", "makefile"))
                       or part.endswith((".lock", ".toml", ".gradle", ".pem", ".key"))
                       or part in ("ci", "gradle", "security", "auth", "infra", "adr", "decisions")
                       for part in parts)):
            raise ValueError(f"Protected or invalid autonomous path {path!r}")


def session_paths(tasks: dict, requested: Optional[list[str]]) -> list[str]:
    """Only derive a session boundary from a complete set of scoped approvals."""
    scoped = set()
    for task in tasks.values():
        files = task.get("allowed_files")
        if files is not None:
            validate_scope(files)
            scoped.update(files)
        elif requested is None:
            raise ValueError("Provide --allow or approve every assignment with exact files")
    paths = sorted(scoped) if requested is None else requested
    validate_scope(paths)
    if not scoped.issubset(paths):
        raise ValueError("Session excludes files in an assignment approval")
    return paths


def check_changes(raw, paths):
    """Check actual Git paths and modes, including both sides of renames."""
    fields = raw.rstrip(b"\0").split(b"\0")
    if not raw or len(fields) % 2:
        raise ValueError("Expected a nonempty change inventory")
    for header, path in zip(fields[::2], fields[1::2]):
        old, new = header[1:].split()[:2]
        if (old not in (b"000000", b"100644") or new != b"100644"
                or path.decode("utf-8") not in paths):
            raise ValueError(f"Change outside autonomous authorization {path!r}")


def cancel_path(root, session):
    if not re.fullmatch("[0-9a-f]{32}", session):
        raise ValueError("Invalid session identifier")
    return root / ("cancel-" + session)


@contextmanager
def session_lease(root, session):
    # A separate file lets observers probe liveness without racing the epic lock.
    path = root / ("session-" + session)
    with path.open("xb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)


def active(root, grant):
    if not grant or grant.get("outcome") or grant.get("completed"):
        return False
    try:
        with (root / ("session-" + grant["id"])).open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass
    except BlockingIOError:
        return True
    return False


def waiting(root, state):
    """Project only a live timer for the most recent blocked grant."""
    grant = (state.get("grants") or [{}])[-1]
    if grant.get("outcome") != "blocked":
        return None
    try:
        info = json.loads((root / "wait.json").read_bytes())
        if (info["previous"] != grant["id"] or info["task"] not in state["tasks"]
                or info["action"] not in ("retry", "resume")
                or not isinstance(info["wake"], str)
                or not re.fullmatch("[0-9a-f]{32}", info["id"])
                or not active(root, {"id": "wait-" + info["id"]})):
            return None
        return {key: info[key] for key in ("id", "task", "action", "wake")}
    except (OSError, KeyError, TypeError, ValueError):
        return None


def cancel(root, state):
    grant = (state.get("grants") or [{}])[-1]
    if not active(root, grant):
        grant = waiting(root, state)
        if not grant:
            raise ValueError("No active autonomous session")
    cancel_path(root, grant["id"]).touch(mode=0o600)
    print("Cancellation requested for", grant["id"])


def checkpoint(root, grant):
    if grant and cancel_path(root, grant["id"]).exists():
        raise Cancelled()
