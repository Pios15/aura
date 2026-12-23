"""Build a local plan from one objective or a reviewed file and explicit CLI limits."""
import argparse
from dataclasses import dataclass
import json

import autonomy


@dataclass(frozen=True)
class LocalPlan:
    tasks: list[dict]
    approvals: dict[str, argparse.Namespace]
    public_title: str


def unique_fields(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"Duplicate local plan field {key!r}")
        record[key] = value
    return record


def check_title(title):
    if not isinstance(title, str) or not title.strip() or len(title) > 120 or not title.isprintable():
        raise ValueError("Supply a printable public title up to 120 characters")


def build(args) -> LocalPlan:
    autonomy.validate_scope(args.allow)
    title = args.title if args.title is not None else f"Implement local objective {args.epic}"
    check_title(title)
    if args.action == "do":
        if not args.objective.strip():
            raise ValueError("Provide a nonempty objective")
        tasks = [dict(id="objective", title=title, scope=args.objective, allowed_files=args.allow,
                      acceptance="Meet the objective within scope. Leave sensitive decisions to humans.",
                      verification="Pass the pinned project verifier and preserve regression coverage.")]
    else:
        if not args.image or not args.volume_prefix:
            raise ValueError("Local plans require a trusted image and login volume prefix")
        tasks = json.loads(args.plan.read_bytes(), object_pairs_hook=unique_fields)
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("Provide a nonempty local plan")
    if not 1 <= args.jobs <= 16 or (args.shared_review and args.jobs < 2):
        raise ValueError("Choose 1–16 jobs and at least two for shared review")
    required = {"id", "title", "scope", "acceptance", "verification", "allowed_files"}
    approvals = {}
    for index, task in enumerate(tasks):
        if (not isinstance(task, dict) or not required.issubset(task)
                or set(task) - required - {"depends_on"} or not isinstance(task["id"], str)
                or not isinstance(task.get("depends_on", []), list)
                or any(not isinstance(dep, str) for dep in task.get("depends_on", []))):
            raise ValueError("Expected a local assignment with allowed_files and no issue or extra fields")
        check_title(task["title"])
        autonomy.validate_scope(task["allowed_files"])
        if not set(task["allowed_files"]).issubset(args.allow):
            raise ValueError("Local assignment requests files outside --allow")
        volume = args.volume if args.action == "do" else args.volume_prefix + str(1 + index % args.jobs)
        approvals[task["id"]] = argparse.Namespace(
            id=task["id"], simple=args.simple, volume=volume, allow=task["allowed_files"],
            reuse=False, interactive=False, grant_required="objective")
    return LocalPlan(tasks, approvals, title)
