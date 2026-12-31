"""Offline cross-check of nested-v1 against the pinned Moby default for amd64."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/aura"))
from operator_sandbox import nested_profile, PROFILE_SHA


BASE_SHA = "3320527d4568265ac97a077609b1bfd4cfd0d789eeb9239b7e094b1526675406"


def check(raw):
    if hashlib.sha256(raw).hexdigest() != BASE_SHA:
        raise ValueError("Wrong baseline. Use the exact revision in docs/sandbox.md")
    baseline = json.loads(raw)
    profile = nested_profile()
    if hashlib.sha256(profile).hexdigest() != PROFILE_SHA:
        raise ValueError("Profile digest mismatch")
    candidate = json.loads(profile)
    if any(candidate[key] != baseline[key] for key in ("defaultAction", "defaultErrnoRet")):
        raise ValueError("Changed default denial")

    # Only use unconditional allows and the amd64 arch_prctl exception.
    rules = baseline["syscalls"]
    common = set()
    for rule in rules:
        if rule["action"] != "SCMP_ACT_ALLOW" or rule.get("args") or rule.get("excludes"):
            continue
        if not rule.get("includes") or "amd64" in rule["includes"].get("arches", []):
            common.update(rule["names"])
    exceptions = set()
    for rule in candidate["syscalls"]:
        if rule["action"] != "SCMP_ACT_ALLOW":
            continue
        for name in set(rule["names"]) - common:
            args = rule.get("args", [])
            if any(name in r["names"] and r["action"] == "SCMP_ACT_ALLOW" and
                   r.get("args") == args and not r.get("includes") and not r.get("excludes")
                   for r in rules):
                continue
            if name == "socket" and any(args == [dict(index=0, op="SCMP_CMP_EQ", value=domain)]
                                        for domain in (1, 2)):
                # The pinned baseline permits all domains below 3.
                continue
            if name == "clone" and args == [dict(index=0, op="SCMP_CMP_MASKED_EQ",
                                                value=0x7e020000, valueTwo=0)]:
                # The pinned no-CAP_SYS_ADMIN rule defaults valueTwo to zero.
                continue
            exceptions.add(name)
    if exceptions != {"clone", "unshare", "mount", "pivot_root", "umount2"}:
        raise ValueError(f"Unexpected difference from Moby: {sorted(exceptions)}")
    print("nested-v1", PROFILE_SHA)
    print("Additional syscall permissions:", ", ".join(sorted(exceptions)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    check(parser.parse_args().baseline.read_bytes())
