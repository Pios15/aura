"""Versioned JSON boundaries. Unversioned state and reports are legacy API 1."""
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from pathlib import Path
import re
from typing import Optional

STATE_VERSION = 1
RESULT_VERSION = 1
TASK_STATES = {"planned", "approved", "running", "review", "rejected", "failed",
               "interrupted", "integrated"}


def add_cached_input(total: Optional[int], usage: dict) -> Optional[int]:
    """Accumulate a subset of validated input counts only when every count is reliable."""
    inputs = usage["input_tokens"]
    cached = usage.get("cached_input_tokens", 0 if inputs == 0 else None)
    if total is None or type(cached) is not int or not 0 <= cached <= inputs:
        return None
    return total + cached


def version(record: dict, expected: int, kind: str) -> int:
    if not isinstance(record, dict):
        raise ValueError(f"Expected a {kind} object")
    n = record.get("schema_version", 0)
    if type(n) is not int or n not in (0, expected):
        raise ValueError(f"Unsupported {kind} version. Use the matching AURA lock.")
    return n


def load_state(path: Path, github: str, epic: int) -> dict:
    state = json.loads(path.read_bytes())
    current = version(state, STATE_VERSION, "workflow")
    if state["github"] != github or state["epic"] != epic:
        raise ValueError("Workflow identity does not match the requested project and epic")
    if not isinstance(state.get("tasks"), dict) or not state["tasks"]:
        raise ValueError("Empty or invalid workflow")
    seen = set()
    for key, task in state["tasks"].items():
        if (not re.fullmatch("[a-z0-9][a-z0-9-]*", key) or not isinstance(task, dict)
                or (current and task.get("id") != key)
                or not isinstance(task.get("state"), str) or task.get("state") not in TASK_STATES
                or not isinstance(task.get("depends"), list)
                or any(not isinstance(dep, str) or dep not in seen for dep in task["depends"])
                or not isinstance(task.get("runs"), list)):
            raise ValueError("Invalid task identity, state or dependencies")
        if any(not isinstance(run, str) or Path(run).name != run or run in ("", ".", "..")
               for run in task["runs"]):
            raise ValueError("Invalid run directory")
        seen.add(key)
    return state


def ambiguous_retry(state: dict, task: dict) -> bool:
    """Old schedulers saved 'approved' between an ambiguous exit and a retry."""
    return (not state.get("schema_version") and task["state"] == "approved"
            and bool(task["runs"]) and task.get("approved_after") != task["runs"][-1])


def read_result(raw: bytes) -> dict:
    result = json.loads(raw)
    if version(result, RESULT_VERSION, "runner result"):
        if result.get("status") == "passed" and (
                result.get("stage") != "verification" or type(result.get("exit_code")) is not int
                or result["exit_code"] != 0):
            raise ValueError("Inconsistent verification result")
    return result


def interrupted_verification(report: dict) -> bool:
    """Only the post-Operator checkpoint can authorize a fresh verifier."""
    return (type(report.get("schema_version")) is int and report["schema_version"] == RESULT_VERSION
            and report.get("stage") == "verification" and "exit_code" not in report
            and report.get("status") in ("running", "interrupted_or_failed")
            and bool(report.get("patch_sha256")))


class Decision(Enum):
    REVIEW = "review"
    RETRY = "approved"
    FAIL = "failed"


@dataclass(frozen=True)
class AttemptResult:
    status: str
    stage: Optional[str]
    exit_code: Optional[int]
    has_patch: bool

    @classmethod
    def load(cls, path: Path, *, base: str, image: str, policy_base: str,
             input_sha256: str) -> "AttemptResult":
        report = read_result(path.read_bytes())
        identity = dict(base=base, image=image, policy_base=policy_base, input_sha256=input_sha256)
        if any(report.get(k) != v for k, v in identity.items()):
            raise ValueError("Attempt report does not match the pinned inputs")
        patch = path.parent / "changes.patch"
        if report["status"] == "passed":
            if (not patch.is_file() or (path.parent / "worker-output.partial").exists()
                    or hashlib.sha256(patch.read_bytes()).hexdigest() != report.get("patch_sha256")):
                raise ValueError("Incomplete or changed candidate")
        return cls(report["status"], report.get("stage"), report.get("exit_code"),
                   "patch_sha256" in report or patch.exists())

    def decision(self, code: int, retries_left: int) -> Decision:
        if code == 0 and self.status == "passed" and self.has_patch:
            return Decision.REVIEW
        if (code == 75 and retries_left > 0 and self.stage == "operator_create"
                and self.status == "container_start_failed" and type(self.exit_code) is int
                and self.exit_code != 0 and not self.has_patch):
            return Decision.RETRY
        return Decision.FAIL
