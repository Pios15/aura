"""Preview or publish an approved epic breakdown with the host's GitHub CLI."""

import argparse
import json
from pathlib import Path
import re
import subprocess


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
        for field in ("scope", "acceptance", "verification"):
            sections.append(f"## {field.title()}\n\n{task[field]}")
        if dependencies:
            sections.append("Depends on: " + ", ".join(dependencies))
        marker = f"<!-- aura:{epic}/{key} -->"
        yield marker, task["title"], "\n\n".join([*sections, marker])
        seen.add(key)


def github(*args, body=None):
    command = ["gh", "api", *args]
    if body is not None:
        command.extend(["--input", "-"])
    result = subprocess.run(command, input=json.dumps(body) if body else None,
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def publish(repo, epic, plan, api=github):
    endpoint = f"repos/{repo}/issues"
    parent = api(f"{endpoint}/{epic}")
    if "pull_request" in parent:
        raise ValueError("Select an epic issue rather than a pull request")
    pages = api("--paginate", "--slurp", endpoint + "?state=all&per_page=100")
    existing = [i for page in pages for i in page if "pull_request" not in i]
    for marker, title, body in plan:
        matches = [i for i in existing if marker in (i.get("body") or "").splitlines()]
        if len(matches) > 1:
            raise ValueError(f"Multiple issues claim {marker}")
        if matches:
            issue = matches[0]
            if issue["title"] != title or issue["body"].strip() != body.strip():
                raise ValueError(f"Approved plan differs from issue #{issue['number']}")
        else:
            issue = api(endpoint, body={"title": title, "body": body})
        print(issue["html_url"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--epic", required=True, type=int)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--publish", action="store_true", help="Create missing issues")
    args = parser.parse_args()
    try:
        plan = list(requests(args.repo, args.epic, json.loads(args.plan.read_text())))
        if args.publish:
            publish(args.repo, args.epic, plan)
        else:
            for _, title, body in plan:
                print(f"# {title}\n\n{body}\n")
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Intake failed: {error}\n")


if __name__ == "__main__":
    main()
