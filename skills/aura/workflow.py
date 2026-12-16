"""Plan, dispatch, review, integrate and publish a durable AURA epic."""
import argparse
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
from runtime import DISPATCH_DEFAULTS, model_options, project_config, role_settings, worker_flags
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


def initialize(args, root):
    tasks = json.loads(args.plan.read_text())
    plan = list(requests(args.github, args.epic, tasks))
    target = args.target
    git(args.repo, "check-ref-format", "refs/heads/" + target)
    base = output("git", "-C", str(args.repo), "rev-parse", "--verify", "--end-of-options",
                  args.base + "^{commit}")
    config = project_config(args.repo)
    worker = role_settings(config, "operator", args)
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
        revision = issue_revision(args.github, number, title, body) if number else None
        records[task["id"]] = dict(title=title, body=body, issue=number, revision=revision,
                                    depends=task.get("depends_on", []), state="planned", runs=[])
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
             base=base, head=base, image=image, worker=worker, dispatch=config["dispatch"],
             tasks=records, created=now(), plan_approver=os.getuid()))
        staging.rename(root)


def current(task, state):
    if task["issue"] and issue_revision(state["github"], task["issue"], task["title"],
                                        task["body"]) != task["revision"]:
        raise ValueError(f"Issue #{task['issue']} revision changed. Review a new plan.")


def task_bytes(task):
    text = task["title"] + "\n\n" + task["body"]
    if task.get("reason"):
        text += "\n\nReview feedback\n\n" + task["reason"]
    return (text + "\n").encode()


def approval(state, task):
    fields = [state["github"], state["epic"], state["base"], state["image"],
                task["revision"], task["depends"], digest(task_bytes(task)), task["volume"]]
    # Plans created before model selection retain their original approval hash.
    if "worker" in state:
        fields.append(state["worker"])
    return sha(fields)


def runner(root, state, base, *args):
    return [sys.executable, str(Path(__file__).with_name("run.py")), "--repo",
            str(root / "objects.git"), "--base", base, "--policy-base", state["base"],
            "--image", state["image"], *worker_flags(state.get("worker")), *map(str, args)]


def dispatch(root, state, jobs, retries, save_state, lease):
    if jobs < 1 or retries < 0:
        raise ValueError("Use positive jobs and nonnegative retries")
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
        current(task, state)
        if task["approval"] != approval(state, task):
            raise ValueError(f"Stale approval for {key}")
        queue.append((key, task))
        volumes.add(task["volume"])
    failed = False
    for attempt in range(retries + 1):
        work = []
        for key, task in queue:
            task["state"] = "running"
            task["run_base"] = state["head"]
            taskfile = root / (key + ".md")
            taskfile.write_bytes(task_bytes(task))
            destination = key + "-" + uuid.uuid4().hex
            task["runs"].append(destination)
            cmd = runner(root, state, task["run_base"], "--task", taskfile,
                         "--auth-volume", task["volume"], "--output", root / destination)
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
                    queue.append((key, task))
                else:
                    task["state"] = "failed" if code else "review"
                    failed |= bool(code)
                save_state()
        if not queue:
            break
    return int(failed)


def integrate(root, state, key, task, approved_hash):
    run = root / task["runs"][-1]
    result = json.loads((run / "result.json").read_text())
    patch = (run / "changes.patch").read_bytes()
    if (task["state"] != "review" or result["status"] != "passed"
            or result.get("requested_worker") != state.get("worker")
            or result["image"] != state["image"] or result["base"] != task["run_base"]
            or result["policy_base"] != state["base"] or result["input_sha256"] != digest(task_bytes(task))
            or digest(patch) != approved_hash or result["patch_sha256"] != approved_hash):
        raise ValueError("Review approval does not match the successful candidate")
    current(task, state)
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


def publish(root, state, approved_head):
    if approved_head != state["head"] or any(t["state"] != "integrated" for t in state["tasks"].values()):
        raise ValueError("Publication requires review and combined verification of every assignment")
    if state.get("publication", {}).get("url"):
        print(state["publication"]["url"])
        return
    for task in state["tasks"].values():
        current(task, state)
    slug = state["github"]
    branch = f"aura/epic-{state['epic']}-{approved_head[:12]}"
    repo = root / "objects.git"
    url = f"https://github.com/{slug}.git"
    remote_target = git(repo, "ls-remote", "--refs", url, "refs/heads/" + state["target"]).split()
    if not remote_target or remote_target[0].decode() != state["base"]:
        raise ValueError("Target branch moved. Replan and verify the updated integration base.")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github", required=True, help="GitHub.com OWNER/REPO")
    parser.add_argument("--epic", required=True, type=int)
    subs = parser.add_subparsers(dest="action", required=True)
    init = subs.add_parser("plan")
    model_options(init)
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
                initialize(args, root)
                print(root)
                return 0
            path = root / "state.json"
            state = json.loads(path.read_text())
            def persist():
                save(path, state)
            if args.action == "archive":
                archived = root.with_name(root.name + "-" + uuid.uuid4().hex)
                root.rename(archived)
                print(archived)
                return 0
            if args.action == "status":
                print(json.dumps(state, indent=2))
                return 0
            if args.action == "dispatch":
                defaults = state.get("dispatch", DISPATCH_DEFAULTS)
                jobs = defaults["jobs"] if args.jobs is None else args.jobs
                retries = defaults["retries"] if args.retries is None else args.retries
                return dispatch(root, state, jobs, retries, persist, lease)
            if args.action == "publish":
                publish(root, state, args.approved_head)
            else:
                task = state["tasks"][args.id]
                if args.action == "approve":
                    if task["state"] not in ("planned", "rejected", "failed", "interrupted"):
                        raise ValueError("Task is already approved, running, in review or integrated")
                    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", args.volume):
                        raise ValueError("Invalid login volume")
                    current(task, state)
                    task.update(volume=args.volume, approver=os.getuid(), approved=now(), state="approved")
                    task["approval"] = approval(state, task)
                elif args.action == "reject":
                    if task["state"] != "review":
                        raise ValueError("Expected an assignment awaiting review")
                    task.update(state="rejected", reason=args.reason)
                else:
                    integrate(root, state, args.id, task, args.patch_sha256)
            persist()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Workflow failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
