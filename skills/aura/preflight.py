"""Non-billable checks for a local Operator slot and host Reviewer."""
import os
import re
import subprocess
import tempfile
import uuid

from runtime import bounded, claims, output

REVIEW_FLAGS = ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "--skip-git-repo-check", "--output-schema", "--output-last-message")
SLOT_CHECK = """
    test "$(id -u)" = 1000
    for tool in git tar timeout codex; do command -v "$tool" >/dev/null; done
    test -d /codex-home
    help=$(codex exec --help)
    for flag in --json --ignore-user-config --ignore-rules; do
        case "$help" in *"$flag"*) ;; *) exit 10 ;; esac
    done
    codex login status || exit 11
"""


def check_reviewer():
    # Keep provider diagnostics private, including login/account identifiers.
    with tempfile.TemporaryFile() as out, open(os.devnull, "wb") as discard:
        if bounded(["codex", "exec", "--help"], subprocess.DEVNULL, out, discard, 15, 262144):
            raise ValueError("Cannot inspect host Codex CLI")
        out.seek(0)
        help_text = out.read()
        missing = [flag for flag in REVIEW_FLAGS if flag.encode() not in help_text]
        if missing:
            raise ValueError("Host Codex CLI lacks review flags " + ", ".join(missing))
        if bounded(["codex", "login", "status"], subprocess.DEVNULL, discard, discard, 15, 262144):
            raise ValueError("Check the host Codex login for independent review")


def check_slot(docker, image, volume):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", volume):
        raise ValueError("Invalid Operator volume name")
    with claims("volume:" + volume), open(os.devnull, "wb") as discard:
        if bounded([*docker, "volume", "inspect", volume], subprocess.DEVNULL, discard, discard, 15, 262144):
            raise ValueError("Login volume unavailable")
        name = "aura-preflight-" + uuid.uuid4().hex
        cmd = [*docker, "run", "--rm", "--name", name, "--pull=never", "--log-driver=none",
               "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--user", "1000:1000", "--pids-limit=128", "--memory=1g", "--cpus=1",
               "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
               "--mount", f"type=volume,source={volume},target=/codex-home,readonly,volume-nocopy",
               "--env", "CODEX_HOME=/codex-home", "--entrypoint", "timeout",
               image, "-k", "2", "20", "sh", "-eu", "-c", SLOT_CHECK]
        try:
            code = bounded(cmd, subprocess.DEVNULL, discard, discard, 30, 262144)
            if code == 10:
                raise ValueError("Operator Codex CLI lacks required exec flags")
            if code == 11:
                raise ValueError("Check the slot's Codex login and read access")
            if code:
                raise ValueError("Check image tools and container startup")
        finally:
            subprocess.run([*docker, "rm", "-f", name], stdout=discard, stderr=discard, timeout=15)


def full(project, docker, image, slots):
    target = "refs/heads/" + project["target"]
    try:
        output("git", "check-ref-format", target)
        kind = output("git", "cat-file", "-t", target + ":.aura/verify.sh")
    except subprocess.CalledProcessError:
        raise ValueError("Missing local target branch or committed .aura/verify.sh") from None
    if kind != "blob":
        raise ValueError("Expected a committed verifier file")
    print("Found verifier on local target", target)
    failures = []
    for label, check in [("Host Reviewer", check_reviewer)] + [
            (f"Operator slot {slot}", lambda n=slot: check_slot(docker, image, project["volume_prefix"] + str(n)))
            for slot in slots]:
        try:
            check()
            print(label, "CLI and local login detected")
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            failures.append(f"{label} failed. {error}")
    print("Unverified: credential expiry, model access, quota, nested sandbox and remote writes.")
    if failures:
        raise ValueError("\n".join(failures))
