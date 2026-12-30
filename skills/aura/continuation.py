"""One-task continuation receipts. Preview never dispatches, publishes or grants execution."""
from dataclasses import asdict
import json

from operator_sandbox import check_receipt
from contracts import read_result
from runtime import digest, file_digest
from usage import combined_usage, reviewer_usage, summarize, usage_summary


def failed_operator(root, state, task, assignment):
    """Match a terminal Operator failure to an approved attempt, never infer cost."""
    run = root / task["runs"][-1]
    result = run / "result.json"
    for name in ("result.json", "assignment.md", "worker.log", "worker-output.partial", "base.txt"):
        if run.is_symlink() or (run / name).is_symlink() or not (run / name).is_file():
            raise ValueError("Missing or unsafe Operator evidence")
    raw = result.read_bytes()
    report = read_result(raw)
    check_receipt(state, report)
    expected = dict(schema_version=1, status="operator_failed", stage="operator",
                    input_sha256=digest(assignment), base=state["head"], policy_base=state["base"],
                    image=state["image"], requested_worker=task.get("worker", state["worker"]),
                    verification_network=state["verification_network"])
    attempts = [a for a in state["attempts"] if a["result"] == str(result)]
    if len(attempts) != 1:
        raise ValueError("Missing or ambiguous Operator reservation")
    if "grant_id" in attempts[0]:
        prior = [g for g in state["grants"] if g["id"] == attempts[0]["grant_id"]]
        if (len(prior) != 1 or prior[0]["approvals"].get(task["id"]) != task["approval"]
                or not set(task["allowed_files"]).issubset(prior[0]["paths"])):
            raise ValueError("Retry differs from original authorization")
    if (task["state"] != "failed" or task["run_base"] != state["head"]
            or "reuse" in task or "recheck" in task or task.get("grant_required") not in (None, "objective")
            or any(report.get(k) != v for k, v in expected.items())
            or type(report.get("exit_code")) is not int or report["exit_code"] == 0
            or "patch_sha256" in report or (run / "changes.patch").exists()
            or (run / "worker-output.partial").stat().st_size
            or (run / "base.txt").read_bytes() != (task["run_base"] + "\n").encode()
            or (run / "assignment.md").read_bytes() != assignment):
        raise ValueError("Retry requires an intact failed Operator attempt without candidate output")
    unknown = bool(summarize([report.get("usage")])["unknown_usage"])
    return dict(result_sha256=digest(raw), log_sha256=file_digest(run / "worker.log")), unknown


def prepare(root, state, args, grant, policy, candidate):
    task = state["tasks"][args.task]
    if not task["runs"] or not task.get("allowed_files") or task.get("stage"):
        raise ValueError("Continuation requires a scoped attempt with no outstanding stage")
    if any(state["tasks"][key]["state"] != "integrated" for key in task["depends"]):
        raise ValueError("Unfinished prerequisites")
    retry = args.action == "retry"
    correct = args.action == "correct"
    if retry:
        evidence, unknown = failed_operator(root, state, task, policy.task_bytes(task))
        if args.confirm is not None and unknown != args.accept_unknown:
            raise ValueError("Acknowledge only missing usage with --accept-unknown")
    else:
        if args.draft and any(t is not task and t["state"] != "integrated" for t in state["tasks"].values()):
            raise ValueError("Other assignments must be integrated before requesting a draft")
        evidence, unknown = asdict(candidate), False
    operators = usage_summary(state["attempts"])
    plan = dict(action=args.action, task=args.task, run=task["runs"][-1], evidence=evidence,
                approval=task["approval"], paths=task["allowed_files"], github=state["github"],
                epic=state["epic"], head=state["head"], target=state["target"], policy=state["policy"],
                hours=args.hours, session_tokens=grant["session_tokens"], limits=state["limits"],
                image=state["image"], verification_network=state["verification_network"],
                operator_attempts=int(retry or correct), review_sessions=int(not retry),
                integrates_after_review=not retry, operator_usage=operators,
                operator=task.get("worker", state["worker"]) if retry or correct else None,
                reviewer=None if retry else state["reviewer"], draft=grant["draft"], corrections=int(correct),
                combined_usage=combined_usage(state, operators, reviewer_usage(state)),
                acknowledge_unknown=unknown)
    if getattr(args, "wait_minutes", None):
        if not state.get("grants"):
            raise ValueError("No previous autonomous session")
        session = state["grants"][-1]["id"]
        stop = limit_stop(root, state, session)
        if (not stop or stop[:2] != (args.action, args.task)
                or getattr(args, "failed_session", session) != session):
            raise ValueError("Waiting requires a matching provider limit in the latest blocked session")
        plan.update(wait_minutes=args.wait_minutes, provider_hint=stop[2], failed_session=session)
    if "operator_sandbox" in grant:
        plan["operator_sandbox"] = grant["operator_sandbox"]
    if "profile" in grant:
        plan["profile"] = grant["profile"]
    if correct:
        plan["review_session"] = task["review"]["session"]
        plan["reference_sha256"] = candidate.patch_sha256
    # Include the last durable state so a consumed receipt cannot authorize a replay.
    receipt = digest(json.dumps([plan, state], sort_keys=True).encode())
    if args.confirm is not None and args.confirm != receipt:
        raise ValueError("Continuation changed. Inspect a fresh preview.")
    grant["continuation"] = dict(plan, receipt=receipt)
    return grant["continuation"]


def summary(state, grant):
    """Describe existing approvals without exposing assignment text or credentials."""
    operators = usage_summary(state.get("attempts", []))
    reviewers = reviewer_usage(state)
    tasks = {key: dict(state=t["state"], paths=t.get("allowed_files", grant["paths"]),
                       operator=t.get("worker", state["worker"]), approval=t["approval"])
             for key, t in state["tasks"].items()}
    return dict(github=state["github"], epic=state["epic"], target=state["target"], head=state["head"],
                policy=state["policy"], image=state["image"], verification_network=state["verification_network"],
                paths=grant["paths"], tasks=tasks, jobs=grant["jobs"], hours=grant["hours"],
                profile=grant.get("profile"), role_limits=grant["role_limits"],
                operator_sandbox=grant.get("operator_sandbox"),
                reviewer=state["reviewer"], shared_review=grant["shared_review"],
                session_tokens=grant["session_tokens"], limits=state["limits"],
                draft=grant["draft"], correct_once=grant["correct_once"], automatic_retries=0,
                operator_usage=operators, reviewer_usage=reviewers,
                combined_usage=combined_usage(state, operators, reviewers))


def limit_stop(root, state, session):
    """Offer one unambiguous failed role. Hints never authorize a continuation."""
    grant = state["grants"][-1]
    if grant["id"] != session or grant.get("outcome") != "blocked" or grant.get("token_stop"):
        return None
    stops = []
    for key, task in state["tasks"].items():
        if task["state"] == "review" and not task.get("review"):
            if not any(r.get("grant_id") == session and key in r["tasks"] for r in state.get("review_sessions", [])):
                continue
            action, hint = "resume", task.get("review_hint")
        elif task["state"] == "failed" and task["runs"]:
            path = root / task["runs"][-1] / "result.json"
            if not any(a.get("grant_id") == session and a["result"] == str(path) for a in state["attempts"]):
                continue
            try:
                result = read_result(path.read_bytes())
            except (OSError, ValueError):
                continue
            if result.get("status") != "operator_failed":
                continue
            action, hint = "retry", result.get("provider_hint")
        else:
            continue
        if hint in ("quota", "rate_limit"):
            stops.append((action, key, hint, session))
    return stops[0] if len(stops) == 1 else None
