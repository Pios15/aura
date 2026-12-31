"""Plan, dispatch, review, integrate and publish a durable AURA epic."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

import autonomy
import codex_provider
import continuation
import ledger
import local_plan
import profiles
import preflight
from operator_sandbox import NESTED, PROFILE_SHA, OperatorOptions
import publication
import reviews
import scheduler
import workflow_cli
from contracts import (AttemptResult, Decision, STATE_VERSION, ambiguous_retry,
                       interrupted_verification, load_state, read_result)
from issues import github, requests
from usage import cached_display, check_session_budget, combined_usage, reviewer_usage, usage_summary
from runtime import LIMIT_DEFAULTS, DISPATCH_DEFAULTS, project_config, role_settings, worker_flags
from runtime import claims, digest, file_digest, image_id, local_docker, output, save, state_dir


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return digest(json.dumps(data, sort_keys=True).encode())


def issue_revision(repo, number, title, body):
    issue = github(f"repos/{repo}/issues/{number}")
    if ("pull_request" in issue or issue["state"] != "open" or issue["title"] != title
            or issue["body"] != body):
        raise ValueError(f"Issue #{number} differs from the open approved assignment")
    return sha([issue["id"], issue["updated_at"], issue["title"], issue["body"]])


def git(repo, *args, **kwargs):
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo),
                                    *args], **kwargs)


class Policy:
    """Trusted host API v1. Raise ValueError to veto an operation."""
    name = "default"
    render_issues = staticmethod(requests)
    validate_issue = staticmethod(issue_revision)

    def task_bytes(self, task):
        return task_bytes(task)

    def configure_operator(self):
        return OperatorOptions()

    def authorize_session(self, state: dict, grant: dict) -> bool:
        """Custom policies must explicitly approve each proposed unattended session."""
        return False

    def before_dispatch(self, state, key, task):
        pass

    def validate_candidate(self, root, state, key, task, patch, approved_hash):
        pass

    def before_publish(self, state, approved_head):
        pass


DEFAULT = Policy()
AUTONOMY_API = 1


def operator_settings(policy, sandbox=None):
    if sandbox:
        if sandbox != NESTED or policy is not DEFAULT:
            raise ValueError("Custom policies must select their own Operator settings")
        return OperatorOptions.nested()
    return policy.configure_operator()


def compatible_operator(state, policy):
    flags = state.get("operator_flags", [])
    if "--operator-seccomp-sha256" in flags:
        if state.get("schema_version") != STATE_VERSION or "limits" not in state:
            return False  # Historical approvals may omit the Operator flags.
        if policy is DEFAULT:
            return flags == OperatorOptions.nested().flags()
    return flags == policy.configure_operator().flags()


def initialize(args, root, policy=DEFAULT, *, local=None):
    operator = operator_settings(policy, getattr(args, "operator_sandbox", None))
    single = getattr(args, "single_issue", False)
    if single:
        if policy is DEFAULT:
            issue = github(f"repos/{args.github}/issues/{args.epic}")
        else:
            reader = getattr(policy, "single_issue", None)
            if not callable(reader):
                raise ValueError("Adapter must opt into single-issue planning")
            issue = reader(args.github, args.epic)
        if (issue.get("number") != args.epic or "pull_request" in issue or issue.get("state") != "open"
                or any(not isinstance(issue.get(k), str) or not issue[k].strip() for k in ("title", "body"))):
            raise ValueError("Expected an open issue with a title and description")
        tasks = [dict(id="issue", issue=args.epic)]
        plan = [(None, issue["title"], issue["body"])]
    else:
        tasks = local.tasks if local else json.loads(args.plan.read_text())
        plan = list(policy.render_issues(args.github, args.epic, tasks))
    target = args.target
    git(args.repo, "check-ref-format", "refs/heads/" + target)
    base = output("git", "-C", str(args.repo), "rev-parse", "--verify", "--end-of-options",
                  args.base + "^{commit}")
    config = project_config(args.repo)
    if local and args.jobs > config["dispatch"]["jobs"]:
        raise ValueError("Requested jobs exceed the project dispatch limit")
    worker = role_settings(config, "operator", args)
    if args.tokens is not None:
        ceiling = config["limits"]["tokens_per_epic"]
        if args.tokens <= 0 or (ceiling and args.tokens > ceiling):
            raise ValueError("Choose a positive token threshold within the project limit")
        config["limits"]["tokens_per_epic"] = args.tokens
    image = image_id(local_docker(), args.image)
    children = []
    if args.from_issues and not single:
        endpoint = f"repos/{args.github}/issues/{args.epic}/sub_issues"
        children = [issue for page in github("--paginate", endpoint) for issue in page]
    records = {}
    for task, (marker, title, body) in zip(tasks, plan):
        number = task.get("issue")
        if args.from_issues and not single:
            matches = [issue for issue in children if marker in (issue["body"] or "").splitlines()]
            if len(matches) != 1 or number not in (None, matches[0]["number"]):
                raise ValueError(f"Expected one matching linked GitHub issue for {marker}")
            number = matches[0]["number"]
        if number is not None and (type(number) is not int or number < 1):
            raise ValueError("issue must be a positive issue number")
        revision = policy.validate_issue(args.github, number, title, body) if number else None
        records[task["id"]] = dict(id=task["id"], title=title, body=body, issue=number, revision=revision,
                                    depends=task.get("depends_on", []), state="planned", runs=[])
    if len(records) != len(tasks) or len(plan) != len(tasks):
        raise ValueError("Policy must render one issue per unique task")
    if root.exists():
        raise ValueError(f"Epic state already exists at {root}")
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        staging = Path(temp) / "epic"
        staging.mkdir(mode=0o700)
        repo = staging / "objects.git"
        subprocess.run(["git", "init", "--bare", "-q", str(repo)], check=True)
        git(repo, "fetch", "-q", "--no-tags", "--", str(args.repo.resolve()), base)
        git(repo, "update-ref", "refs/aura/base", base)
        state = dict(schema_version=STATE_VERSION, github=args.github, epic=args.epic, target=target,
             base=base, head=base, image=image, worker=worker, reviewer=config["reviewer"],
             verification_network=config["verification"]["network"],
             simple_operator=config["simple_operator"], dispatch=config["dispatch"],
             policy=policy.name, limits=config["limits"], operator_flags=operator.flags(),
             tasks=records, created=now(), plan_approver=os.getuid())
        if single:
            state["single_issue"] = True
        if local:
            state["local_objective"] = True
            state["public_title"] = local.public_title
            for key, task in records.items():
                options = local.approvals[key]
                options.preview = args.preview
                approve_task(staging, state, task, options, policy)
            preflight_capacity(state, args)
            if args.preview:
                return state
        save(staging / "state.json", state)
        staging.rename(root)
        ledger.sync_directory(root.parent)


def current(task, state, policy=DEFAULT):
    if task["issue"] and policy.validate_issue(state["github"], task["issue"], task["title"],
                                        task["body"]) != task["revision"]:
        raise ValueError(f"Issue #{task['issue']} revision changed. Review a new plan.")


def task_bytes(task):
    text = task["title"] + "\n\n" + task["body"]
    if task.get("reason"):
        text += "\n\nReview feedback\n\n" + task["reason"]
    if "allowed_files" in task:
        text += "\n\nOnly change these files: " + json.dumps(task["allowed_files"])
    return (text + "\n").encode()


def approval(state, task, policy=DEFAULT):
    fields = [state["github"], state["epic"], state["base"], state["image"],
                task["revision"], task["depends"], digest(policy.task_bytes(task)), task["volume"]]
    # Plans created before model selection retain their original approval hash.
    if "worker" in state:
        fields.append(state["worker"])
    if "limits" in state:
        fields.extend([state["limits"], state["policy"], state["operator_flags"]])
    if "worker" in task or "reuse" in task:
        fields.append([task.get("worker"), task.get("reuse")])
    if state.get("schema_version") == STATE_VERSION:
        fields.extend([STATE_VERSION, task["id"], state["target"], state["reviewer"], state["dispatch"]])
    if state.get("single_issue"):
        fields.append({"single_issue": task["issue"]})
    if "verification_network" in state:
        fields.append({"verification_network": state["verification_network"]})
    if "allowed_files" in task:
        fields.append({"allowed_files": task["allowed_files"]})
    if "approved_after" in task:
        fields.append({"approved_after": task["approved_after"]})
    if "grant_required" in task:
        fields.append({"grant_required": task["grant_required"]})
    return sha(fields)


def runner(root, state, base, *args, task=None):
    task = task or {}
    worker = task.get("worker", state.get("worker"))
    if "reuse" in task:
        seed = task["reuse"]
        args = (*args, "--reference", root / seed["run"] / "changes.patch",
                "--reference-sha256", seed["sha256"])
    limits = state.get("limits", LIMIT_DEFAULTS)
    flags = state.get("operator_flags", []) if "--task" in args else []
    return [sys.executable, "-B", str(Path(__file__).with_name("run.py")), "--repo",
            str(root / "objects.git"), "--base", base, "--policy-base", state["base"],
            "--timeout", str(limits["stage_seconds"]), "--max-bytes", str(limits["max_bytes"]),
            "--image", state["image"], "--verification-network", state.get("verification_network", "default"),
            *flags, *worker_flags(worker), *map(str, args)]


def show_usage(state):
    usage = usage_summary(state.get("attempts", []))
    limit = state.get("limits", {}).get("tokens_per_epic", 0)
    print(f"Operators: {usage['tokens']:,} tokens ({cached_display(usage)} cached input) across {usage['attempts']} attempts"
          f" · {usage['unknown_usage']} unmetered", flush=True)
    if limit and usage["unknown_usage"]:
        print(f"Epic threshold {limit:,} · further waves blocked by missing usage", flush=True)
    elif limit:
        remaining = max(0, limit - usage["tokens"])
        print(f"Epic threshold {limit:,} · {remaining:,} remaining before next wave check", flush=True)
    if usage["estimated_cents"]:
        print(f"Estimated cost {usage['estimated_cents']} cents", flush=True)


def approve_task(root, state, task, args, policy):
    stale = (task["state"] == "approved" and "reuse" in task
             and task["reuse"]["base"] != state["head"])
    if not stale and not ambiguous_retry(state, task) and task["state"] not in (
            "planned", "rejected", "failed", "interrupted"):
        raise ValueError("Task is already approved, running, in review or integrated")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", args.volume):
        raise ValueError("Invalid login volume")
    current(task, state, policy)
    if getattr(args, "allow", None):
        autonomy.validate_scope(args.allow)
        files = sorted(set(args.allow))
        if args.reuse and files != task.get("allowed_files"):
            raise ValueError("Changing permitted files requires a fresh attempt without --reuse")
        task["allowed_files"] = files
    if state.get("single_issue") and not task.get("allowed_files"):
        raise ValueError("Approve the issue with exact --allow paths")
    task.pop("grant_required", None)
    if getattr(args, "grant_required", None):
        task["grant_required"] = args.grant_required
    task.pop("worker", None)
    task.pop("reuse", None)
    if args.simple:
        if "simple_operator" not in state:
            raise ValueError("Plan a new epic to use the simple Operator")
        task["worker"] = state["simple_operator"]
    if args.reuse:
        if not task["runs"]:
            raise ValueError("No previous candidate")
        run = task["runs"][-1]
        previous = read_result((root / run / "result.json").read_bytes())
        if (previous["base"] != state["head"] or not previous.get("patch_sha256")
                or previous["status"] not in ("passed", "verification_failed")):
            raise ValueError("Reuse requires a completed candidate on the current base")
        task["reuse"] = dict(run=run, sha256=previous["patch_sha256"], base=state["head"])
    worker = task.get("worker", state.get("worker"))
    if "--operator-seccomp-sha256" in state.get("operator_flags", []) and not getattr(args, "preview", False):
        print(f"Operator sandbox {NESTED} · SHA-256 {PROFILE_SHA}")
    if worker and not getattr(args, "preview", False):
        print(f"Operator {worker['model']} ({worker['reasoning_effort']})")
    if task["runs"]:
        show_usage(state)
        limits = state.get("limits", LIMIT_DEFAULTS)
        check_budget(limits, "epic", state.get("attempts", []), 1)
        if limits["attempts_per_task"] and len(task["runs"]) >= limits["attempts_per_task"]:
            raise ValueError("Task attempt limit reached")
        prompt = f"Approve attempt {len(task['runs']) + 1} for {args.id}? [y/N] "
        if args.interactive and input(prompt).strip().lower() not in ("yes", "y"):
            raise ValueError("Approval cancelled")
    task.pop("review", None)
    task.pop("blocked", None)
    task.pop("review_hint", None)
    task.pop("recheck", None)
    task.pop("recheck_interrupted", None)
    if not state.get("schema_version") and task["runs"]:
        task["approved_after"] = task["runs"][-1]
    task.update(volume=args.volume, approver=os.getuid(), approved=now(), state="approved")
    task["approval"] = approval(state, task, policy)


def check_budget(limits, period, attempts, count, *, acknowledged_run=None):
    ceiling = limits["attempts_per_" + period]
    if ceiling and len(attempts) + count > ceiling:
        raise ValueError(f"{period} attempt limit reached")
    ceiling = limits["daily_budget_cents" if period == "day" else "epic_budget_cents"]
    if ceiling and sum(a["cents"] for a in attempts) + count * limits["attempt_cost_cents"] > ceiling:
        raise ValueError(f"{period} estimated cost budget reached")
    ceiling = limits["tokens_per_" + period]
    if not ceiling:
        return
    usage = usage_summary(attempts)
    if usage["tokens"] >= ceiling:
        raise ValueError(f"{period} token threshold reached")
    if usage["unknown_usage"]:
        acknowledged = [a for a in attempts if Path(a["result"]).parent.name == acknowledged_run]
        if (period != "epic" or usage["unknown_usage"] != 1 or len(acknowledged) != 1
                or usage_summary(acknowledged)["unknown_usage"] != 1):
            raise ValueError(f"{period} token threshold blocked: usage unavailable")


def preflight_capacity(state, args):
    """Check planned correction capacity before spending. Dispatch rechecks under lock."""
    counts = profiles.role_limits(state, args)
    if args.correct_once and counts["operator_attempts"]:
        limits = state.get("limits", LIMIT_DEFAULTS)
        count = counts["operator_attempts"]
        check_budget(limits, "epic", state.get("attempts", []), count)
        with claims("daily-budget"):
            path = state_dir() / ("usage-" + now()[:10] + ".json")
            check_budget(limits, "day", json.loads(path.read_bytes()) if path.exists() else [], count)
    return counts


def reserve_wave(root, state, queue, policy, *, durable=False, grant=None):
    limits = state.get("limits", LIMIT_DEFAULTS)
    pending = []
    for key, task in queue:
        if limits["attempts_per_task"] and len(task["runs"]) >= limits["attempts_per_task"]:
            raise ValueError(f"Attempt limit reached for {key}")
        current(task, state, policy)
        if "reuse" in task and task["reuse"]["base"] != state["head"]:
            raise ValueError(f"Reference base changed. Approve {key} again without --reuse.")
        policy.before_dispatch(state, key, task)
        name = key + "-" + uuid.uuid4().hex
        pending.append(dict(result=str(root / name / "result.json"), cents=limits["attempt_cost_cents"]))
    if pending:
        if grant:
            for entry in pending:
                entry["grant_id"] = grant["id"]
        attempts = state.setdefault("attempts", [])
        receipt = (grant or {}).get("continuation", {})
        acknowledged = None
        if receipt.get("acknowledge_unknown"):
            if (receipt["action"] != "retry" or len(queue) != 1 or queue[0][0] != receipt["task"]
                    or queue[0][1]["runs"][-1] != receipt["run"]):
                raise ValueError("Retry does not match acknowledged attempt")
            acknowledged = receipt["run"]
        check_budget(limits, "epic", attempts, len(pending), acknowledged_run=acknowledged)
        with claims("daily-budget"):
            path = state_dir() / ("usage-" + now()[:10] + ".json")
            today = json.loads(path.read_text()) if path.exists() else []
            check_budget(limits, "day", today, len(pending))
            if durable:
                ledger.begin(root, path, pending)
            save(path, today + pending)
        attempts.extend(pending)
    return pending


def run_child(cmd, lease):
    # Allow the runner to clean up its daemon-side container on cancellation.
    with subprocess.Popen(cmd, pass_fds=lease) as proc:
        try:
            return proc.wait()
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=35)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise


def recover_task(root, state, task, policy):
    """Reconcile under the epic lease. Never rerun or grant an approval."""
    task.pop("stage", None)
    if task["state"] != "running":
        return
    try:
        if task["approval"] != approval(state, task, policy):
            raise ValueError("Stale approval")
        reviews.candidate(root, state, task, policy.task_bytes(task))
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        task.update(state="interrupted", blocked="Incomplete or inconsistent execution evidence")
    else:
        task["state"] = "review"
        task.pop("blocked", None)


def dispatch(root, state, jobs, retries, save_state, lease, policy=DEFAULT, *, only=None, grant=None, until=None):
    if not 1 <= jobs <= 16 or not 0 <= retries <= 5:
        raise ValueError("Use 1–16 jobs and 0–5 retries")
    queue = []
    volumes = set()
    for key, task in state["tasks"].items():
        if only is not None and key not in only:
            continue
        if task["state"] == "running":
            recover_task(root, state, task, policy)
            save_state()
        receipt = (grant or {}).get("continuation", {})
        retry = (receipt.get("action") == "retry" and receipt["task"] == key
                 and task["state"] == "failed" and task["runs"][-1] == receipt["run"])
        if (task["state"] != "approved" and not retry) or task["volume"] in volumes:
            continue
        if any(state["tasks"][dep]["state"] != "integrated" for dep in task["depends"]):
            continue
        if task["approval"] != approval(state, task, policy):
            raise ValueError(f"Stale approval for {key}")
        if ambiguous_retry(state, task):
            raise ValueError(f"Uncertain legacy retry for {key}. Inspect the previous run and approve again.")
        if task.get("grant_required") and not grant:
            raise ValueError(f"{key} requires a new auto session")
        if grant and "reuse" in task:
            seed = task["reuse"]
            patch = (root / seed["run"] / "changes.patch").read_bytes()
            if digest(patch) != seed["sha256"] or seed["base"] != state["head"]:
                raise ValueError("Reference patch or base changed")
            check_scope(root / "objects.git", seed["base"], apply_tree(root, seed["base"], patch),
                        task.get("allowed_files", grant["paths"]))
        queue.append((key, task))
        volumes.add(task["volume"])
    failed = False
    for attempt in range(retries + 1):
        work = []
        if attempt:
            show_usage(state)
        if queue and "--operator-seccomp-sha256" in state.get("operator_flags", []):
            # A failed sandbox check must not spend an attempt or mount a login.
            preflight.check_sandbox(local_docker(), state["image"], OperatorOptions.from_flags(state["operator_flags"]))
        reservations = reserve_wave(root, state, queue, policy, durable=True, grant=grant)
        for (key, task), reservation in zip(queue, reservations):
            task["state"] = "running"
            task["run_base"] = state["head"]
            taskfile = root / (key + ".md")
            taskfile.write_bytes(policy.task_bytes(task))
            destination = Path(reservation["result"]).parent.name
            task["runs"].append(destination)
            cmd = runner(root, state, task["run_base"], "--task", taskfile,
                         "--auth-volume", task["volume"], "--output", root / destination, task=task)
            if grant:
                cmd.extend(["--until", str(until)])
                if "--isolated-codex" not in state["operator_flags"]:
                    cmd.append("--isolated-codex")
            for path in task.get("allowed_files", grant["paths"] if grant else ()):
                cmd.extend(["--allow", path])
            work.append((key, task, cmd))
        save_state()
        if reservations:
            ledger.commit(root)
        queue = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            # Orphaned runner children retain the epic lease until they finish.
            def invoke(cmd):
                autonomy.checkpoint(root, grant)
                return run_child(cmd, lease)
            commands = [cmd for _, _, cmd in work]
            if grant:
                results = scheduler.run_wave(commands, lease, lambda: autonomy.checkpoint(root, grant))
            else:
                results = pool.map(invoke, commands)
            for (key, task, _), code in zip(work, results):
                report = root / task["runs"][-1] / "result.json"
                try:
                    result = AttemptResult.load(report, base=task["run_base"], image=state["image"],
                                                policy_base=state["base"], input_sha256=digest(policy.task_bytes(task)))
                    decision = result.decision(code, retries - attempt)
                except (OSError, KeyError, ValueError):
                    decision = Decision.FAIL
                    task["blocked"] = "Missing or inconsistent runner result"
                task["state"] = decision.value
                if decision is Decision.RETRY:
                    queue.append((key, task))
                failed |= decision is Decision.FAIL
                save_state()
        if not queue:
            break
    return int(failed)


def validate_checkpoint(root, state, task, ref, patch, report):
    """Require a scoped, recorded dispatch on the validated integration chain."""
    repo = root / "objects.git"
    run = root / ref.run
    bases = [state["base"]] + [t["commit"] for t in state["tasks"].values() if t["state"] == "integrated"]
    if (ref.base not in bases
            or git(repo, "rev-parse", ref.base + "^{tree}").decode().strip() != report["tree"]
            or digest(git(repo, "cat-file", "blob", state["base"] + ":.aura/verify.sh")) != report["verifier_sha256"]):
        raise ValueError("Interrupted snapshot or approved verifier changed")
    for dep in task["depends"]:
        prior = state["tasks"][dep]
        if prior["state"] != "integrated":
            raise ValueError("Missing prerequisite")
        git(repo, "merge-base", "--is-ancestor", prior["commit"], ref.base)

    attempts = [a for a in state["attempts"] if a["result"] == str(run / "result.json")]
    if len(attempts) != 1 or not re.fullmatch(re.escape(task["id"]) + "-[0-9a-f]{32}", ref.run):
        raise ValueError("Missing or ambiguous original Operator attempt")
    paths = task.get("allowed_files")
    if "grant_id" in attempts[0]:
        grants = [g for g in state["grants"] if g["id"] == attempts[0]["grant_id"]]
        if len(grants) != 1:
            raise ValueError("Missing original session")
        grant = grants[0]
        key = task["id"]
        if (any(grant[k] != state[k] for k in ("github", "epic", "base", "target"))
                or task["approval"] not in (grant["approvals"].get(key), grant.get("corrections", {}).get(key))
                or not set(paths or ()).issubset(grant["paths"])):
            raise ValueError("Original session does not cover this approval")
        if paths is None:
            paths = grant["paths"]
    autonomy.validate_scope(paths)
    check_scope(repo, ref.base, apply_tree(root, ref.base, patch), paths)
    inventory = git(repo, "apply", "--numstat", "-z", "--", str(run / "changes.patch"))
    names = [os.fsdecode(row.split(b"\t", 2)[2]) for row in inventory.split(b"\0") if row]
    if json.loads((run / "changed-files.json").read_bytes()) != names:
        raise ValueError("Candidate inventory changed")


def reverify(root, state, task, policy, persist, lease):
    """One explicit verifier-only attempt. Preserve the original evidence and ledger."""
    if task["state"] not in ("failed", "interrupted") or "recheck" in task or not task["runs"]:
        raise ValueError("Expected a failed or interrupted candidate without a previous recheck")
    if task["approval"] != approval(state, task, policy):
        raise ValueError("Stale approval")
    current(task, state, policy)
    run = root / task["runs"][-1]
    if (run / "recheck").exists() or (run / "recheck").is_symlink():
        raise ValueError("Existing reverification evidence")
    ref, patch, report = reviews.recheck_source(root, state, task, policy.task_bytes(task))
    if interrupted_verification(report):
        validate_checkpoint(root, state, task, ref, patch, report)
        task["recheck_interrupted"] = True
    elif task["state"] != "failed":
        raise ValueError("Expected an interrupted verification checkpoint")
    elif "allowed_files" in task:
        check_scope(root / "objects.git", ref.base, apply_tree(root, ref.base, patch), task["allowed_files"])
    cmd = runner(root, state, ref.base, "--verify-patch", run / "changes.patch",
                 "--verify-sha256", ref.patch_sha256, "--output", run / "recheck")
    task.update(state="running", stage="reverification", recheck=asdict(ref))
    persist()
    if run_child(cmd, lease):
        task.pop("stage", None)
        task.update(state="failed", blocked="Reverification failed")
        persist()
        raise ValueError("Reverification failed. Inspect both verifier logs.")
    recover_task(root, state, task, policy)
    persist()
    if task["state"] != "review":
        raise ValueError("Inconsistent reverification evidence")


def approved_candidate(root, state, task, policy):
    if task.get("approval") != approval(state, task, policy):
        raise ValueError("The execution approval no longer matches this assignment")
    return reviews.candidate(root, state, task, policy.task_bytes(task))


def review_tasks(root, state, keys, policy, persist, provider=codex_provider, *, grant=None):
    candidates = {}
    for key in keys:
        task = state["tasks"][key]
        if key in candidates or task["state"] not in ("review", "integrated"):
            raise ValueError("Choose distinct verified candidates")
        current(task, state, policy)
        ref, _ = approved_candidate(root, state, task, policy)
        candidates[key] = ref
    if len({c.base for c in candidates.values()}) != 1:
        raise ValueError("Review different bases separately")
    limits = state.get("limits", LIMIT_DEFAULTS)
    settings = state.get("reviewer") or project_config(Path.cwd())["reviewer"]
    session = uuid.uuid4().hex
    entry = dict(id=session, provider=provider.NAME, tasks=keys, started=now(), usage=None)
    if grant:
        entry["grant_id"] = grant["id"]
    state.setdefault("review_sessions", []).append(entry)
    for key in keys:
        task = state["tasks"][key]
        task.pop("review", None)
        task["stage"] = "independent_review"
        task.pop("review_hint", None)
    persist()
    try:
        records = reviews.review(root, candidates, settings, limits["stage_seconds"],
                                 limits["max_bytes"], session, provider)
        for key, record in records.items():
            task = state["tasks"][key]
            record["time"] = now()
            task["review"] = record
            task.setdefault("reviews", []).append(record)
            print(key, record["verdict"], ascii(record["findings"]), flush=True)
    finally:
        entry["ended"] = now()
        log = root / ("review-" + session + ".log")
        if log.is_file():
            entry["usage"] = provider.token_usage(log)
            if provider is codex_provider:
                hint = provider.failure_hint(log)
                for key in keys:
                    if hint and not state["tasks"][key].get("review"):
                        state["tasks"][key]["review_hint"] = hint
        for key in keys:
            state["tasks"][key].pop("stage", None)
        persist()


def apply_tree(root, parent, patch):
    repo = root / "objects.git"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git(repo, "read-tree", parent, env=env)
        if patch:
            git(repo, "apply", "--cached", "--binary", "-", input=patch, env=env)
        tree = git(repo, "write-tree", env=env).decode().strip()
        return tree


def verify_combined(root, state, head, directory):
    raw = (root / directory / "result.json").read_bytes()
    combined = read_result(raw)
    if ("operator_seccomp_sha256" in combined or combined.get("status") != "passed" or combined.get("base") != head
            or combined.get("image") != state["image"] or combined.get("policy_base") != state["base"]
            or combined.get("verification_network", "default") != state.get("verification_network", "default")
            or combined.get("input_sha256") != digest(b"") or combined.get("patch_sha256") != digest(b"")):
        raise ValueError("Combined verification evidence mismatch")
    return digest(raw)


def integrate(root, state, key, task, approved_hash, policy=DEFAULT, *, grant=None, until=None, lease=()):
    ref, patch = approved_candidate(root, state, task, policy)
    if task["state"] != "review" or ref.patch_sha256 != approved_hash:
        raise ValueError("Review approval does not match the successful candidate")
    reviews.require_review(task, ref)
    current(task, state, policy)
    policy.validate_candidate(root, state, key, task, patch, approved_hash)
    repo = root / "objects.git"
    tree = apply_tree(root, state["head"], patch)
    if "allowed_files" in task:
        check_scope(repo, state["head"], tree, task["allowed_files"])
    if grant:
        check_scope(repo, state["head"], tree, grant["paths"])
    head = git(repo, "-c", "user.name=AURA", "-c", "user.email=aura@localhost",
               "commit-tree", tree, "-p", state["head"], "-m", task["title"]).decode().strip()
    # Verify the exact combined commit before making it available to dependents.
    check = root / ("combined-" + uuid.uuid4().hex)
    empty = root / "empty.patch"
    empty.write_bytes(b"")
    cmd = runner(root, state, head, "--verify-patch", empty, "--verify-sha256", digest(b""), "--output", check)
    if grant:
        cmd.extend(["--until", str(until)])
    autonomy.checkpoint(root, grant)
    if run_child(cmd, lease):
        raise ValueError("Combined verification failed")
    combined_sha256 = verify_combined(root, state, head, check.name)
    combined_log = file_digest(check / "verify.log")
    autonomy.checkpoint(root, grant)
    git(repo, "update-ref", "refs/aura/integrated/" + key, head)
    task.update(state="integrated", commit=head, accepted_by=os.getuid(), accepted=now(),
                acceptance_grant=grant["id"] if grant else None,
                reviewed_patch=approved_hash, combined_check=check.name,
                combined_sha256=combined_sha256, combined_log_sha256=combined_log)
    state["head"] = head
    state.pop("publication", None)


def check_scope(repo, base, head, paths):
    raw = git(repo, "diff", "--raw", "--no-renames", "-z", base, head, "--")
    autonomy.check_changes(raw, paths)


def publish(root, state, approved_head, policy=DEFAULT, *, draft=False, grant=None):
    if approved_head != state["head"] or any(t["state"] != "integrated" for t in state["tasks"].values()):
        raise ValueError("Publication requires review and combined verification of every assignment")
    recorded = publication.receipt(state, draft)
    if recorded:
        print(recorded)
        return
    for task in state["tasks"].values():
        current(task, state, policy)
    url = publication.verify_target(state, root / "objects.git", git)
    policy.before_publish(state, approved_head)
    validate_integration(root, state, policy)
    publication.deliver(root, state, git, github, url, now, draft, grant)


def validate_integration(root, state, policy, *, complete=True):
    """Replay the saved chain before using it as a base or reporting success."""
    tasks = state["tasks"]
    integrated = [t for t in tasks.values() if t["state"] == "integrated"]
    if complete and len(integrated) != len(tasks):
        raise ValueError("Evidence requires a fully integrated epic")
    history = []
    remaining = {t["commit"]: t for t in integrated}
    if len(remaining) != len(integrated):
        raise ValueError("Missing or duplicate integration commits")
    head = state["head"]
    while remaining:
        task = remaining.pop(head, None)
        if task is None:
            raise ValueError("Integration history differs from reviewed commits")
        ref, patch = approved_candidate(root, state, task, policy)
        reviews.require_review(task, ref)
        if ref.patch_sha256 != task["reviewed_patch"]:
            raise ValueError("Integrated patch differs from review")
        combined = verify_combined(root, state, head, task["combined_check"])
        if task.get("combined_sha256", combined) != combined:
            raise ValueError("Combined verification evidence changed")
        combined_log = task.get("combined_log_sha256")
        if combined_log is not None and file_digest(root / task["combined_check"] / "verify.log") != combined_log:
            raise ValueError("Combined verification log changed")
        info = git(root / "objects.git", "show", "-s", "--format=%T %P", head).decode().split()
        if len(info) != 2 or info[0] != apply_tree(root, info[1], patch):
            raise ValueError("Integrated tree differs from the reviewed patch")
        if "allowed_files" in task:
            check_scope(root / "objects.git", info[1], head, task["allowed_files"])
        history.append(dict(commit=head, parent=info[1], tree=info[0], candidate_base=ref.base,
                            patch_sha256=ref.patch_sha256, assignment_sha256=ref.assignment_sha256,
                            result_sha256=ref.result_sha256, evidence_sha256=ref.evidence_sha256,
                            reverified="recheck" in task, review_sha256=sha(task["review"]),
                            combined_sha256=combined, combined_log_sha256=combined_log))
        head = info[1]
    if head != state["base"]:
        raise ValueError("Integration history does not start at the pinned base")
    history.reverse()
    positions = {head: 0}
    positions.update((row["commit"], n) for n, row in enumerate(history, 1))
    for task in integrated:
        base = positions.get(task["run_base"])
        if base is None or base >= positions[task["commit"]]:
            raise ValueError("Candidate was not produced on an earlier integrated base")
        for dep in task["depends"]:
            prerequisite = tasks[dep]
            if prerequisite["state"] != "integrated" or positions[prerequisite["commit"]] > base:
                raise ValueError("Candidate base omits a required integration")
    receipt = dict(schema=1, base=head, head=state["head"], integrations=history,
                   verification_network=state.get("verification_network", "default"))
    if "--operator-seccomp-sha256" in state.get("operator_flags", []):
        receipt["operator_sandbox"] = dict(name=NESTED, sha256=PROFILE_SHA)
    return receipt


def autonomous(root, state, args, policy, persist, lease, until, session, inspect_only=False):
    if state["target"] != args.target:
        raise ValueError("Configured target differs from planned target")
    tasks = state["tasks"]
    paths = autonomy.session_paths(tasks, args.allow)
    if policy is not DEFAULT:
        if state.get("schema_version") != STATE_VERSION or any(not t.get("allowed_files") for t in tasks.values()):
            raise ValueError("Custom autonomy requires a current plan and scoped approvals for every task")
        if "--isolated-codex" not in state["operator_flags"]:
            raise ValueError("Custom autonomy requires isolated Codex in the pinned Operator settings")
    if args.allow is None or policy is not DEFAULT:
        for key, task in tasks.items():
            if not task.get("approval") or task["approval"] != approval(state, task, policy):
                raise ValueError(f"Stale approval for {key}")
    if not 1 <= args.jobs <= state.get("dispatch", DISPATCH_DEFAULTS)["jobs"]:
        raise ValueError("Choose positive concurrency within the plan's pinned jobs limit")
    if args.shared_review and args.jobs < 2:
        raise ValueError("Shared review requires a parallel wave")
    counts = preflight_capacity(state, args)
    session_tokens = args.session_tokens
    if args.profile and session_tokens is None:
        # A profile with no token setting must not silently drop a prior threshold.
        previous = next((g["session_tokens"] for g in reversed(state.get("grants", []))
                         if g.get("session_tokens")), None)
        session_tokens = min(filter(None, (previous, args.profile_limits["session_tokens"])), default=None)
    expires = datetime.now(timezone.utc) + timedelta(seconds=until - time.monotonic())
    grant = dict(id=session, session_tokens=session_tokens, jobs=args.jobs,
                 shared_review=args.shared_review, uid=os.getuid(), started=now(),
                 hours=args.hours, expires=expires.isoformat(),
                 github=state["github"], target=state["target"], epic=state["epic"],
                 paths=paths, draft=args.draft, correct_once=args.correct_once, base=state["base"], head=state["head"],
                 approvals={key: t["approval"] for key, t in tasks.items() if "approval" in t})
    grant["role_limits"] = counts
    if "--operator-seccomp-sha256" in state["operator_flags"]:
        grant["operator_sandbox"] = dict(name=NESTED, sha256=PROFILE_SHA)
    if args.profile:
        grant["profile"] = args.profile_limits
    if args.action in ("retry", "resume", "correct"):
        task = tasks[args.task]
        current(task, state, policy)
        ref = None
        if args.action in ("resume", "correct"):
            if task["state"] != "review" or not task["runs"]:
                raise ValueError("Expected a verified candidate")
            if args.action == "resume" and task.get("review"):
                raise ValueError("Resume requires a candidate awaiting independent review")
            ref, patch = approved_candidate(root, state, task, policy)
            if args.action == "correct":
                require_correction(state, task, ref)
            check_scope(root / "objects.git", ref.base, apply_tree(root, ref.base, patch), task["allowed_files"])
        plan = continuation.prepare(root, state, args, grant, policy, ref)
        if args.action == "retry":
            limits = state["limits"]
            if limits["attempts_per_task"] and len(task["runs"]) >= limits["attempts_per_task"]:
                raise ValueError("Task attempt limit reached")
            check_budget(limits, "epic", state["attempts"], 1,
                         acknowledged_run=plan["run"] if plan["acknowledge_unknown"] else None)
            with claims("daily-budget"):
                path = state_dir() / ("usage-" + now()[:10] + ".json")
                check_budget(limits, "day", json.loads(path.read_bytes()) if path.exists() else [], 1)
    if policy is not DEFAULT:
        grant.update(policy=policy.name, autonomy_api=AUTONOMY_API)
        authorize = getattr(policy, "authorize_session", None)
        if not callable(authorize) or authorize(deepcopy(state), deepcopy(grant)) is not True:
            raise ValueError("Project policy declined the autonomous session")
        if grant.get("continuation", {}).get("acknowledge_unknown"):
            permit = getattr(policy, "authorize_unmetered_retry", None)
            if not callable(permit) or permit(deepcopy(state), deepcopy(grant)) is not True:
                raise ValueError("Project policy must explicitly authorize an unmetered retry")
    # Validate once while holding the epic lease. Subsequent waves can only
    # advance this chain through integrate(), which checks each new commit.
    validate_integration(root, state, policy, complete=False)
    if args.action in ("auto", "do") and args.preview:
        for key, task in tasks.items():
            if task.get("approval") != approval(state, task, policy):
                raise ValueError(f"Missing or stale approval for {key}")
            current(task, state, policy)
        print(json.dumps(continuation.summary(state, grant), indent=2))
        return 0
    if "continuation" in grant and inspect_only:
        return plan
    if "continuation" in grant and args.confirm is None:
        print(json.dumps(plan, indent=2))
        return 0
    with autonomy.session_lease(root, session):
        autonomy.checkpoint(root, grant)
        state.setdefault("grants", []).append(grant)
        persist()
        outcome = "interrupted"
        try:
            execute_grant(root, state, args, policy, persist, lease, until, grant)
            outcome = "completed"
        except autonomy.Cancelled:
            outcome = "cancelled"
            raise
        except autonomy.Expired:
            outcome = "expired"
            raise
        except (OSError, ValueError, subprocess.SubprocessError):
            outcome = "blocked"
            raise
        finally:
            # Commit only the outcome to the last durable snapshot. A signal
            # can interrupt a multi-field transition before it is consistent.
            durable = json.loads((root / "state.json").read_bytes())
            durable["grants"][-1].update(outcome=outcome, ended=now())
            save(root / "state.json", durable)
            if outcome == "blocked":
                args.limit_stop = continuation.limit_stop(root, durable, session)
                if args.limit_stop:
                    action, task, hint, _ = args.limit_stop
                    print(f"Provider {hint.replace('_', ' ')} stopped {task}. Check the provider reset time. "
                          f"Preview with aura {action} {args.epic} {task} --profile standard --wait-minutes MINUTES",
                          file=sys.stderr)
    return 0


def require_correction(state, task, ref):
    record = task.get("review") or {}
    if record.get("verdict") == "blocked":
        raise ValueError("Reviewer blocked this candidate. Inspect the findings for a human decision "
                         "or missing evidence. A correction cannot override the verdict.")
    if (record.get("verdict") != "changes_requested" or record not in task.get("reviews", [])
            or record.get("provider") != codex_provider.NAME or not record.get("session")
            or not record.get("time") or not record.get("findings")
            or record.get("candidate") != asdict(ref) or ref.base != state["head"]):
        raise ValueError("Correction requires a recorded changes-requested review on the current base")


def prepare_correction(root, state, key, policy, grant):
    task = state["tasks"][key]
    record = task["review"]
    ref, _ = approved_candidate(root, state, task, policy)
    require_correction(state, task, ref)
    # Prepare on a copy so a veto leaves the prior review intact.
    revised = dict(task, state="rejected", reason=record["findings"])
    options = argparse.Namespace(volume=task["volume"], simple="worker" in task,
                                 reuse=True, interactive=False, id=key, grant_required="correction")
    approve_task(root, state, revised, options, policy)
    state["tasks"][key] = revised
    grant.setdefault("corrections", {})[key] = revised["approval"]


def execute_grant(root, state, args, policy, persist, lease, until, grant):
    tasks = state["tasks"]
    repo = root / "objects.git"
    failures = (OSError, ValueError, subprocess.SubprocessError)

    def park(keys, error):
        if (root / "reservation.json").exists():
            raise ValueError("Interrupted reservation. Run recover first.") from error
        for key in keys:
            tasks[key]["blocked"] = str(error)
            print(key, "blocked", ascii(str(error)), flush=True)
        persist()

    def launch(keys):
        if not keys:
            return
        print(", ".join(keys), "dispatch", flush=True)
        try:
            check_session_budget(state, grant)
            dispatch(root, state, args.jobs, 0, persist, lease, policy,
                     only=set(keys), grant=grant, until=until)
        except failures as error:
            park(keys, error)

    def assess(keys):
        for group in scheduler.review_groups(tasks, keys, args.shared_review):
            autonomy.checkpoint(root, grant)
            try:
                check_session_budget(state, grant)
                review_tasks(root, state, group, policy, persist, grant=grant)
            except failures as error:
                park(group, error)

    if args.action == "retry":
        task = tasks[args.task]
        task.pop("blocked", None)
        launch([args.task])
        if task["state"] != "review":
            raise ValueError("Retry did not yield a verified candidate. Inspect status.")
        grant["completed"] = now()
        persist()
        return 0

    scoped = args.action in ("resume", "correct")
    waves = [[args.task]] if scoped else scheduler.waves(tasks, args.jobs)
    for wave in waves:
        if time.monotonic() >= until:
            raise autonomy.Expired()
        pending = []
        for key in wave:
            task = tasks[key]
            task.pop("blocked", None)
            try:
                if task["approval"] != approval(state, task, policy):
                    raise ValueError("Execution approval changed")
                if task["state"] == "running":
                    recover_task(root, state, task, policy)
                    persist()
                if task["state"] == "review":
                    ref, patch = approved_candidate(root, state, task, policy)
                    check_scope(repo, ref.base, apply_tree(root, ref.base, patch), grant["paths"])
                if task["state"] == "approved":
                    current(task, state, policy)
                    if task.get("grant_required") == "correction":
                        if not grant["correct_once"]:
                            raise ValueError("Pending correction requires --correct-once")
                        grant.setdefault("corrections", {})[key] = task["approval"]
                    pending.append(key)
            except failures as error:
                park([key], error)
        launch(pending)
        assess(wave)

        # Corrections use the original base and finish before the first
        # integration in this wave. Repeated corrections are never implicit.
        for key in wave:
            task = tasks[key]
            if (args.correct_once and key not in grant.get("corrections", {}) and not task.get("blocked")
                    and task.get("review", {}).get("verdict") == "changes_requested"):
                try:
                    check_session_budget(state, grant)
                    prepare_correction(root, state, key, policy, grant)
                    persist()
                except failures as error:
                    park([key], error)
                    continue
                launch([key])
                assess([key])

        for key in wave:
            task = tasks[key]
            if task.get("blocked"):
                continue
            try:
                if task["state"] == "failed":
                    report = root / task["runs"][-1] / "result.json"
                    result = read_result(report.read_bytes()) if report.exists() else {}
                    if result.get("status") == "no_changes":
                        raise ValueError("Operator produced no changes. Inspect worker.log and run aura doctor --full.")
                    if result.get("status") == "scope_blocked":
                        raise ValueError("Candidate outside authorized scope")
                    if result.get("provider_hint") == "authentication":
                        raise ValueError(f"Operator login rejected. Run aura status {state['epic']} for renewal steps.")
                if task["state"] != "review" or not task.get("review"):
                    raise ValueError("Execution incomplete. Inspect run evidence.")
                record = task["review"]
                if record["verdict"] != "approved":
                    raise ValueError("Reviewer " + record["verdict"])
                task["stage"] = "combined_verification"
                persist()
                integrate(root, state, key, task, record["candidate"]["patch_sha256"], policy,
                          grant=grant, until=until, lease=lease)
            except failures as error:
                park([key], error)
            task.pop("stage", None)
            persist()
            if task["state"] == "integrated":
                print(key, "integrated", flush=True)
    required = [tasks[args.task]] if scoped else tasks.values()
    if any(t["state"] != "integrated" for t in required):
        raise ValueError("Some assignments need attention. Publication withheld.")
    if args.draft:
        for task in tasks.values():
            check_scope(repo, task["commit"] + "^", task["commit"], grant["paths"])
        check_scope(repo, state["base"], state["head"], grant["paths"])
        publish(root, state, state["head"], policy, draft=True, grant=grant)
    grant["completed"] = now()
    persist()
    return 0


def main(policy=DEFAULT, argv=None):
    args = workflow_cli.parse(argv)
    if getattr(args, "wait_minutes", None) and args.confirm is not None:
        plan = run_once(policy, args, inspect_only=True)
        return delayed_run(policy, args, plan)
    try:
        return run_once(policy, args)
    except SystemExit as error:
        stop = getattr(args, "limit_stop", None)
        if not stop:
            raise
        action, task, _, session = stop
        if policy is not DEFAULT or not (sys.stdin.isatty() and sys.stderr.isatty() and sys.stdout.isatty()):
            raise
        # The previous lease and deadline have ended. Only offer the failed role.
        try:
            delay = input("Minutes until retry (1–10080, Enter to stop)? ").strip()
            if not delay.isascii() or not delay.isdecimal() or len(delay) > 5 or not 1 <= int(delay) <= 10080:
                raise error
            follow = argparse.Namespace(github=args.github, epic=args.epic, target=args.target,
                                        action=action, task=task, plan=None, allow=None, jobs=1,
                                        shared_review=False, correct_once=False, profile=args.profile,
                                        hours=args.hours, session_tokens=args.session_tokens,
                                        draft=action == "resume" and args.draft, wait_minutes=int(delay),
                                        confirm=None, accept_unknown=False, failed_session=session)
            plan = run_once(policy, follow, inspect_only=True)
            print(json.dumps(plan, indent=2))
            scope = ("one Operator and verification, then stop before review" if action == "retry"
                     else "one independent review and integration if approved")
            publication = "draft PR allowed" if plan["draft"] else "no publication"
            print(f"Authorize {scope} · {plan['hours'] * 60:g} minutes · {publication}")
            if plan["acknowledge_unknown"]:
                print("The failed Operator may have consumed tokens. Usage is unknown.")
            consent = "accept unknown" if plan["acknowledge_unknown"] else "yes"
            if input(f"Continue once after {delay} minutes? Type '{consent}' to authorize: ").strip() != consent:
                raise error
        except EOFError:
            raise error from None
        follow.confirm = plan["receipt"]
        follow.accept_unknown = plan["acknowledge_unknown"]
    return delayed_run(policy, follow, plan)


def wait_delay(seconds, cancellation):
    until = time.monotonic() + seconds
    while not cancellation.exists():
        remaining = until - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(1, remaining))


def delayed_run(policy, args, plan):
    key = f"workflow:{args.github}:{args.epic}"
    root = state_dir() / digest(key.encode())
    session = uuid.uuid4().hex
    wake = datetime.now(timezone.utc) + timedelta(minutes=args.wait_minutes)
    info = dict(id=session, previous=plan["failed_session"], task=args.task,
                action=args.action, wake=wake.isoformat())
    cancellation = autonomy.cancel_path(root, session)
    try:
        # Keep the timer visible through revalidation. Use the same cancellation
        # identity for execution so a request at wake-up cannot be lost.
        with claims("wait:" + key), autonomy.session_lease(root, "wait-" + session):
            save(root / "wait.json", info)
            try:
                print(f"Waiting until {wake:%Y-%m-%d %H:%M:%S UTC}. "
                      f"Ctrl-C or aura cancel {args.epic} cancels the wait. "
                      "The new execution deadline starts after the wait.", flush=True)
                try:
                    wait_delay(args.wait_minutes * 60, cancellation)
                except KeyboardInterrupt:
                    raise SystemExit("Wait cancelled. No continuation started.") from None
                if cancellation.exists():
                    raise SystemExit("Wait cancelled. No continuation started.")
                return run_once(policy, args, wait_session=session)
            finally:
                (root / "wait.json").unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Continuation failed: {error}") from None


def run_once(policy, args, *, inspect_only=False, wait_session=None):
    key = f"workflow:{args.github}:{args.epic}"
    try:
        root = state_dir() / digest(key.encode())
        with claims(key) as lease:
            if root.with_suffix(".archive").exists():
                if args.action not in ("recover", "archive"):
                    raise ValueError("Interrupted archive. Run recover to finish it.")
                print(ledger.archive(root))
                return 0
            if (root / "reservation.json").exists() and args.action not in ("recover", "status"):
                raise ValueError("Interrupted reservation. Run recover first.")
            if args.action == "plan":
                initialize(args, root, policy)
                print(root)
                return 0
            path = root / "state.json"
            if args.action in ("auto", "do", "retry", "resume", "correct"):
                if policy is not DEFAULT and (args.action == "do" or args.plan is not None
                                              or not policy.name or policy.name == DEFAULT.name):
                    raise ValueError("Custom autonomy requires an existing epic and a named project policy")
                if args.profile:
                    profiles.resolve(args, project_config(Path.cwd()))
                session = wait_session or uuid.uuid4().hex
                with autonomy.deadline(args.hours, autonomy.cancel_path(root, session)) as until:
                    if args.action == "do" or args.plan is not None:
                        local = local_plan.build(args)
                        plan = argparse.Namespace(**vars(args), repo=Path.cwd(), base="refs/heads/" + args.target,
                                                  model=None, reasoning_effort=None, from_issues=False)
                        preview = initialize(plan, root, policy, local=local)
                        if args.preview:
                            return autonomous(root, preview, args, policy, None, lease, until, session)
                        print(f"Local epic {args.epic} · aura watch {args.epic}", flush=True)
                    state = load_state(path, args.github, args.epic)
                    if (state.get("policy") != policy.name
                            or not compatible_operator(state, policy)
                            or (policy is not DEFAULT and state.get("local_objective"))):
                        raise ValueError("Incompatible autonomous plan")
                    return autonomous(root, state, args, policy, lambda: save(path, state), lease, until, session, inspect_only)
            state = load_state(path, args.github, args.epic)
            if args.action not in ("status", "archive") and (
                    state.get("policy", "default") != policy.name or
                    not compatible_operator(state, policy)):
                raise ValueError("Workflow policy changed. Archive and replan.")
            def persist():
                save(path, state)
            if args.action == "archive":
                print(ledger.archive(root))
                return 0
            if args.action == "evidence":
                print(json.dumps(validate_integration(root, state, policy), indent=2))
                return 0
            if args.action == "status":
                state["usage"] = usage_summary(state.get("attempts", []))
                state["reviewer_usage"] = reviewer_usage(state)
                state["combined_usage"] = combined_usage(state, state["usage"], state["reviewer_usage"])
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "reconcile-pr":
                return publication.reconcile_absent(root, state, github)
            if args.action == "recover":
                ledger.recover(root, state)
                for key, task in state["tasks"].items():
                    if task["state"] == "running" or task.get("stage"):
                        recover_task(root, state, task, policy)
                        print(key, task["state"])
                persist()
                return 0
            if args.action in ("dispatch", "accept", "reverify"):
                validate_integration(root, state, policy, complete=False)
            if args.action == "dispatch":
                defaults = state.get("dispatch", DISPATCH_DEFAULTS)
                jobs = defaults["jobs"] if args.jobs is None else args.jobs
                retries = defaults["retries"] if args.retries is None else args.retries
                return dispatch(root, state, jobs, retries, persist, lease, policy)
            if args.action == "review":
                review_tasks(root, state, args.ids, policy, persist)
                return int(any(state["tasks"][key]["review"]["verdict"] != "approved" for key in args.ids))
            if args.action == "publish":
                publish(root, state, args.approved_head, policy)
            else:
                task = state["tasks"][args.id]
                if args.action == "reverify":
                    reverify(root, state, task, policy, persist, lease)
                    return 0
                if args.action == "approve":
                    approve_task(root, state, task, args, policy)
                elif args.action == "reject":
                    if task["state"] != "review":
                        raise ValueError("Expected an assignment awaiting review")
                    task.update(state="rejected", reason=args.reason)
                else:
                    integrate(root, state, args.id, task, args.patch_sha256, policy, lease=lease)
            persist()
    except (OSError, ValueError, KeyError, EOFError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Workflow failed: {error}") from None


if __name__ == "__main__":
    raise SystemExit(main())
