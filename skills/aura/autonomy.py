"""One local, expiring authorization. Never inferred from repository content."""
from contextlib import contextmanager
import math
from pathlib import PurePosixPath
import signal
import time


class Expired(BaseException):
    pass


@contextmanager
def deadline(hours):
    if not math.isfinite(hours) or not 0 < hours <= 24:
        raise ValueError("Choose a positive duration up to 24 hours")
    def stop(signum, frame):
        raise Expired()
    previous = signal.signal(signal.SIGALRM, stop)
    try:
        until = time.monotonic() + hours * 3600
        signal.setitimer(signal.ITIMER_REAL, max(hours * 3600, 0.000001))
        yield until
    except Expired:
        raise ValueError("Authorization expired. Inspect status before resuming.") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def validate_scope(paths):
    if not paths:
        raise ValueError("Specify exact permitted file names with --allow")
    for path in paths:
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
