"""Preview or publish an approved epic breakdown with the host's GitHub CLI."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from runtime import claims, digest, save, state_dir


def requests(repo, epic, tasks):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or epic < 1:
        raise ValueError("Provide owner/repository and a positive epic number")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("Provide a nonempty JSON array of assignments")
    seen = set()
    for task in tasks:
        key = task["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key) or key in seen:
            raise ValueError(f"Invalid or duplicate assignment ID: {key}")
        dependencies = task.get("depends_on", [])
        if not isinstance(dependencies, list) or any(dep not in seen for dep in dependencies):
            raise ValueError(f"{key}: list prerequisites before dependent assignments")
        sections = [f"Epic: #{epic}"]
        for field in ("title", "scope", "acceptance", "verification"):
            if not isinstance(task[field], str) or not task[field].strip():
                raise ValueError(f"{key}: missing {field}")
            if "<!-- aura:" in task[field]:
                raise ValueError(f"{key}: reserved issue marker in {field}")
        for field in ("scope", "acceptance", "verification"):
            sections.append(f"## {field.title()}\n\n{task[field]}")
        if dependencies:
            sections.append("Depends on: " + ", ".join(dependencies))
        marker = f"<!-- aura:{epic}/{key} -->"
        yield marker, task["title"], "\n\n".join([*sections, marker])
        seen.add(key)


def github(*args, body=None):
    command = ["gh", "api", "--hostname", "github.com", *args]
    if body is not None:
        command.extend(["--input", "-"])
    result = subprocess.run(command, input=json.dumps(body) if body else None,
                            capture_output=True, text=True, check=True, timeout=120)
    if "--paginate" in args:
        pages = []
        remaining = result.stdout.lstrip()
        while remaining:
            page, end = json.JSONDecoder().raw_decode(remaining)
            pages.append(page)
            remaining = remaining[end:].lstrip()
        return pages
    return json.loads(result.stdout)


def repository_issues(endpoint, api):
    pages = api("--paginate", endpoint + "?state=all&per_page=100")
    return [issue for page in pages for issue in page if "pull_request" not in issue]


def matches_plan(issue, title, body, marker):
    actual = (issue.get("body") or "").strip()
    return issue["title"] == title and actual in (body.strip(), body.removesuffix(marker).strip())


def reconcile(repo, epic, assignment, plan, journal, adopt, api=github):
    marker = f"<!-- aura:{epic}/{assignment} -->"
    entries = {key: (title, body) for key, title, body in plan}
    if marker not in entries:
        raise ValueError("Assignment is absent from the approved plan")
    known = json.loads(journal.read_text()) if journal.exists() else {}
    if marker not in known or known[marker] is not None:
        raise ValueError("Only an unresolved creation attempt can be reconciled")
    title, body = entries[marker]
    issues = repository_issues(f"repos/{repo}/issues", api)
    marked = [i for i in issues if marker in (i.get("body") or "").splitlines()]
    if adopt is None:
        if marked or any(matches_plan(i, title, body, marker) for i in issues):
            raise ValueError("A matching issue exists. Inspect it before adopting an issue number.")
        del known[marker]
    else:
        issue = next((i for i in issues if i["number"] == adopt), None)
        if (issue is None or adopt == epic or adopt in known.values()
                or any(i["number"] != adopt for i in marked)
                or issue["title"] != title or (issue.get("body") or "").strip() != body.strip()):
            raise ValueError("Issue identity or contents conflict with the approved assignment")
        known[marker] = adopt
    save(journal, known)


def publish(repo, epic, plan, api=github, journal=None, link=False):
    known = json.loads(journal.read_text()) if journal and journal.exists() else {}
    endpoint = f"repos/{repo}/issues"
    parent = api(f"{endpoint}/{epic}")
    if "pull_request" in parent:
        raise ValueError("Select an epic issue rather than a pull request")
    existing = repository_issues(endpoint, api)
    children = f"{endpoint}/{epic}/sub_issues"
    linked = {i["id"] for page in api("--paginate", children) for i in page} if link else set()
    for marker, title, body in plan:
        matches = [i for i in existing if marker in (i.get("body") or "").splitlines()]
        if len(matches) > 1:
            raise ValueError(f"Multiple issues claim {marker}")
        if marker in known:
            number = known[marker]
            if not matches or (number is not None and matches[0]["number"] != number):
                raise ValueError(f"Unresolved issue identity for {marker}. Reconcile with GitHub before retrying.")
        if matches:
            issue = matches[0]
            if issue["title"] != title or (issue.get("body") or "").strip() != body.strip():
                raise ValueError(f"Approved plan differs from issue #{issue['number']}")
        else:
            if journal:
                known[marker] = None
                save(journal, known)
            issue = api(endpoint, body={"title": title, "body": body})
        known[marker] = issue["number"]
        if journal:
            save(journal, known)
        if link and issue["id"] not in linked:
            api(children, body={"sub_issue_id": issue["id"]})
            linked.add(issue["id"])
        print(issue["html_url"], flush=True)


def main(*, render_issues=requests, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--epic", required=True, type=int)
    parser.add_argument("--plan", required=True, type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--reconcile", metavar="ID", help="Resolve a pending create in the local journal")
    actions.add_argument("--publish", action="store_true", help="Create missing issues")
    resolution = parser.add_mutually_exclusive_group()
    resolution.add_argument("--adopt", type=int, metavar="ISSUE")
    resolution.add_argument("--confirm-absent", action="store_true")
    args = parser.parse_args(argv)
    if (args.reconcile is not None) != (args.adopt is not None or args.confirm_absent):
        parser.error("--reconcile requires either --adopt ISSUE or --confirm-absent")
    if args.adopt is not None and args.adopt < 1:
        parser.error("--adopt requires a positive issue number")
    try:
        plan = list(render_issues(args.repo, args.epic, json.loads(args.plan.read_text())))
        if args.publish or args.reconcile is not None:
            key = f"issues:{args.repo.lower()}:{args.epic}"
            with claims(key):
                journal = state_dir() / (digest(key.encode()) + ".json")
                if args.reconcile is not None:
                    reconcile(args.repo, args.epic, args.reconcile, plan, journal, args.adopt)
                    print("Journal reconciled. Use --publish to resume the approved plan.")
                else:
                    publish(args.repo, args.epic, plan, journal=journal, link=True)
        else:
            for _, title, body in plan:
                print(f"# {title}\n\n{body}\n")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Intake failed: {error}\n")


if __name__ == "__main__":
    main()
