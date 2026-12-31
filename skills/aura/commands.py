"""Short commands for projects using the trusted AURA launcher."""
import argparse
import importlib.util
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

import autonomy
import monitor
import issues
import preflight
import workflow
import workflow_cli
from contracts import load_state
from runtime import digest, image_id, local_docker, project_config, state_dir

ISSUE_ACTIONS = {"preview-issues": [], "publish-issues": ["--publish"], "reconcile-issues": []}
WORKFLOW_ACTIONS = ("retry", "resume", "correct", "plan", "approve", "dispatch", "status", "evidence", "recover", "reverify", "reconcile-pr", "review", "accept", "reject", "archive", "publish")
ROLE_ACTIONS = ("coordinator", "reviewer")
ALIASES = {"run": "dispatch", "preview": "preview-issues", "create-issues": "publish-issues"}


def doctor(project, argv):
    parser = argparse.ArgumentParser(prog="aura doctor")
    parser.add_argument("--full", action="store_true")
    source = parser.add_mutually_exclusive_group()
    workflow_cli.sandbox_option(source)
    source.add_argument("--epic", type=int)
    parser.add_argument("--slot", type=int, action="append")
    args = parser.parse_args(argv)
    if (args.operator_sandbox or args.epic is not None) and not args.full:
        parser.error("Use --full to check an Operator configuration")
    if args.slot and (not args.full or min(args.slot) < 1):
        parser.error("Use --full and positive slot numbers")
    project_config(Path.cwd())
    for name in ("git", "gh", "docker", "codex"):
        if not shutil.which(name):
            raise ValueError(f"Missing tool: {name}")
    adapter = load_adapter(project) if args.full else None
    operator = None
    image_ref = project["image"]
    if args.epic is not None:
        if args.epic < 1:
            parser.error("Use a positive epic number")
        github = project["github"].lower()
        key = f"workflow:{github}:{args.epic}"
        state = load_state(state_dir() / digest(key.encode()) / "state.json", github, args.epic)
        if state["target"] != project["target"]:
            raise ValueError("Configured target differs from planned target")
        image_ref = state["image"]
        operator = workflow.OperatorOptions.from_flags(state.get("operator_flags", []))
    elif adapter:
        if args.operator_sandbox:
            raise ValueError("Use --epic with a planned adapter workflow")
    elif args.operator_sandbox:
        operator = workflow.OperatorOptions.nested()
    else:
        operator = workflow.OperatorOptions(read_only=True, isolated_codex=True)
    docker = local_docker()
    image = image_id(docker, image_ref)
    if args.epic is not None and image != image_ref:
        raise ValueError("Pinned Operator image changed")
    print("Project configuration, host tools, rootless Docker and worker image checked.")
    if args.full:
        preflight.full(project, docker, image, list(dict.fromkeys(args.slot or [1])), operator)


def confirm(question):
    if not sys.stdin.isatty() or input(question + " [y/N] ").strip().lower() not in ("yes", "y"):
        raise ValueError("Approval cancelled")


def review_options(action, root, state, task_id):
    if action == "publish":
        if any(task["state"] != "integrated" for task in state["tasks"].values()):
            raise ValueError("All assignments must be integrated first")
        subprocess.run(["git", "--no-pager", "-C", str(root / "objects.git"), "diff",
                        "--no-ext-diff", "--no-textconv", state["base"], state["head"]], check=True)
        confirm(f"Publish this reviewed change to {state['github']} targeting {state['target']}?")
        return ["--approved-head", state["head"]]
    if action == "review":
        return task_id
    task = state["tasks"][task_id]
    if task["state"] != "review":
        raise ValueError("This assignment has no candidate awaiting review")
    run = root / task["runs"][-1]
    patch = (run / "changes.patch").read_bytes()
    print(patch.decode("utf-8", errors="replace").replace("\x1b", "\\x1b"))
    confirm(f"Accept this independently reviewed patch for {task_id}?")
    return [task_id, "--patch-sha256", digest(patch)]


def options(args, project, *, adapter=None):
    action = args.action
    if getattr(args, "operator_sandbox", None) and project.get("adapter"):
        raise ValueError("Custom policies must select their own Operator settings")
    if action == "list":
        monitor.list_epics(state_dir(), project["github"].lower(), args.json)
        return None
    if action in ("plan", "preview-issues", "publish-issues"):
        flags = ["--single-issue"] if getattr(args, "single_issue", False) else ["--plan", args.file]
        if action == "plan":
            flags.extend(["--image", project["image"]])
            if args.operator_sandbox:
                flags.extend(["--operator-sandbox", args.operator_sandbox])
            if args.tokens is not None:
                flags.extend(["--tokens", str(args.tokens)])
            if args.model:
                flags.extend(["--model", args.model])
        return flags
    if action in ("auto", "do", "retry", "resume", "correct"):
        if project.get("adapter"):
            api = getattr(adapter, "AUTONOMY_API", None)
            if type(api) is not int or api != workflow.AUTONOMY_API:
                raise ValueError("This adapter has no autonomous execution contract")
            if action == "do" or args.plan is not None:
                raise ValueError("Adapters require an existing approved epic for auto")
        flags = ["--profile", args.profile] if args.profile else ["--hours", str(args.hours)]
        flags.extend(["--target", project["target"]])
        if getattr(args, "preview", False):
            flags.append("--preview")
        if action in ("retry", "resume", "correct"):
            flags.append(args.task)
            if getattr(args, "wait_minutes", None):
                flags.extend(["--wait-minutes", str(args.wait_minutes)])
            if args.confirm is not None:
                flags.extend(["--confirm", args.confirm])
            if getattr(args, "accept_unknown", False):
                flags.append("--accept-unknown")
        for path in args.allow or ():
            flags.extend(["--allow", path])
        if action == "auto":
            flags.extend(["--jobs", str(args.jobs)])
            if args.shared_review:
                flags.append("--shared-review")
        if args.session_tokens is not None:
            flags.extend(["--session-tokens", str(args.session_tokens)])
        if args.correct_once and action != "correct":
            flags.append("--correct-once")
        if getattr(args, "draft", False):
            flags.append("--draft")
        if action == "do":
            if args.slot < 1:
                raise ValueError("Choose a positive Operator slot")
            flags.extend(["--objective", args.objective, "--image", project["image"],
                          "--volume", project["volume_prefix"] + str(args.slot)])
        elif args.plan is not None:
            flags.extend(["--plan", str(args.plan), "--image", project["image"],
                          "--volume-prefix", project["volume_prefix"]])
        if action == "do" or args.plan is not None:
            if args.operator_sandbox:
                flags.extend(["--operator-sandbox", args.operator_sandbox])
            if args.simple:
                flags.append("--simple")
            if args.tokens is not None:
                flags.extend(["--tokens", str(args.tokens)])
            if args.title is not None:
                flags.extend(["--title", args.title])
        return flags
    if action == "reverify":
        return [args.task]
    if action == "reconcile-pr":
        return ["--confirm-absent"]
    if action == "approve":
        if args.slot < 1:
            raise ValueError("Choose a positive Operator slot")
        flags = [args.task, "--volume", project["volume_prefix"] + str(args.slot)]
        if args.simple:
            flags.append("--simple")
        for path in args.allow or ():
            flags.extend(["--allow", path])
        if args.reuse:
            flags.append("--reuse")
        return flags
    if action == "reject":
        return [args.task, "--reason", args.reason]
    if action in ("review", "accept", "publish", "status", "watch", "cancel"):
        key = f"workflow:{project['github'].lower()}:{args.epic}"
        root = state_dir() / digest(key.encode())
        if not (root / "state.json").exists():
            raise ValueError(f"No plan for epic {args.epic}. Run aura plan {args.epic}.")
        if action in ("status", "watch"):
            try:
                monitor.display(root, watch=action == "watch", interval=getattr(args, "interval", 2),
                                machine=args.json, volume_prefix=project["volume_prefix"])
            except KeyboardInterrupt:
                pass  # The observer never owns or cancels an execution.
            return None
        state = load_state(root / "state.json", project["github"].lower(), args.epic)
        if action == "cancel":
            autonomy.cancel(root, state)
            return None
        return review_options(action, root, state, getattr(args, "task", None))
    if action in ROLE_ACTIONS:
        return [args.prompt]
    return []


def parse(argv):
    parser = argparse.ArgumentParser(prog="aura")
    subs = parser.add_subparsers(dest="action", required=True)
    login = subs.add_parser("login").add_mutually_exclusive_group(required=True)
    login.add_argument("--reviewer", action="store_true")
    login.add_argument("--slot", type=int)
    for action in ("retry", "resume", "correct"):
        sub = subs.add_parser(action)
        sub.add_argument("epic", type=int)
        workflow_cli.continuation_options(sub, action)
    subs.add_parser("list").add_argument("--json", action="store_true")
    for action in ("auto", "do"):
        sub = subs.add_parser(action)
        if action == "do":
            sub.add_argument("objective")
            sub.add_argument("--epic", type=int)
            sub.add_argument("--slot", type=int, default=1)
        else:
            sub.add_argument("epic", type=int, nargs="?")
        workflow_cli.grant_options(sub, action)
    for name in (*ALIASES, "plan", "approve", "status", "evidence", "watch", "cancel", "recover", "reverify", "reconcile-pr", "review", "accept", "reject",
                 "publish", "archive", *ROLE_ACTIONS):
        sub = subs.add_parser(name)
        if name in ROLE_ACTIONS:
            sub.add_argument("prompt")
            continue
        sub.add_argument("epic", type=int)
        if name in ("watch", "status"):
            sub.add_argument("--json", action="store_true")
        if name == "watch":
            sub.add_argument("--interval", type=int, default=2, choices=range(1, 61), metavar="SECONDS")
        if name in ("preview", "create-issues", "plan"):
            sub.add_argument("file", nargs="?")
        if name == "plan":
            workflow_cli.sandbox_option(sub)
            sub.add_argument("--single-issue", action="store_true")
            sub.add_argument("--tokens", type=int)
            sub.add_argument("--model")
        if name == "reconcile-pr":
            sub.add_argument("--confirm-absent", action="store_true", required=True)
        if name == "review":
            sub.add_argument("task", nargs="+")
        if name in ("approve", "accept", "reject", "reverify"):
            sub.add_argument("task")
        if name == "approve":
            sub.add_argument("--slot", type=int, default=1)
            sub.add_argument("--simple", action="store_true")
            sub.add_argument("--allow", action="append")
            sub.add_argument("--reuse", action="store_true")
        if name == "reject":
            sub.add_argument("reason")
    args = parser.parse_args(argv)
    args.action = ALIASES.get(args.action, args.action)
    if args.action == "plan" and args.single_issue and args.file is not None:
        parser.error("--single-issue cannot take a plan file")
    if hasattr(args, "file") and args.file is None:
        args.file = "plan.json"
    workflow_cli.validate_grant_options(parser, args)
    if args.action == "auto" and args.epic is None and args.plan is None:
        parser.error("Choose an existing epic or provide --plan FILE for a new local plan")
    if args.action in ("do", "auto") and args.epic is None:
        args.epic = 10000000 + secrets.randbelow(90000000)
    if getattr(args, "epic", 1) < 1:
        parser.error("Use a positive epic number")
    return args


def load_adapter(project):
    adapter = None
    if project.get("adapter"):
        path = Path(project["adapter"]).resolve()
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location("aura_project_adapter", path)
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        adapter.prepare_host()
    return adapter


def main(argv):
    try:
        project = json.loads(Path(".aura/project.json").read_text())
        if argv[:1] == ["doctor"]:
            return doctor(project, argv[1:])
        args = parse(argv)
        adapter = load_adapter(project)
        if args.action == "login":
            if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
                raise ValueError("Renew login in a private interactive terminal")
            return preflight.renew_login(project, args.slot)
        flags = options(args, project, adapter=adapter)
        if flags is None:
            return
        if args.action == "approve" and sys.stdin.isatty():
            flags.append("--interactive")
        args.options = flags
        args.app_config = None
        directory = Path(__file__).parent
        if adapter:
            return adapter.run_aura(directory, args)
        if args.action in ROLE_ACTIONS:
            return subprocess.call([sys.executable, "-B", str(directory / "session.py"), args.action, *flags])
        if args.action in ISSUE_ACTIONS:
            return issues.main(argv=["--repo", project["github"], "--epic", str(args.epic),
                                     *flags, *ISSUE_ACTIONS[args.action]])
        if args.action == "plan":
            flags.extend(["--target", project["target"], "--base", project["target"], "--from-issues"])
        return workflow.main(argv=["--github", project["github"], "--epic", str(args.epic),
                                   args.action, *flags])
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, EOFError) as error:
        sys.exit(f"AURA: {error}")
