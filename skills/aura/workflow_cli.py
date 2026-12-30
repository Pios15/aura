"""Argument compatibility for the public workflow.py helper and short CLI."""
import argparse
from pathlib import Path
import re

from runtime import model_options
from operator_sandbox import NESTED


def sandbox_option(parser):
    parser.add_argument("--operator-sandbox", choices=[NESTED], help="Opt into filtered nested Operator namespaces")


def duration_options(parser):
    duration = parser.add_mutually_exclusive_group(required=True)
    duration.add_argument("--hours", type=float)
    duration.add_argument("--profile", help="quick, standard, extended or a named project profile")


def continuation_options(parser, action):
    parser.add_argument("task")
    duration_options(parser)
    parser.add_argument("--session-tokens", type=int)
    parser.add_argument("--confirm", metavar="PREVIEW_DIGEST")
    if action in ("retry", "resume"):
        parser.add_argument("--wait-minutes", type=int, help="Delay a confirmed provider-limit continuation")
    if action == "retry":
        parser.add_argument("--accept-unknown", action="store_true")
    else:
        parser.add_argument("--draft", action="store_true")
    parser.set_defaults(draft=False, jobs=1, shared_review=False, plan=None, allow=None, correct_once=action == "correct",
                        simple=False, title=None, tokens=None)


def grant_options(auto, action):
    duration_options(auto)
    sandbox_option(auto)
    auto.add_argument("--preview", action="store_true")
    auto.add_argument("--allow", action="append", required=action == "do")
    auto.add_argument("--session-tokens", type=int, help="Combined Operator and Reviewer threshold")
    auto.add_argument("--correct-once", action="store_true")
    auto.add_argument("--draft", action="store_true")
    auto.add_argument("--simple", action="store_true")
    auto.add_argument("--tokens", type=int)
    auto.add_argument("--title", help="Public title for a new local plan")
    if action == "auto":
        auto.add_argument("--plan", type=Path)
        auto.add_argument("--jobs", type=int, default=1)
        auto.add_argument("--shared-review", action="store_true")
    else:
        auto.set_defaults(jobs=1, shared_review=False)


def validate_grant_options(parser, args):
    if args.action in ("auto", "do", "retry", "resume", "correct") and args.session_tokens is not None and args.session_tokens <= 0:
        parser.error("--session-tokens must be positive")
    if args.action in ("retry", "resume", "correct") and not args.profile and not args.session_tokens:
        parser.error("Choose --profile or supply --hours and --session-tokens")
    if getattr(args, "wait_minutes", None) is not None and not 1 <= args.wait_minutes <= 10080:
        parser.error("--wait-minutes must be between 1 and 10080")
    if args.action == "auto" and args.plan is None:
        if args.operator_sandbox:
            parser.error("Operator sandbox is pinned at planning time")
        if args.simple or args.title is not None or args.tokens is not None:
            parser.error("--simple, --title and --tokens require a new local plan")


def parse(argv=None):
    parser = argparse.ArgumentParser(description="Plan, execute, review and publish a durable AURA epic.")
    parser.add_argument("--github", required=True, help="GitHub.com OWNER/REPO")
    parser.add_argument("--epic", required=True, type=int)
    subs = parser.add_subparsers(dest="action", required=True)
    init = subs.add_parser("plan")
    model_options(init)
    sandbox_option(init)
    init.add_argument("--tokens", type=int)
    init.add_argument("--repo", type=Path, default=Path.cwd())
    for name in ("target", "image"):
        init.add_argument("--" + name, required=True)
    init.add_argument("--from-issues", action="store_true", help="Resolve every assignment from linked GitHub issues")
    init.add_argument("--base", default="HEAD")
    source = init.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", type=Path)
    source.add_argument("--single-issue", action="store_true")
    for action in ("retry", "resume", "correct"):
        sub = subs.add_parser(action)
        continuation_options(sub, action)
        sub.add_argument("--target", required=True)
    for action in ("auto", "do"):
        auto = subs.add_parser(action)
        grant_options(auto, action)
        auto.add_argument("--target", required=True)
        if action == "do":
            auto.add_argument("--objective", required=True)
            auto.add_argument("--image", required=True)
            auto.add_argument("--volume", required=True)
        else:
            auto.add_argument("--image")
            auto.add_argument("--volume-prefix")
    subs.add_parser("status")
    subs.add_parser("evidence")
    subs.add_parser("recover")
    subs.add_parser("reverify").add_argument("id")
    subs.add_parser("reconcile-pr").add_argument("--confirm-absent", action="store_true", required=True)
    subs.add_parser("archive", help="Move this epic aside and allow planning a new revision")
    approve = subs.add_parser("approve")
    approve.add_argument("id")
    approve.add_argument("--allow", action="append")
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
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", args.github) or args.epic < 1:
        parser.error("Provide a GitHub repository and positive epic number")
    validate_grant_options(parser, args)
    args.github = args.github.lower()
    return args
