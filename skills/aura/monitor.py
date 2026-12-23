"""Private-state projections for the short CLI. Never emit prompts or raw logs."""
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import autonomy

HINTS = {
    "authentication": "check login",
    "model_access": "check model access",
    "quota": "check remaining allowance",
    "rate_limit": "check rate limits",
}


def summarize(reports):
    tokens = cached = unknown = 0
    for usage in reports:
        try:
            inputs, outputs = usage["input_tokens"], usage["output_tokens"]
            reused = usage.get("cached_input_tokens", 0)
            if any(type(n) is not int or n < 0 for n in (inputs, outputs, reused)):
                raise ValueError("Invalid token usage")
        except (ValueError, KeyError, TypeError):
            unknown += 1
        else:
            cached += reused
            tokens += inputs + outputs
    return dict(tokens=tokens, cached_input_tokens=cached, unknown_usage=unknown)


def usage_summary(attempts):
    def reports():
        for attempt in attempts:
            try:
                yield json.loads(Path(attempt["result"]).read_bytes())["usage"]
            except (FileNotFoundError, ValueError, KeyError, TypeError):
                yield None

    return dict(attempts=len(attempts), estimated_cents=sum(a["cents"] for a in attempts),
                **summarize(reports()))


def reviewer_usage(state):
    sessions = {entry["id"]: entry.get("usage") for entry in state.get("review_sessions", [])}
    # Prior releases kept a verdict per assignment. One shared review counts once.
    for task in state["tasks"].values():
        for record in task.get("reviews", []):
            sessions.setdefault(record["session"], None)
    return dict(sessions=len(sessions), **summarize(sessions.values()))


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
        try:
            data = json.loads((root / name / "result.json").read_bytes())
        except (FileNotFoundError, ValueError):
            data = {}
        yield data if isinstance(data, dict) else {}


def snapshot(root, state, now=None):
    now = now or datetime.now(timezone.utc)
    grant = (state.get("grants") or [{}])[-1]
    active = autonomy.active(root, grant)
    session = None
    if grant:
        status = grant.get("outcome", "completed" if grant.get("completed") else "interrupted")
        session = dict(id=grant["id"], status="running" if active else status,
                       started=grant["started"], draft=grant["draft"], jobs=grant.get("jobs", 1),
                       shared_review=grant.get("shared_review", False))
        if active and autonomy.cancel_path(root, grant["id"]).exists():
            session["status"] = "cancelling"
        if grant.get("expires"):
            session["expires"] = grant["expires"]
            if active:
                left = datetime.fromisoformat(grant["expires"]) - now
                session["remaining_seconds"] = max(0, int(left.total_seconds()))
    tasks = {}
    for key, task in state["tasks"].items():
        waiting = [dep for dep in task["depends"] if state["tasks"][dep]["state"] != "integrated"]
        stage = task.get("stage", task["state"])
        item = dict(state=task["state"], attempts=len(task["runs"]), waiting_for=waiting,
                    verdict=task.get("review", {}).get("verdict"), blocked=bool(task.get("blocked")),
                    next_action=next_action(task, active, waiting))
        reports = list(attempt_reports(root, task["runs"]))
        item["operator_usage"] = summarize(report.get("usage") for report in reports)
        item["repeat_usage"] = summarize(report.get("usage") for report in reports[1:])
        if reports:
            result = reports[-1]
            item["last_result"] = result.get("status", "unavailable")
            if task.get("recheck"):
                item["reverification"] = "passed" if task["state"] in ("review", "integrated", "rejected") else task["state"]
            if task["state"] == "running" and not task.get("stage"):
                stage = result.get("stage", "snapshot")
            if task["state"] == "failed" and result.get("status") == "operator_failed":
                hint = result.get("provider_hint")
                if isinstance(hint, str) and hint in HINTS:
                    item["operator_hint"] = hint
            hint = task.get("review_hint")
            if task["state"] == "review" and isinstance(hint, str) and hint in HINTS:
                item["reviewer_hint"] = hint
        item["stage"] = stage
        tasks[key] = item
    pub = state.get("publication", {})
    return dict(schema=1, reservation_pending=(root / "reservation.json").exists(), github=state["github"], epic=state["epic"], head=state["head"],
                target=state["target"], session=session, active=active, tasks=tasks,
                publication=pub.get("url"), publication_pending=bool(pub and not pub.get("url")),
                usage=usage_summary(state.get("attempts", [])), reviewer_usage=reviewer_usage(state),
                token_threshold=state.get("limits", {}).get("tokens_per_epic", 0))


def render(data):
    lines = [f"Epic {data['epic']} · {data['github']} → {data['target']} · {data['head'][:12]}"]
    if data["reservation_pending"]:
        lines.append("Reservation pending. If interrupted, run aura recover before dispatch.")
    session = data["session"]
    if session:
        left = session.get("remaining_seconds")
        remaining = f" · {left}s remaining" if left is not None else ""
        lines.append(f"Autonomy {session['status']}{remaining} · up to {session['jobs']} concurrent")
    for key, task in data["tasks"].items():
        parts = [key, task["stage"], f"{task['attempts']} attempts"]
        if task["attempts"]:
            usage = task["operator_usage"]
            parts.append(f"{usage['tokens']:,} reported Operator tokens")
            if task["attempts"] > 1:
                repeat = task["repeat_usage"]
                parts.append(f"{repeat['tokens']:,} after first attempt")
            if usage["unknown_usage"]:
                parts.append(f"{usage['unknown_usage']} unmetered")
        for role in ("operator", "reviewer"):
            hint = task.get(role + "_hint")
            if hint:
                parts.append(role.title() + " · " + HINTS[hint])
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
    usage = data["usage"]
    lines.append(f"Operators {usage['tokens']:,} tokens · {usage['cached_input_tokens']:,} cached input"
                 f" · {usage['unknown_usage']} unmetered · {usage['estimated_cents']} estimated cents")
    if data["token_threshold"]:
        remaining = max(0, data["token_threshold"] - usage["tokens"])
        lines.append("Further waves blocked by missing usage" if usage["unknown_usage"]
                     else f"{remaining:,} remaining before next wave check")
    reviews = data["reviewer_usage"]
    if reviews["sessions"]:
        lines.append(f"Reviewers {reviews['tokens']:,} tokens · {reviews['cached_input_tokens']:,} cached input"
                     f" · {reviews['sessions']} sessions · {reviews['unknown_usage']} unmetered")
    if data["publication"]:
        lines.append(data["publication"])
    elif data["publication_pending"]:
        lines.append("Publication unresolved. Check remote branch and PR before retrying.")
    return "\n".join(lines)


def display(root, *, watch=False, interval=2, machine=False):
    """Emit snapshots on change. End when the monitored session releases its lease."""
    previous = None
    while True:
        state = json.loads((root / "state.json").read_bytes())
        data = snapshot(root, state)
        line = json.dumps(data, sort_keys=True) if machine else render(data)
        if line != previous:
            print(line, flush=True)
            previous = line
        if not watch or not data["active"]:
            return
        time.sleep(interval)


def list_epics(directory, github, machine=False):
    """Discover only live project directories, excluding archives and raw evidence."""
    from runtime import digest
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
                              active=autonomy.active(path.parent, grants[-1]), tasks=len(tasks),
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
            activity = "running" if item["active"] else "idle"
            print(f"{item['epic']}  {activity}  {item['integrated']}/{item['tasks']} integrated"
                  f"  {item['target']}  {item['publication'] or ''}".rstrip())
