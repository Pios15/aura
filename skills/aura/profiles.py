"""Named session limits and prospective role counts. Profiles never grant rights."""
from dataclasses import asdict, dataclass
import re
from typing import Optional


@dataclass(frozen=True)
class Profile:
    minutes: int
    max_tasks: int
    session_tokens: Optional[int] = None


BUILTINS = {"quick": Profile(15, 1), "standard": Profile(45, 1), "extended": Profile(240, 4)}


def validate(name: str, values: dict) -> Profile:
    if name in BUILTINS or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name):
        raise ValueError(f"Reserved or invalid profile name: {name}")
    if not isinstance(values, dict) or values.keys() - {"minutes", "max_tasks", "session_tokens"}:
        raise ValueError(f"Invalid settings for profile {name}")
    for key in ("minutes", "max_tasks", "session_tokens"):
        if key == "session_tokens" and key not in values:
            continue
        if type(values.get(key)) is not int or values[key] <= 0:
            raise ValueError(f"profiles.{name}.{key} must be a positive integer")
    if values["minutes"] > 1440:
        raise ValueError("Profiles cannot exceed 24 hours")
    return Profile(**values)


def resolve(args, config: dict) -> None:
    profile = BUILTINS.get(args.profile)
    if profile is None:
        if args.profile not in config["profiles"]:
            raise ValueError("Unknown profile. Choose quick, standard, extended or a configured profile")
        profile = validate(args.profile, config["profiles"][args.profile])
    args.hours = profile.minutes / 60
    args.profile_limits = dict(name=args.profile, **asdict(profile))
    if profile.session_tokens and args.session_tokens and args.session_tokens > profile.session_tokens:
        raise ValueError("Requested session threshold exceeds profile limit")


def role_limits(state: dict, args) -> dict:
    """Upper bound before sharing reviews. Count only eligible work in this grant."""
    tasks = state["tasks"]
    if args.action in ("retry", "resume", "correct"):
        selected = {args.task: tasks[args.task]}
    else:
        selected = {k: t for k, t in tasks.items() if t["state"] in ("approved", "running", "review")}
    profile = getattr(args, "profile_limits", None)
    if profile and len(selected) > profile["max_tasks"]:
        raise ValueError(f"Profile covers {profile['max_tasks']} tasks, requested {len(selected)}")
    operators = reviews = corrections = 0
    limits = state.get("limits", {})
    for key, task in selected.items():
        verdict = task.get("review", {}).get("verdict")
        pending = task["state"] == "approved" and task.get("grant_required") == "correction"
        initial = task["state"] == "approved" or args.action == "retry"
        correction = args.correct_once and not pending and (initial or verdict in (None, "changes_requested"))
        needed = int(initial) + int(correction)
        operators += needed
        corrections += int(correction or (pending and args.correct_once))
        reviews += int(args.action != "retry" and (initial or not verdict)) + int(correction)
        cap = limits.get("attempts_per_task", 0)
        if args.correct_once and cap and len(task["runs"]) + needed > cap:
            raise ValueError(f"{key} needs {needed} more Operator attempt(s) including correction, "
                             f"but attempts_per_task={cap} with {len(task['runs'])} already used. "
                             "Review the project limit before planning or omit automatic correction.")
    return dict(tasks=len(selected), operator_attempts=operators, review_sessions=reviews,
                corrections=corrections)
