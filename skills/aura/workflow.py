"""Plan, dispatch, review, integrate and publish a durable AURA epic."""
import argparse
from dataclasses import asdict, dataclass
from concurrent.futures import ThreadPoolExecutor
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
import ledger
import publication
import reviews
from contracts import AttemptResult, Decision, STATE_VERSION, load_state, read_result
from issues import github, requests
from monitor import reviewer_usage, usage_summary
from runtime import LIMIT_DEFAULTS, DISPATCH_DEFAULTS, model_options, project_config, role_settings, worker_flags
from runtime import claims, digest, image_id, local_docker, output, save, state_dir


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


@dataclass(frozen=True)
class OperatorOptions:
    read_only: bool = False
    home_tmpfs: str = ""
    nested_bubblewrap: bool = False
    isolated_codex: bool = False

    def flags(self):
        flags = []
        if self.read_only:
            flags.append("--read-only-operator")
        if self.home_tmpfs:
            flags.extend(["--operator-home-tmpfs", self.home_tmpfs])
        if self.nested_bubblewrap:
            flags.append("--nested-bubblewrap")
        if self.isolated_codex:
            flags.append("--isolated-codex")
        return flags


class Policy:
    """Trusted host API v1. Raise ValueError to veto an operation."""
    name = "default"
    render_issues = staticmethod(requests)
    validate_issue = staticmethod(issue_revision)

    def task_bytes(self, task):
        return task_bytes(task)

    def configure_operator(self):
        return OperatorOptions()

    def before_dispatch(self, state, key, task):
        pass

    def validate_candidate(self, root, state, key, task, patch, approved_hash):
        pass

    def before_publish(self, state, approved_head):
        pass


DEFAULT = Policy()


def initialize(args, root, policy=DEFAULT):
    tasks = json.loads(args.plan.read_text())
    plan = list(policy.render_issues(args.github, args.epic, tasks))
    target = args.target
    git(args.repo, "check-ref-format", "refs/heads/" + target)
    base = output("git", "-C", str(args.repo), "rev-parse", "--verify", "--end-of-options",
                  args.base + "^{commit}")
    config = project_config(args.repo)
    worker = role_settings(config, "operator", args)
    if args.tokens is not None:
        ceiling = config["limits"]["tokens_per_epic"]
        if args.tokens <= 0 or (ceiling and args.tokens > ceiling):
            raise ValueError("Choose a positive token threshold within the project limit")
        config["limits"]["tokens_per_epic"] = args.tokens
    image = image_id(local_docker(), args.image)
    children = []
    if args.from_issues:
        endpoint = f"repos/{args.github}/issues/{args.epic}/sub_issues"
        children = [issue for page in github("--paginate", endpoint) for issue in page]
    records = {}
    for task, (marker, title, body) in zip(tasks, plan):
        number = task.get("issue")
        if args.from_issues:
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
        save(staging / "state.json", dict(schema_version=STATE_VERSION, github=args.github, epic=args.epic, target=target,
             base=base, head=base, image=image, worker=worker, reviewer=config["reviewer"],
             simple_operator=config["simple_operator"], dispatch=config["dispatch"],
             policy=policy.name, limits=config["limits"], operator_flags=policy.configure_operator().flags(),
             tasks=records, created=now(), plan_approver=os.getuid()))
        staging.rename(root)


def current(task, state, policy=DEFAULT):
    if task["issue"] and policy.validate_issue(state["github"], task["issue"], task["title"],
                                        task["body"]) != task["revision"]:
        raise ValueError(f"Issue #{task['issue']} revision changed. Review a new plan.")


def task_bytes(task):
    text = task["title"] + "\n\n" + task["body"]
    if task.get("reason"):
        text += "\n\nReview feedback\n\n" + task["reason"]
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
            "--image", state["image"], *flags, *worker_flags(worker), *map(str, args)]


def show_usage(state):
    usage = usage_summary(state.get("attempts", []))
    limit = state.get("limits", {}).get("tokens_per_epic", 0)
    print(f"Operators: {usage['tokens']:,} tokens ({usage['cached_input_tokens']:,} cached input) across {usage['attempts']} attempts"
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
    if not stale and task["state"] not in ("planned", "rejected", "failed", "interrupted"):
        raise ValueError("Task is already approved, running, in review or integrated")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", args.volume):
        raise ValueError("Invalid login volume")
    current(task, state, policy)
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
    if worker:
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
    task.update(volume=args.volume, approver=os.getuid(), approved=now(), state="approved")
    task["approval"] = approval(state, task, policy)


def check_budget(limits, period, attempts, count):
    ceiling = limits["attempts_per_" + period]
    if ceiling and len(attempts) + count > ceiling:
        raise ValueError(f"{period} attempt limit reached")
    ceiling = limits["daily_budget_cents" if period == "day" else "epic_budget_cents"]
    if ceiling and sum(a["cents"] for a in attempts) + count * limits["attempt_cost_cents"] > ceiling:
        raise ValueError(f"{period} estimated cost budget reached")
    ceiling = limits["tokens_per_" + period]
    if ceiling:
        usage = usage_summary(attempts)
    if ceiling and (usage["unknown_usage"] or usage["tokens"] >= ceiling):
        raise ValueError(f"{period} token threshold reached or usage unavailable")


def reserve_wave(root, state, queue, policy, *, durable=False):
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
        attempts = state.setdefault("attempts", [])
        check_budget(limits, "epic", attempts, len(pending))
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
        if only and key != only:
            continue
        if task["state"] == "running":
            recover_task(root, state, task, policy)
            save_state()
        if task["state"] != "approved" or task["volume"] in volumes:
            continue
        if any(state["tasks"][dep]["state"] != "integrated" for dep in task["depends"]):
            continue
        if task["approval"] != approval(state, task, policy):
            raise ValueError(f"Stale approval for {key}")
        queue.append((key, task))
        volumes.add(task["volume"])
    failed = False
    for attempt in range(retries + 1):
        work = []
        if attempt:
            show_usage(state)
        reservations = reserve_wave(root, state, queue, policy, durable=True)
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
                cmd.extend(["--until", str(until), "--isolated-codex"])
                for path in grant["paths"]:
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
            results = (map if only else pool.map)(invoke, [cmd for _, _, cmd in work])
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


def approved_candidate(root, state, task, policy):
    if task.get("approval") != approval(state, task, policy):
        raise ValueError("The execution approval no longer matches this assignment")
    return reviews.candidate(root, state, task, policy.task_bytes(task))


def review_tasks(root, state, keys, policy, persist, provider=codex_provider):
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
    state.setdefault("review_sessions", []).append(entry)
    for key in keys:
        task = state["tasks"][key]
        task.pop("review", None)
        task["stage"] = "independent_review"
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
    if (combined.get("status") != "passed" or combined.get("base") != head
            or combined.get("image") != state["image"] or combined.get("policy_base") != state["base"]
            or combined.get("patch_sha256") != digest(b"")):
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
    if grant:
        check_scope(repo, state["head"], tree, grant["paths"])
    head = git(repo, "-c", "user.name=AURA", "-c", "user.email=aura@localhost",
               "commit-tree", tree, "-p", state["head"], "-m", task["title"]).decode().strip()
    # Verify the exact combined commit before making it available to dependents.
    check = root / ("combined-" + uuid.uuid4().hex)
    empty = root / "empty.patch"
    empty.write_bytes(b"")
    cmd = runner(root, state, head, "--verify-patch", empty, "--output", check)
    if grant:
        cmd.extend(["--until", str(until)])
    autonomy.checkpoint(root, grant)
    if run_child(cmd, lease):
        raise ValueError("Combined verification failed")
    combined_sha256 = verify_combined(root, state, head, check.name)
    autonomy.checkpoint(root, grant)
    git(repo, "update-ref", "refs/aura/integrated/" + key, head)
    task.update(state="integrated", commit=head, accepted_by=os.getuid(), accepted=now(),
                acceptance_grant=grant["id"] if grant else None,
                reviewed_patch=approved_hash, combined_check=check.name, combined_sha256=combined_sha256)
    state["head"] = head
    state.pop("publication", None)


def check_scope(repo, base, head, paths):
    raw = git(repo, "diff", "--raw", "--no-renames", "-z", base, head, "--")
    autonomy.check_changes(raw, paths)


def publish(root, state, approved_head, policy=DEFAULT, *, draft=False, grant=None):
    if approved_head != state["head"] or any(t["state"] != "integrated" for t in state["tasks"].values()):
        raise ValueError("Publication requires review and combined verification of every assignment")
    if state.get("publication", {}).get("url"):
        print(state["publication"]["url"])
        return
    for task in state["tasks"].values():
        current(task, state, policy)
    url = publication.verify_target(state, root / "objects.git", git)
    policy.before_publish(state, approved_head)
    validate_integration(root, state, policy)
    publication.deliver(root, state, git, github, url, now, draft, grant)


def validate_integration(root, state, policy):
    """Walk backwards from the proposed head, replaying each reviewed patch."""
    remaining = {t["commit"]: t for t in state["tasks"].values()}
    if not remaining or len(remaining) != len(state["tasks"]):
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
        info = git(root / "objects.git", "show", "-s", "--format=%T %P", head).decode().split()
        if len(info) != 2 or info[0] != apply_tree(root, info[1], patch):
            raise ValueError("Integrated tree differs from the reviewed patch")
        head = info[1]
    if head != state["base"]:
        raise ValueError("Integration history does not start at the pinned base")


def autonomous(root, state, args, policy, persist, lease, until, session):
    if state["target"] != args.target:
        raise ValueError("Configured target differs from planned target")
    tasks = state["tasks"]
    if any(t["state"] not in ("approved", "review", "integrated", "running") for t in tasks.values()):
        raise ValueError("Authorize each task first. Failed or rejected work needs fresh approval.")
    expires = datetime.now(timezone.utc) + timedelta(seconds=until - time.monotonic())
    grant = dict(id=session, uid=os.getuid(), started=now(), hours=args.hours, expires=expires.isoformat(),
                 github=state["github"], target=state["target"], epic=state["epic"],
                 paths=args.allow, draft=args.draft, correct_once=args.correct_once, base=state["base"], head=state["head"],
                 approvals={key: t["approval"] for key, t in tasks.items()})
    with autonomy.session_lease(root, session):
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
    return 0


def execute_grant(root, state, args, policy, persist, lease, until, grant):
    tasks = state["tasks"]
    repo = root / "objects.git"
    for key, task in tasks.items():
        if time.monotonic() >= until:
            raise autonomy.Expired()
        task.pop("blocked", None)
        if task["state"] == "integrated":
            continue
        if any(tasks[dep]["state"] != "integrated" for dep in task["depends"]):
            task["blocked"] = "Waiting for prerequisites"
            persist()
            continue
        try:
            if task["approval"] != approval(state, task, policy):
                raise ValueError("Execution approval changed")
            for attempt in range(2 if args.correct_once else 1):
                if task["state"] in ("approved", "running"):
                    print(key, "dispatch", flush=True)
                    dispatch(root, state, 1, 0, persist, lease, policy, only=key, grant=grant, until=until)
                if task["state"] == "failed":
                    report = root / task["runs"][-1] / "result.json"
                    if report.exists() and json.loads(report.read_bytes()).get("status") == "scope_blocked":
                        raise ValueError("Candidate outside authorized scope")
                if task["state"] != "review":
                    raise ValueError("Execution incomplete. Inspect run evidence.")
                autonomy.checkpoint(root, grant)
                if not task.get("review"):
                    review_tasks(root, state, [key], policy, persist)
                record = task["review"]
                if record["verdict"] != "changes_requested" or attempt or not args.correct_once:
                    break
                ref, _ = approved_candidate(root, state, task, policy)
                if record["candidate"] != asdict(ref) or ref.base != state["head"]:
                    raise ValueError("Stale correction request")
                # Prepare on a copy so a veto leaves the prior review intact.
                revised = dict(task, state="rejected", reason=record["findings"])
                options = argparse.Namespace(volume=task["volume"], simple="worker" in task,
                                             reuse=True, interactive=False, id=key)
                approve_task(root, state, revised, options, policy)
                task.update(revised)
                task.pop("review", None)
                grant.setdefault("corrections", {})[key] = task["approval"]
                persist()
            if record["verdict"] != "approved":
                raise ValueError("Reviewer " + record["verdict"])
            task["stage"] = "combined_verification"
            persist()
            integrate(root, state, key, task, record["candidate"]["patch_sha256"], policy,
                      grant=grant, until=until, lease=lease)
            print(key, "integrated", flush=True)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if (root / "reservation.json").exists():
                raise ValueError("Interrupted reservation. Run recover first.") from error
            task["blocked"] = str(error)
            print(key, "blocked", ascii(str(error)), flush=True)
        task.pop("stage", None)
        persist()
    if any(t["state"] != "integrated" for t in tasks.values()):
        raise ValueError("Some assignments need attention. Publication withheld.")
    if args.draft:
        for task in tasks.values():
            check_scope(repo, task["commit"] + "^", task["commit"], args.allow)
        check_scope(repo, state["base"], state["head"], args.allow)
        publish(root, state, state["head"], policy, draft=True, grant=grant)
    grant["completed"] = now()
    persist()
    return 0


def main(policy=DEFAULT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github", required=True, help="GitHub.com OWNER/REPO")
    parser.add_argument("--epic", required=True, type=int)
    subs = parser.add_subparsers(dest="action", required=True)
    init = subs.add_parser("plan")
    model_options(init)
    init.add_argument("--tokens", type=int)
    init.add_argument("--repo", type=Path, default=Path.cwd())
    for name in ("target", "image"):
        init.add_argument("--" + name, required=True)
    init.add_argument("--from-issues", action="store_true", help="Resolve every assignment from linked GitHub issues")
    init.add_argument("--base", default="HEAD")
    init.add_argument("--plan", type=Path, required=True)
    for action in ("auto", "do"):
        auto = subs.add_parser(action)
        auto.add_argument("--hours", type=float, required=True)
        auto.add_argument("--allow", action="append", required=True)
        auto.add_argument("--correct-once", action="store_true")
        auto.add_argument("--draft", action="store_true")
        auto.add_argument("--target", required=True)
        if action == "do":
            auto.add_argument("--objective", required=True)
            auto.add_argument("--image", required=True)
            auto.add_argument("--volume", required=True)
    subs.add_parser("status")
    subs.add_parser("recover")
    subs.add_parser("reconcile-pr").add_argument("--confirm-absent", action="store_true", required=True)
    subs.add_parser("archive", help="Move this epic aside and allow planning a new revision")
    approve = subs.add_parser("approve")
    approve.add_argument("id")
    approve.add_argument("--simple", action="store_true")
    approve.add_argument("--reuse", action="store_true")
    approve.add_argument("--interactive", action="store_true")
    approve.add_argument("--volume", required=True)
    run = subs.add_parser("dispatch")
    run.add_argument("--jobs", type=int)
    run.add_argument("--retries", type=int)
    subs.add_parser("review").add_argument("ids", nargs="+")
    accept = subs.add_parser("accept")
    accept.add_argument("id")
    accept.add_argument("--patch-sha256", required=True)
    reject = subs.add_parser("reject")
    reject.add_argument("id")
    reject.add_argument("--reason", required=True)
    subs.add_parser("publish").add_argument("--approved-head", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", args.github) or args.epic < 1:
        parser.error("Provide a GitHub repository and positive epic number")
    args.github = args.github.lower()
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
            if args.action in ("auto", "do"):
                if policy is not DEFAULT:
                    raise ValueError("Custom policy requires an explicit autonomy integration")
                autonomy.validate_scope(args.allow)
                session = uuid.uuid4().hex
                with autonomy.deadline(args.hours, autonomy.cancel_path(root, session)) as until:
                    if args.action == "do":
                        if not args.objective.strip():
                            raise ValueError("Provide a nonempty objective")
                        args.repo = Path.cwd()
                        args.base = "refs/heads/" + args.target
                        args.model = args.reasoning_effort = args.tokens = None
                        args.from_issues = args.simple = args.reuse = args.interactive = False
                        args.id = "objective"
                        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
                            args.plan = Path(tmp) / "plan.json"
                            save(args.plan, [dict(id=args.id, title=f"Implement local objective {args.epic}",
                                 scope=args.objective + "\nOnly change these files: " + json.dumps(args.allow),
                                 acceptance="Meet the objective within scope. Leave sensitive decisions to humans.",
                                 verification="Pass the pinned project verifier and preserve regression coverage.")])
                            initialize(args, root, policy)
                        state = load_state(path, args.github, args.epic)
                        state["local_objective"] = True
                        approve_task(root, state, state["tasks"][args.id], args, policy)
                        save(path, state)
                    else:
                        state = load_state(path, args.github, args.epic)
                    if (state.get("policy") != "default" or state.get("operator_flags") != []
                            or state["github"] != args.github or state["epic"] != args.epic):
                        raise ValueError("Incompatible autonomous plan")
                    return autonomous(root, state, args, policy, lambda: save(path, state), lease, until, session)
            state = load_state(path, args.github, args.epic)
            if args.action not in ("status", "archive") and (
                    state.get("policy", "default") != policy.name or
                    state.get("operator_flags", []) != policy.configure_operator().flags()):
                raise ValueError("Workflow policy changed. Archive and replan.")
            def persist():
                save(path, state)
            if args.action == "archive":
                print(ledger.archive(root))
                return 0
            if args.action == "status":
                state["usage"] = usage_summary(state.get("attempts", []))
                state["reviewer_usage"] = reviewer_usage(state)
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
        parser.exit(1, f"Workflow failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
