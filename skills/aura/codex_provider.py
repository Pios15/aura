"""Codex command construction, structured replies and advisory usage events."""
import json
import re
from pathlib import Path
import tempfile
from typing import Optional

from contracts import add_cached_input
from runtime import bounded, save

NAME = "codex"


def codex_flags(settings: Optional[dict]) -> list[str]:
    if settings is None:
        return []
    return ["--model", settings["model"], "-c",
            "model_reasoning_effort=" + json.dumps(settings["reasoning_effort"])]


def operator_command(settings: Optional[dict], *, isolated: bool) -> list[str]:
    cmd = ["codex", *codex_flags(settings), "--sandbox", "workspace-write",
           "--ask-for-approval", "never", "exec", "--json"]
    if isolated:
        cmd.extend(["--ignore-user-config", "--ignore-rules", "-c",
                    "sandbox_workspace_write.network_access=false"])
    return [*cmd, "-"]


def interactive_command(settings: dict, role: str, prompt: str) -> list[str]:
    cmd = ["codex", *codex_flags(settings)]
    if role == "reviewer":
        return [*cmd, "--sandbox", "read-only", "$aura-review " + prompt]
    return [*cmd, "$aura " + prompt]


def token_usage(log: Path) -> Optional[dict]:
    """Codex JSONL events share stderr with diagnostics. Missing events mean unknown usage."""
    totals = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    turns = 0
    with log.open("rb") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict) or event.get("type") != "turn.completed":
                continue
            usage = event.get("usage")
            if not isinstance(usage, dict):
                return None
            if any(type(usage.get(key)) is not int or usage[key] < 0
                   for key in ("input_tokens", "output_tokens")):
                return None
            turns += 1
            totals["input_tokens"] += usage["input_tokens"]
            totals["output_tokens"] += usage["output_tokens"]
            totals["cached_input_tokens"] = add_cached_input(totals["cached_input_tokens"], usage)
    return totals if turns else None


def structured_review(root: Path, settings: dict, session: str, prompt: str,
                      schema: dict, seconds: int, limit: int) -> dict:
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        spec = Path(tmp) / "schema.json"
        answer = Path(tmp) / "answer.json"
        save(spec, schema)
        cmd = ["codex", *codex_flags(settings), "--sandbox", "read-only", "--ask-for-approval",
               "never", "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
               "--skip-git-repo-check", "--cd", str(root), "--output-schema", str(spec),
               "--output-last-message", str(answer), "-"]
        with tempfile.TemporaryFile() as source, (root / ("review-" + session + ".log")).open("wb") as log:
            source.write(prompt.encode())
            source.seek(0)
            if bounded(cmd, source, log, log, seconds, limit):
                raise ValueError("Reviewer failed. Candidate retained for a fresh review.")
        if answer.stat().st_size > min(limit, 1024 * 1024):
            raise ValueError("Oversized review")
        return json.loads(answer.read_bytes())


def failure_hint(log: Path) -> Optional[str]:
    """Map terminal diagnostics to private, advisory categories. Never drive retries."""
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 65536))
            lines = stream.read(65536).splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            if not line.lower().startswith((b"error:", b"error ")):
                continue
            message = line.decode(errors="replace").lower()
        else:
            if not isinstance(event, dict) or event.get("type") not in ("error", "turn.failed"):
                continue
            error = event.get("error", event)
            if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                continue
            message = error["message"].lower()
        unauthorized = re.search(r"\b401\b", message) and any(
            word in message for word in ("unauthorized", "http", "status"))
        if unauthorized or any(s in message for s in ("refresh token", "token expired",
                                                       "authentication failed", "please log in", "not logged in")):
            return "authentication"
        if "model" in message and any(s in message for s in (
                "not supported", "unsupported", "does not exist", "do not have access", "model_not_found")):
            return "model_access"
        if any(s in message for s in ("usage limit", "insufficient_quota", "quota exceeded")):
            return "quota"
        if "rate limit" in message or "429 too many requests" in message:
            return "rate_limit"
    return None
