"""Account for reported usage separately from provider quotas and billing."""
import json
from pathlib import Path

import codex_provider
from contracts import add_cached_input, interrupted_verification


def summarize(reports):
    tokens = cached = unknown = 0
    for usage in reports:
        try:
            inputs, outputs = usage["input_tokens"], usage["output_tokens"]
            if any(type(n) is not int or n < 0 for n in (inputs, outputs)):
                raise ValueError("Invalid token usage")
        except (ValueError, KeyError, TypeError):
            unknown += 1
        else:
            cached = add_cached_input(cached, usage)
            tokens += inputs + outputs
    return dict(tokens=tokens, cached_input_tokens=cached, unknown_usage=unknown)


def cached_display(summary):
    cached = summary["cached_input_tokens"]
    return "unknown" if cached is None else f"{cached:,}"


def operator_result(path):
    """Project 0.7.0 checkpoints without ever editing original evidence."""
    try:
        report = json.loads(path.read_bytes())
        if not isinstance(report, dict):
            return {}
        if report.get("status") == "operator_failed" and not report.get("provider_hint"):
            log = path.with_name("worker.log")
            if log.is_file() and not log.is_symlink():
                report["provider_hint"] = codex_provider.failure_hint(log)
        if "usage" not in report and interrupted_verification(report):
            log = path.with_name("worker.log")
            if log.is_file() and not log.is_symlink():
                report["usage"] = codex_provider.token_usage(log)
        return report
    except (OSError, ValueError, RecursionError):
        return {}


def operator_report(attempt):
    path = attempt.get("result")
    return operator_result(Path(path)).get("usage") if isinstance(path, str) else None


def usage_summary(attempts):
    return dict(attempts=len(attempts), estimated_cents=sum(a["cents"] for a in attempts),
                **summarize(operator_report(a) for a in attempts))


def reviewer_usage(state):
    sessions = {entry["id"]: entry.get("usage") for entry in state.get("review_sessions", [])}
    # Prior releases kept a verdict per assignment. One shared review counts once.
    for task in state["tasks"].values():
        for record in task.get("reviews", []):
            sessions.setdefault(record["session"], None)
    return dict(sessions=len(sessions), **summarize(sessions.values()))


def combined_usage(state, operators, reviewers):
    """Across all attempts and grants. The initial threshold is a reference only."""
    total = {key: operators[key] + reviewers[key]
             for key in ("tokens", "unknown_usage")}
    counts = (operators["cached_input_tokens"], reviewers["cached_input_tokens"])
    total["cached_input_tokens"] = None if None in counts else sum(counts)
    grants = state.get("grants", [])
    initial = grants[0].get("session_tokens") if grants else None
    total.update(grants=len(grants), initial_session_threshold=initial,
                 difference_from_initial=initial - total["tokens"]
                 if initial and not total["unknown_usage"] else None)
    return total


def session_usage(state: dict, grant: dict) -> dict:
    key = grant["id"]
    operators = [operator_report(a) for a in state.get("attempts", []) if a.get("grant_id") == key]
    reviews = {r["id"]: r.get("usage") for r in state.get("review_sessions", []) if r.get("grant_id") == key}
    return dict(operators=len(operators), reviews=len(reviews),
                **summarize([*operators, *reviews.values()]))


def check_session_budget(state: dict, grant: dict) -> None:
    limit = grant.get("session_tokens")
    if not limit:
        return
    if grant.get("token_stop"):
        raise ValueError("Session token budget stopped further provider calls")
    usage = session_usage(state, grant)
    if usage["unknown_usage"] or usage["tokens"] >= limit:
        grant["token_stop"] = "missing_usage" if usage["unknown_usage"] else "threshold_reached"
        raise ValueError("Session token threshold reached or usage unavailable. No further provider calls.")
