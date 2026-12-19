"""Plan, dispatch, review, integrate and publish a durable AURA epic."""
import argparse
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

from issues import github, requests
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
        records[task["id"]] = dict(title=title, body=body, issue=number, revision=revision,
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
        save(staging / "state.json", dict(github=args.github, epic=args.epic, target=target,
             base=base, head=base, image=image, worker=worker,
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
    return [sys.executable, str(Path(__file__).with_name("run.py")), "--repo",
            str(root / "objects.git"), "--base", base, "--policy-base", state["base"],
            "--timeout", str(limits["stage_seconds"]), "--max-bytes", str(limits["max_bytes"]),
            "--image", state["image"], *flags, *worker_flags(worker), *map(str, args)]


def usage_summary(attempts):
    tokens = cached = 0
    unknown = 0
    for attempt in attempts:
        path = Path(attempt["result"])
        report = json.loads(path.read_text()) if path.exists() else {}
        usage = report.get("usage")
        if usage:
            cached += usage.get("cached_input_tokens", 0)
            tokens += usage["input_tokens"] + usage["output_tokens"]
        else:
            unknown += 1
    return dict(attempts=len(attempts), estimated_cents=sum(a["cents"] for a in attempts),
                tokens=tokens, cached_input_tokens=cached, unknown_usage=unknown)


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
        previous = json.loads((root / run / "result.json").read_text())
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


def reserve_wave(root, state, queue, policy):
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
            save(path, today + pending)
        attempts.extend(pending)
    return pending


def dispatch(root, state, jobs, retries, save_state, lease, policy=DEFAULT):
    if not 1 <= jobs <= 16 or not 0 <= retries <= 5:
        raise ValueError("Use 1–16 jobs and 0–5 retries")
    queue = []
    volumes = set()
    for key, task in state["tasks"].items():
        if task["state"] == "running":
            last = root / task["runs"][-1]
            report = last / "result.json"
            if report.exists() and json.loads(report.read_text())["status"] == "passed":
                task["state"] = "review"
            else:
                task["state"] = "interrupted"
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
        reservations = reserve_wave(root, state, queue, policy)
        for (key, task), reservation in zip(queue, reservations):
            task["state"] = "running"
            task["run_base"] = state["head"]
            taskfile = root / (key + ".md")
            taskfile.write_bytes(policy.task_bytes(task))
            destination = Path(reservation["result"]).parent.name
            task["runs"].append(destination)
            cmd = runner(root, state, task["run_base"], "--task", taskfile,
                         "--auth-volume", task["volume"], "--output", root / destination, task=task)
            work.append((key, task, cmd))
        save_state()
        queue = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            # Orphaned runner children retain the epic lease until they finish.
            def invoke(cmd):
                return subprocess.call(cmd, pass_fds=lease)
            results = pool.map(invoke, [cmd for _, _, cmd in work])
            for (key, task, _), code in zip(work, results):
                if code == 75 and attempt < retries:
                    task["state"] = "approved"
                    queue.append((key, task))
                else:
                    task["state"] = "failed" if code else "review"
                    failed |= bool(code)
                save_state()
        if not queue:
            break
    return int(failed)


def integrate(root, state, key, task, approved_hash, policy=DEFAULT):
    run = root / task["runs"][-1]
    result = json.loads((run / "result.json").read_text())
    patch = (run / "changes.patch").read_bytes()
    if (task["state"] != "review" or result["status"] != "passed"
            or result.get("requested_worker") != task.get("worker", state.get("worker"))
            or result.get("reference_sha256") != task.get("reuse", {}).get("sha256")
            or result["image"] != state["image"] or result["base"] != task["run_base"]
            or result["policy_base"] != state["base"] or result["input_sha256"] != digest(policy.task_bytes(task))
            or digest(patch) != approved_hash or result["patch_sha256"] != approved_hash):
        raise ValueError("Review approval does not match the successful candidate")
    current(task, state, policy)
    policy.validate_candidate(root, state, key, task, patch, approved_hash)
    repo = root / "objects.git"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git(repo, "read-tree", state["head"], env=env)
        if patch:
            git(repo, "apply", "--cached", "--binary", "-", input=patch, env=env)
        tree = git(repo, "write-tree", env=env).decode().strip()
        head = git(repo, "-c", "user.name=AURA", "-c", "user.email=aura@localhost",
                   "commit-tree", tree, "-p", state["head"], "-m", task["title"]).decode().strip()
    # Verify the exact combined commit before making it available to dependents.
    check = root / ("combined-" + uuid.uuid4().hex)
    empty = root / "empty.patch"
    empty.write_bytes(b"")
    subprocess.run(runner(root, state, head, "--verify-patch", empty, "--output", check), check=True)
    git(repo, "update-ref", "refs/aura/integrated/" + key, head)
    task.update(state="integrated", commit=head, reviewer=os.getuid(), reviewed=now(),
                reviewed_patch=approved_hash, combined_check=check.name)
    state["head"] = head
    state.pop("publication", None)


def publish(root, state, approved_head, policy=DEFAULT):
    if approved_head != state["head"] or any(t["state"] != "integrated" for t in state["tasks"].values()):
        raise ValueError("Publication requires review and combined verification of every assignment")
    if state.get("publication", {}).get("url"):
        print(state["publication"]["url"])
        return
    for task in state["tasks"].values():
        current(task, state, policy)
    slug = state["github"]
    branch = f"aura/epic-{state['epic']}-{approved_head[:12]}"
    repo = root / "objects.git"
    url = f"https://github.com/{slug}.git"
    remote_target = git(repo, "ls-remote", "--refs", url, "refs/heads/" + state["target"]).split()
    if not remote_target or remote_target[0].decode() != state["base"]:
        raise ValueError("Target branch moved. Replan and verify the updated integration base.")
    policy.before_publish(state, approved_head)
    state["publication"] = dict(sha=approved_head, approver=os.getuid(), approved=now(), branch=branch)
    save(root / "state.json", state)
    git(repo, "push", url, approved_head + ":refs/heads/" + branch)
    pulls = f"repos/{slug}/pulls"
    from urllib.parse import urlencode
    params = urlencode(dict(state="all", head=slug.split("/")[0] + ":" + branch, base=state["target"]))
    matches = github(pulls + "?" + params)
    if matches:
        pr = matches[0]
        if pr["head"]["sha"] != approved_head or pr["state"] != "open":
            raise ValueError("The published branch already has a closed or different PR")
    else:
        references = " ".join(f"#{t['issue']}" for t in state["tasks"].values() if t["issue"])
        pr = github(pulls, body=dict(title=f"Complete epic #{state['epic']}", head=branch,
                    base=state["target"], body=f"Epic #{state['epic']}\n\nAssignments {references}"))
    state["publication"]["url"] = pr["html_url"]
    for task in state["tasks"].values():
        task["pr"] = pr["html_url"]
    print(pr["html_url"])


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
    subs.add_parser("status")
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
            if args.action == "plan":
                initialize(args, root, policy)
                print(root)
                return 0
            path = root / "state.json"
            state = json.loads(path.read_text())
            if args.action not in ("status", "archive") and (
                    state.get("policy", "default") != policy.name or
                    state.get("operator_flags", []) != policy.configure_operator().flags()):
                raise ValueError("Workflow policy changed. Archive and replan.")
            def persist():
                save(path, state)
            if args.action == "archive":
                archived = root.with_name(root.name + "-" + uuid.uuid4().hex)
                # Daily metering must keep finding reports after an archive.
                with claims("daily-budget"):
                    ledger = state_dir() / ("usage-" + now()[:10] + ".json")
                    if ledger.exists():
                        entries = json.loads(ledger.read_text())
                        for entry in entries:
                            path = Path(entry["result"])
                            if path.is_relative_to(root):
                                entry["result"] = str(archived / path.relative_to(root))
                        save(ledger, entries)
                    root.rename(archived)
                print(archived)
                return 0
            if args.action == "status":
                state["usage"] = usage_summary(state.get("attempts", []))
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "dispatch":
                defaults = state.get("dispatch", DISPATCH_DEFAULTS)
                jobs = defaults["jobs"] if args.jobs is None else args.jobs
                retries = defaults["retries"] if args.retries is None else args.retries
                return dispatch(root, state, jobs, retries, persist, lease, policy)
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
                    integrate(root, state, args.id, task, args.patch_sha256, policy)
            persist()
    except (OSError, ValueError, KeyError, EOFError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Workflow failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
