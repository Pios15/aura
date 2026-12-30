"""Private-state projections for the short CLI. Never emit prompts or raw logs."""
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import autonomy
from contracts import ambiguous_retry, interrupted_verification
from runtime import digest
from usage import combined_usage, operator_result, reviewer_usage, session_usage, summarize, usage_summary

HINTS = {
    "authentication": "check login",
    "model_access": "check model access",
    "quota": "check remaining allowance",
    "rate_limit": "check rate limits",
}


def next_action(task, active, waiting):
    state = task["state"]
    if state == "integrated":
        return "complete"
    if waiting:
        return "wait_for_prerequisites"
    if state in ("failed", "interrupted", "rejected"):
        return "inspect_before_reapproval"
    if state == "planned":
        return "approve"
    if state == "running" or task.get("stage"):
        return "wait" if active else "inspect_or_recover"
    if state == "review":
        verdict = task.get("review", {}).get("verdict")
        if verdict == "blocked":
            return "human_decision"
        if verdict == "changes_requested":
            return "inspect_findings"
        if task.get("blocked"):
            return "inspect_evidence"
        if verdict == "approved":
            return "wait" if active else "accept"
        return "wait" if active else "review"
    if not active and task.get("grant_required"):
        return "auto_with_correct_once" if task["grant_required"] == "correction" else "auto"
    return "wait" if active else "dispatch"


def attempt_reports(root, runs):
    for name in runs:
        run = root / name
        report = operator_result(run / "result.json")
        # Early scoped runs sent even an empty patch to git apply.
        if (report.get("status") == "scope_blocked" and report.get("stage") == "scope"
                and report.get("patch_sha256") == digest(b"")):
            patch = run / "changes.patch"
            if not patch.is_symlink() and patch.is_file() and patch.stat().st_size == 0:
                report = dict(report, status="no_changes")
        yield report


def snapshot(root, state, now=None, *, volume_prefix=None):
    now = now or datetime.now(timezone.utc)
    grant = (state.get("grants") or [{}])[-1]
    wait = autonomy.waiting(root, state)
    active = autonomy.active(root, grant)
    session = None
    if grant:
        status = grant.get("outcome", "completed" if grant.get("completed") else "interrupted")
        session = dict(id=grant["id"], status="running" if active else status,
                       started=grant["started"], draft=grant["draft"], jobs=grant.get("jobs", 1),
                       shared_review=grant.get("shared_review", False))
        if "operator_sandbox" in grant:
            session["operator_sandbox"] = grant["operator_sandbox"]
        if "profile" in grant:
            session["profile"] = grant["profile"]
        if "role_limits" in grant:
            session["role_limits"] = grant["role_limits"]
        if "session_tokens" in grant:
            session.update(usage=session_usage(state, grant), token_threshold=grant["session_tokens"],
                           token_stop=grant.get("token_stop"))
        if active and autonomy.cancel_path(root, grant["id"]).exists():
            session["status"] = "cancelling"
        if grant.get("expires"):
            session["expires"] = grant["expires"]
            if active:
                left = datetime.fromisoformat(grant["expires"]) - now
                session["remaining_seconds"] = max(0, int(left.total_seconds()))
    tasks = {}
    attempt_limit = state.get("limits", {}).get("attempts_per_task", 0)
    for key, task in state["tasks"].items():
        waiting = [dep for dep in task["depends"] if state["tasks"][dep]["state"] != "integrated"]
        stage = task.get("stage", task["state"])
        item = dict(state=task["state"], attempts=len(task["runs"]), waiting_for=waiting,
                    verdict=task.get("review", {}).get("verdict"), blocked=bool(task.get("blocked")),
                    next_action=next_action(task, active, waiting))
        if ambiguous_retry(state, task):
            item.update(blocked=True, next_action="inspect_before_reapproval")
        reports = list(attempt_reports(root, task["runs"]))
        item["operator_usage"] = summarize(report.get("usage") for report in reports)
        item["repeat_usage"] = summarize(report.get("usage") for report in reports[1:])
        if reports:
            result = reports[-1]
            pending = (active and task["state"] == "running" and not task.get("stage")
                       and result.get("status") == "running" and "usage" not in result)
            telemetry = "reported"
            if pending:
                telemetry = "pending"
            elif summarize([result.get("usage")])["unknown_usage"]:
                telemetry = "unavailable"
            item["telemetry"] = telemetry
            item["last_result"] = result.get("status", "unavailable")
            if task["state"] == "failed" and item["last_result"] == "no_changes":
                item["next_action"] = "inspect_empty_patch"
            if (task["state"] in ("failed", "interrupted") and "recheck" not in task
                    and (interrupted_verification(result) or result.get("status") == "verification_failed")):
                item["next_action"] = "inspect_then_reverify"
            if (task["state"] == "review" and not task.get("review") and not active
                    and task.get("allowed_files") and not task.get("stage")):
                item["continuation"] = "resume"
            if (task["state"] == "review" and item["verdict"] == "changes_requested"
                    and task.get("allowed_files") and task.get("run_base") == state["head"]
                    and not active and not task.get("stage")):
                item["continuation"] = "correct"
            if task.get("recheck"):
                item["reverification"] = "passed" if task["state"] in ("review", "integrated", "rejected") else task["state"]
            if task["state"] == "running" and not task.get("stage"):
                stage = result.get("stage", "snapshot")
            if task["state"] == "failed" and result.get("status") == "operator_failed":
                if task.get("allowed_files") and "reuse" not in task and task.get("run_base") == state["head"]:
                    item["continuation"] = "retry"
                hint = result.get("provider_hint")
                if isinstance(hint, str) and hint in HINTS:
                    item["operator_hint"] = hint
                    volume = task.get("volume", "")
                    if volume_prefix and volume.startswith(volume_prefix):
                        slot = volume[len(volume_prefix):]
                        if slot.isascii() and slot.isdecimal() and not slot.startswith("0"):
                            item["slot"] = int(slot)
                    if hint == "authentication":
                        item["next_action"] = "renew_operator_login_then_inspect_retry"
            hint = task.get("review_hint")
            if task["state"] == "review" and isinstance(hint, str) and hint in HINTS:
                item["reviewer_hint"] = hint
                if hint == "authentication":
                    item["next_action"] = "renew_reviewer_login_then_resume"
        if attempt_limit and item["attempts"] >= attempt_limit and task["state"] in ("review", "failed"):
            item["attempt_limit"] = attempt_limit
            if item.get("continuation") in ("correct", "retry"):
                del item["continuation"]
                if item["verdict"] == "changes_requested":
                    item["next_action"] = "task_attempt_limit_reached"
        if wait and wait["task"] == key:
            item.pop("continuation", None)
            item["next_action"] = "wait"
        item["stage"] = stage
        tasks[key] = item
    pub = state.get("publication", {})
    operators = usage_summary(state.get("attempts", []))
    reviewers = reviewer_usage(state)
    return dict(schema=1, reservation_pending=(root / "reservation.json").exists(), github=state["github"], epic=state["epic"], head=state["head"],
                target=state["target"], session=session, active=active, wait=wait, tasks=tasks,
                verification_network=state.get("verification_network", "default"),
                publication=pub.get("url"), publication_pending=bool(pub and not pub.get("url")),
                usage=operators, reviewer_usage=reviewers, combined_usage=combined_usage(state, operators, reviewers),
                token_threshold=state.get("limits", {}).get("tokens_per_epic", 0))


def token_display(usage):
    if usage["unknown_usage"] and not usage["tokens"]:
        return "unknown"
    return f"{usage['tokens']:,}" + (" known" if usage["unknown_usage"] else "")


def render(data):
    lines = [f"Epic {data['epic']} · {data['github']} → {data['target']} · {data['head'][:12]}"]
    if data["verification_network"] == "none":
        lines.append("Verification network disabled")
    if data["reservation_pending"]:
        lines.append("Reservation pending. If interrupted, run aura recover before dispatch.")
    if data.get("wait"):
        wait = data["wait"]
        lines.append(f"Waiting to {wait['action']} {wait['task']} at {wait['wake']} · aura cancel {data['epic']}")
    session = data["session"]
    if session:
        left = session.get("remaining_seconds")
        remaining = f" · {left}s remaining" if left is not None else ""
        lines.append(f"Autonomy {session['status']}{remaining} · up to {session['jobs']} concurrent")
        if "operator_sandbox" in session:
            lines.append("Operator sandbox " + session["operator_sandbox"]["name"])
        if "profile" in session:
            lines.append(f"Profile {session['profile']['name']} · {session['profile']['minutes']} minutes")
        if "usage" in session:
            usage = session["usage"]
            ceiling = session["token_threshold"]
            limit = f" of {ceiling:,}" if ceiling else ""
            lines.append(f"Session {token_display(usage)}{limit} reported tokens across both roles"
                         f" · {usage['unknown_usage']} unmetered")
            if session["token_stop"]:
                lines.append("Session stopped new provider calls · " + session["token_stop"].replace("_", " "))
    for key, task in data["tasks"].items():
        parts = [key, task["stage"], f"{task['attempts']} attempts"]
        if task.get("attempt_limit"):
            parts.append(f"Operator limit reached ({task['attempt_limit']} per task)")
        if task["attempts"]:
            usage = task["operator_usage"]
            if task["telemetry"] != "reported":
                parts.append("latest usage " + task["telemetry"])
            if usage["tokens"] or not usage["unknown_usage"]:
                parts.append(f"{usage['tokens']:,} reported Operator tokens")
            if task["attempts"] > 1:
                repeat = task["repeat_usage"]
                parts.append(f"{token_display(repeat)} after first attempt")
            if usage["unknown_usage"]:
                parts.append(f"{usage['unknown_usage']} unmetered")
        for role in ("operator", "reviewer"):
            hint = task.get(role + "_hint")
            if hint:
                parts.append(role.title() + " · " + HINTS[hint])
                if hint == "authentication":
                    if role == "reviewer":
                        parts.append("aura login --reviewer")
                    elif task.get("slot"):
                        parts.append(f"aura login --slot {task['slot']}")
        if task.get("reverification"):
            parts.append("reverification " + task["reverification"])
        if task["verdict"]:
            parts.append(task["verdict"])
        if task["blocked"]:
            parts.append("blocked")
        if task["state"] == "failed":
            parts.append(task.get("last_result", "unavailable"))
        if task["waiting_for"]:
            parts.append("waiting for " + ", ".join(task["waiting_for"]))
        elif task["next_action"] not in ("wait", "complete"):
            parts.append(task["next_action"].replace("_", " "))
        lines.append("  ".join(parts))
        if task.get("continuation"):
            lines.append(f"  Preview with aura {task['continuation']} {data['epic']} {key} --profile standard")
        if task["next_action"] == "inspect_empty_patch":
            lines.append("  Operator produced no changes. Inspect worker.log and run aura doctor --full.")
        if task["next_action"] == "inspect_then_reverify":
            lines.append(f"  After inspection run aura reverify {data['epic']} {key}")
    usage = data["usage"]
    lines.append(f"Operators {token_display(usage)} tokens · {usage['cached_input_tokens']:,} cached input"
                 f" · {usage['unknown_usage']} unmetered · {usage['estimated_cents']} estimated cents")
    if data["token_threshold"]:
        remaining = max(0, data["token_threshold"] - usage["tokens"])
        lines.append("Further waves blocked by missing usage" if usage["unknown_usage"]
                     else f"{remaining:,} remaining before next wave check")
    reviews = data["reviewer_usage"]
    if reviews["sessions"]:
        lines.append(f"Reviewers {token_display(reviews)} tokens · {reviews['cached_input_tokens']:,} cached input"
                     f" · {reviews['sessions']} sessions · {reviews['unknown_usage']} unmetered")
    total = data["combined_usage"]
    lines.append(f"All grants · {token_display(total)} tokens · {total['unknown_usage']} unmetered")
    if total["difference_from_initial"] is not None:
        lines.append(f"Initial session threshold minus cumulative usage: {total['difference_from_initial']:,}"
                     " (reference only)")
    if data["publication"]:
        lines.append(data["publication"])
    elif data["publication_pending"]:
        lines.append("Publication unresolved. Check remote branch and PR before retrying.")
    return "\n".join(lines)


def display(root, *, watch=False, interval=2, machine=False, volume_prefix=None):
    """Emit snapshots on change. End when the monitored session releases its lease."""
    previous = None
    while True:
        state = json.loads((root / "state.json").read_bytes())
        data = snapshot(root, state, volume_prefix=volume_prefix)
        line = json.dumps(data, sort_keys=True) if machine else render(data)
        if line != previous:
            print(line, flush=True)
            previous = line
        if not watch or not (data["active"] or data["wait"]):
            return
        time.sleep(interval)


def list_epics(directory, github, machine=False):
    """Discover only live project directories, excluding archives and raw evidence."""
    epics = []
    for path in directory.glob("*/state.json"):
        if len(path.parent.name) != 64 or path.parent.is_symlink() or path.is_symlink():
            continue
        try:
            state = json.loads(path.read_bytes())
            if state["github"] != github:
                continue
            key = f"workflow:{github}:{state['epic']}"
            if digest(key.encode()) != path.parent.name:
                continue
            tasks = list(state["tasks"].values())
            grants = state.get("grants") or [{}]
            epics.append(dict(epic=state["epic"], created=state["created"], target=state["target"],
                              active=autonomy.active(path.parent, grants[-1]),
                              waiting=bool(autonomy.waiting(path.parent, state)), tasks=len(tasks),
                              integrated=sum(t["state"] == "integrated" for t in tasks),
                              publication=state.get("publication", {}).get("url")))
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            # A concurrent archive or unrelated workflow must not break discovery.
            continue
    epics.sort(key=lambda item: item["created"], reverse=True)
    if machine:
        print(json.dumps(dict(schema=1, github=github, epics=epics)))
    elif not epics:
        print("No current epics for", github)
    else:
        for item in epics:
            activity = "running" if item["active"] else "waiting" if item["waiting"] else "idle"
            print(f"{item['epic']}  {activity}  {item['integrated']}/{item['tasks']} integrated"
                  f"  {item['target']}  {item['publication'] or ''}".rstrip())
