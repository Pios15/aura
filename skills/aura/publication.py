"""GitHub publication with a durable record before each remote write."""
import os
from urllib.parse import urlencode

import autonomy
from runtime import save


def branch_name(state):
    return f"aura/epic-{state['epic']}-{state['head'][:12]}"


def verify_target(state, repo, git):
    url = f"https://github.com/{state['github']}.git"
    ref = "refs/heads/" + state["target"]
    target = git(repo, "ls-remote", "--refs", url, ref).split()
    if target != [state["base"].encode(), ref.encode()]:
        raise ValueError("Target branch moved. Replan and verify the updated integration base.")
    return url


def validate_pr(pr, state, draft):
    slug = state["github"].lower()
    try:
        valid = (pr["head"]["sha"] == state["head"] and pr["state"] == "open"
                 and pr["head"]["ref"] == branch_name(state) and pr["base"]["ref"] == state["target"]
                 and pr["base"]["sha"] == state["base"]
                 and all(pr[k]["repo"]["full_name"].lower() == slug for k in ("head", "base"))
                 and bool(pr["html_url"]) and pr.get("draft") is draft)
    except (KeyError, AttributeError, TypeError):
        valid = False
    if not valid:
        raise ValueError("PR does not match approved publication. Reconcile before retrying.")


def find(state, github):
    owner = state["github"].split("/")[0]
    params = urlencode(dict(state="all", head=owner + ":" + branch_name(state)))
    matches = github(f"repos/{state['github']}/pulls?" + params)
    if not isinstance(matches, list) or len(matches) > 1:
        raise ValueError("Ambiguous PR history for the publication branch")
    return matches


def request(state, draft):
    links = " ".join(f"#{t['issue']}" for t in state["tasks"].values() if t["issue"])
    if state.get("single_issue"):
        title = f"Resolve issue #{state['epic']}"
        summary = f"Issue #{state['epic']}"
    elif state.get("local_objective"):
        title = state.get("public_title", f"AURA change {state['epic']}")
        summary = "Scoped local assignment"
    else:
        title = f"Complete epic #{state['epic']}"
        summary = f"Epic #{state['epic']}\n\nAssignments {links}"
    checks = (f"Verified commit `{state['head']}` against policy base `{state['base']}`.\n\n"
              f"Independent review and combined verification passed for {len(state['tasks'])} "
              "assignment(s). Human review and merge are pending.")
    interrupted = sum(bool(t.get("recheck_interrupted")) for t in state["tasks"].values())
    rechecked = sum("recheck" in task for task in state["tasks"].values()) - interrupted
    if interrupted:
        checks += (f"\n\nVerification was interrupted for {interrupted} assignment(s). "
                   "The same patches passed fresh independent verification.")
    if rechecked:
        checks += (f"\n\nEarlier verification failed for {rechecked} assignment(s). "
                   "The same patches passed an explicit recheck. Inspect the failure before merging.")
    return dict(title=title, head=branch_name(state), draft=draft, base=state["target"],
                body=summary + "\n\n" + checks)


def receipt(state, draft):
    prior = state.get("publication", {})
    if prior and (prior["sha"] != state["head"] or prior["branch"] != branch_name(state)
                  or prior.get("draft", False) is not draft):
        raise ValueError("Retry with the originally approved head and publication mode")
    return prior.get("url")


def uncertain(prior):
    # Older workflows recorded a single intent before both writes.
    return bool(prior) and prior.get("phase") in (None, "creating") and not prior.get("url")


def reconcile_absent(root, state, github):
    prior = state.get("publication", {})
    if (not uncertain(prior) or prior["sha"] != state["head"]
            or prior["branch"] != branch_name(state)):
        raise ValueError("No outstanding PR creation for this head")
    if find(state, github):
        raise ValueError("A matching PR exists. Retry the original publication to reconcile it.")
    prior["phase"] = "confirmed_absent"
    save(root / "state.json", state)


def deliver(root, state, git, github, url, now, draft, grant):
    branch = branch_name(state)
    if branch == state["target"]:
        raise ValueError("Refusing to push to the target")
    prior = state.get("publication", {})
    recorded = receipt(state, draft)
    if recorded:
        print(recorded)
        return
    repo = root / "objects.git"
    ref = "refs/heads/" + branch
    existing = git(repo, "ls-remote", "--refs", url, ref).split()
    if existing and existing != [state["head"].encode(), ref.encode()]:
        raise ValueError("Publication branch already points to another commit")
    matches = find(state, github)
    if matches:
        validate_pr(matches[0], state, draft)
        if not existing:
            raise ValueError("The PR branch is missing")
    elif uncertain(prior):
        raise ValueError("PR creation outcome unknown. Inspect GitHub before confirming absence.")
    intent = dict(sha=state["head"], approver=os.getuid(), approved=now(), branch=branch,
                  draft=draft, grant=grant["id"] if grant else None)
    state["publication"] = intent

    def before_write(phase):
        intent["phase"] = phase
        save(root / "state.json", state)
        autonomy.checkpoint(root, grant)

    if matches:
        pr = matches[0]
    else:
        if not existing:
            before_write("pushing")
            # An empty expected value makes this a create-only push, even if a
            # competing writer creates the branch after the remote lookup.
            git(repo, "push", "--force-with-lease=" + ref + ":", url, state["head"] + ":" + ref)
        verify_target(state, repo, git)
        before_write("creating")
        pr = github(f"repos/{state['github']}/pulls", body=request(state, draft))
        validate_pr(pr, state, draft)
    intent.update(phase="published", url=pr["html_url"])
    for task in state["tasks"].values():
        task["pr"] = intent["url"]
    save(root / "state.json", state)
    print(intent["url"])
