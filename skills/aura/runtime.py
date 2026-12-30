"""Private state, local daemon discovery and bounded subprocess output (Linux)."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import fcntl
import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    entry = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            entry.update(chunk)
    return entry.hexdigest()


def state_dir():
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "aura"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError(f"Expected a private state directory at {root}")
    return root


@contextmanager
def claims(*keys):
    with ExitStack() as stack:
        handles = []
        for key in sorted(set(keys)):
            handle = stack.enter_context((state_dir() / (digest(key.encode()) + ".lock")).open("a+b"))
            handles.append(handle.fileno())
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another process holds the assignment, volume or plan claim") from None
        yield tuple(handles)


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(value, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def output(*args):
    return subprocess.check_output(args, text=True, timeout=30).strip()


def local_docker():
    context = os.environ.get("DOCKER_CONTEXT")
    endpoint = os.environ.get("DOCKER_HOST")
    if context or not endpoint:
        context = context or output("docker", "context", "show")
        endpoint = output("docker", "context", "inspect", "--format",
                          "{{.Endpoints.docker.Host}}", "--", context)
    if not re.fullmatch(r"unix:///[^?#\s]+", endpoint):
        raise ValueError("A local Unix socket is required for Docker")
    cmd = ["docker", "--host", endpoint]
    options = json.loads(output(*cmd, "info", "--format", "{{json .SecurityOptions}}"))
    if "name=rootless" not in options:
        raise ValueError("Select a rootless Docker daemon")
    return cmd


def image_id(docker, image):
    value = output(*docker, "image", "inspect", "--format", "{{.Id}}", "--", image)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError("Expected an immutable local Docker image ID")
    return value


def bounded(cmd, source, stdout, stderr, timeout, limit):
    deadline = time.monotonic() + timeout
    total = 0
    with subprocess.Popen(cmd, stdin=source, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ, stdout)
                selector.register(proc.stderr, selectors.EVENT_READ, stderr)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not (events := selector.select(remaining)):
                        raise TimeoutError("Stage exceeded its wall-clock deadline")
                    for key, _ in events:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        if total > limit:
                            raise ValueError("Stage exceeded its output byte limit")
                        key.data.write(chunk)
            return proc.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            # A CLI wrapper may leave its real worker holding the pipes.
            # Only signal the session created for this invocation.
            try:
                if proc.returncode is None:
                    os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise


EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
LIMIT_DEFAULTS = {
    "stage_seconds": 3600, "max_bytes": 128 * 1024**2,
    "attempts_per_task": 0, "attempts_per_epic": 0, "attempts_per_day": 0,
    "tokens_per_epic": 0, "tokens_per_day": 0,
    "attempt_cost_cents": 0, "epic_budget_cents": 0, "daily_budget_cents": 0,
}
DISPATCH_DEFAULTS = {"jobs": 2, "retries": 0}


def model_options(parser):
    parser.add_argument("--model")
    parser.add_argument("--reasoning-effort", choices=EFFORTS)


def validate_role(role, values):
    model = values["model"]
    if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model):
        raise ValueError(f"Invalid {role} model ID")
    if values["reasoning_effort"] not in EFFORTS:
        raise ValueError(f"Invalid {role} reasoning_effort")


def project_config(repo):
    path = repo / ".aura/config.json"
    config = {
        "coordinator": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        "simple_operator": {"model": "gpt-6.1-sol", "reasoning_effort": "low"},
        "operator": {"model": "gpt-6.2-sol", "reasoning_effort": "medium"},
        "reviewer": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        "dispatch": DISPATCH_DEFAULTS.copy(),
        "verification": {"network": "default"},
        "profiles": {},
        "limits": LIMIT_DEFAULTS.copy(),
    }
    try:
        custom = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return config
    except ValueError as error:
        raise ValueError(f"Invalid {path}: {error}") from error
    if not isinstance(custom, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    for section, values in custom.items():
        if section not in config or not isinstance(values, dict):
            raise ValueError(f"Invalid section {section} in {path}")
        if section == "profiles":
            import profiles
            for name, profile in values.items():
                profiles.validate(name, profile)
            config[section] = values
            continue
        unknown = values.keys() - config[section].keys()
        if unknown:
            raise ValueError(f"Unknown {section} settings in {path}: {sorted(unknown)}")
        config[section].update(values)
        if section in ("coordinator", "operator", "simple_operator", "reviewer"):
            validate_role(section, config[section])
    for key, minimum, maximum in (("jobs", 1, 16), ("retries", 0, 5)):
        value = config["dispatch"][key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"dispatch.{key} must be an integer from {minimum} to {maximum}")
    if config["verification"]["network"] not in ("default", "none"):
        raise ValueError("verification.network must be default or none")
    limits = config["limits"]
    for key, value in limits.items():
        minimum = 1 if key in ("stage_seconds", "max_bytes") else 0
        if type(value) is not int or value < minimum:
            raise ValueError(f"Invalid limits.{key}")
    if (limits["epic_budget_cents"] or limits["daily_budget_cents"]) and not limits["attempt_cost_cents"]:
        raise ValueError("Cost budgets require a positive attempt_cost_cents estimate")
    return config


def role_settings(config, role, args):
    settings = config[role].copy()
    for key in settings:
        override = getattr(args, key)
        if override is not None:
            settings[key] = override
    validate_role(role, settings)
    return settings


def worker_flags(settings):
    if settings is None:
        return ["--inherit-worker-config"]
    return ["--model", settings["model"], "--reasoning-effort", settings["reasoning_effort"]]


def codex_flags(settings):
    """Compatibility entry point for API 1 adapters."""
    from codex_provider import codex_flags as flags
    return flags(settings)
