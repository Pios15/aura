"""Non-billable checks for a local Operator slot and host Reviewer."""
import os
import re
import shlex
import subprocess
import tempfile
import uuid

from operator_sandbox import NESTED, OperatorOptions, docker_options
from runtime import bounded, claims, image_id, local_docker, output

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


def check_sandbox(docker, image, operator=OperatorOptions(read_only=True, isolated_codex=True)):
    """Exercise the Operator filter without any credential or project mount."""
    if operator.nested_bubblewrap:
        raise ValueError("Cannot attest a legacy unconfined adapter with the filtered probe")
    with docker_options(operator) as security:
        _probe_shell(docker, image, security, operator)


def _probe_shell(docker, image, security, operator):
    """Start a local Codex shell with no project, login mount or network."""
    name = "aura-sandbox-" + uuid.uuid4().hex
    settings = ' -c sandbox_workspace_write.network_access=false' if operator.isolated_codex else ''
    controls = []
    setup = ""
    command = "touch readiness"
    if operator.sandbox == NESTED:
        # A writable outer control prevents a read-only container from giving a false pass.
        controls = ["--tmpfs", "/aura-control:rw,noexec,nosuid,nodev,size=1m,uid=1000,gid=1000,mode=0700"]
        setup = "echo outer > /aura-control/check; outer=$(readlink /proc/self/ns/net); "
        inner = ('net=$(readlink /proc/self/ns/net); test -n "$net"; test "$net" != "$1"; '
                 'test "$(cat /aura-control/check)" = outer; '
                 'if touch /aura-control/forbidden; then exit 1; fi; touch readiness')
        command = 'sh -eu -c ' + shlex.quote(inner) + ' probe "$outer"'
    script = ("grep -Eq '^Seccomp:[[:space:]]+2$' /proc/self/status; "
              "grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status; "
              "grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status; "
              "mkdir -m 700 /tmp/home /tmp/work; cd /tmp/work; codex sandbox -- true; " + setup +
              """codex sandbox -c 'sandbox_mode="workspace-write"'""" + settings +
              " -- " + command + "; test -f readiness")
    cmd = [*docker, "run", "--rm", "--name", name, "--pull=never", "--log-driver=none",
           "--network=none", *security, *controls, "--cap-drop=ALL", "--security-opt=no-new-privileges",
           "--user", "1000:1000", "--pids-limit=512", "--memory=4g", "--cpus=2",
           "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=2g,mode=1777", "--workdir", "/tmp",
           "--tmpfs", "/codex-home:rw,exec,nosuid,nodev,size=64m,uid=1000,gid=1000,mode=0700",
           "--env", "HOME=/tmp/home", "--env", "CODEX_HOME=/codex-home", "--env", "TMPDIR=/tmp",
           "--entrypoint", "timeout", image, "-k", "2", "20", "sh", "-eu", "-c",
           script]
    with open(os.devnull, "wb") as discard, tempfile.TemporaryFile() as diagnostics:
        try:
            if bounded(cmd, subprocess.DEVNULL, discard, diagnostics, 30, 262144):
                diagnostics.seek(0)
                if re.search(rb"\bno permissions to create (?:a )?new namespace\b", diagnostics.read(), re.I):
                    raise ValueError("Nested namespace creation denied by the host or container policy")
                raise ValueError("Check Codex sandbox support, nested namespaces and container policy")
        finally:
            subprocess.run([*docker, "rm", "-f", name], stdout=discard, stderr=discard, timeout=15)


def full(project, docker, image, slots, operator):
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
    slot_ready = False
    for slot in [None, *slots]:
        label = "Host Reviewer" if slot is None else f"Operator slot {slot}"
        try:
            if slot is None:
                check_reviewer()
            else:
                check_slot(docker, image, project["volume_prefix"] + str(slot))
                slot_ready = True
            print(label, "CLI and local login detected")
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            renewal = ""
            if "Codex login" in str(error):
                option = "--reviewer" if slot is None else f"--slot {slot}"
                renewal = f". Renew with aura login {option}"
            failures.append(f"{label} failed. {error}{renewal}")
    if slot_ready:
        try:
            if operator is None:
                raise ValueError("Use --epic with a planned adapter workflow to check its pinned Operator")
            check_sandbox(docker, image, operator)
            print(f"Operator sandbox {operator.sandbox} passed shell startup and scratch write")
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            failures.append(f"Operator shell sandbox failed. {error}. Resolve this before dispatch.")
    print("Unverified: credential expiry, model access, quota, live provider configuration and remote writes.")
    if failures:
        raise ValueError("\n".join(failures))


def renew_login(project, slot):
    """Use the provider's interactive flow. Never read or copy login material."""
    if slot is None:
        subprocess.run(["codex", "login", "--device-auth"], check=True)
        check_reviewer()
    else:
        volume = project["volume_prefix"] + str(slot)
        if slot < 1 or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", volume):
            raise ValueError("Invalid Operator slot")
        docker = local_docker()
        image = image_id(docker, project["image"])
        with claims("volume:" + volume):
            subprocess.run([*docker, "volume", "inspect", volume], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            subprocess.run([*docker, "run", "--rm", "-it", "--pull=never", "--log-driver=none",
                            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "1000:1000",
                            "--mount", f"type=volume,source={volume},target=/codex-home,volume-nocopy",
                            "--env", "CODEX_HOME=/codex-home", "--entrypoint", "codex",
                            image, "login", "--device-auth"], check=True)
        check_slot(docker, image, volume)
    print("Local login detected. Provider access and quota remain unverified. No work resumed.")
