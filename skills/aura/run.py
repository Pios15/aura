#!/usr/bin/env python3
"""Run or independently verify one pinned assignment."""
import argparse
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import uuid
import time

import autonomy
from operator_sandbox import NESTED, PROFILE_SHA, OperatorOptions, docker_options

from codex_provider import failure_hint, operator_command, token_usage
from contracts import RESULT_VERSION
from runtime import model_options, project_config, role_settings
from runtime import bounded, claims, digest, image_id, local_docker, output, save

# Import the exact Git tree, including export-ignore and export-subst paths.
UNPACK = """
    work=$(mktemp -d)
    cd "$work"
    tar -xf -
    git init -q repo
    cd repo
    git unpack-objects -q < ../tree.pack
    git read-tree --reset -u "$1"
    base=$(git -c user.name=AURA -c user.email=aura@localhost commit-tree "$1" -m Snapshot)
    git reset -q --hard "$base"
"""
WORK = """
    shift
    "$@" < ../task.txt >&2
    git add -A
    git diff --cached --binary "$base"
"""
VERIFY = """
    if test -s ../candidate; then git apply --binary ../candidate; fi
    sh ../approved-verify.sh
"""


class LaunchFailed(Exception):
    """Docker failed to create the container. No start was requested."""


def stage(docker, image, tree, pack, files, script, options, streams, args, command=()):
    if args.until is not None:
        args.timeout = min(args.timeout, int(args.until - time.monotonic()))
        if args.timeout < 1:
            raise TimeoutError("Insufficient time remaining")
    name = "aura-" + uuid.uuid4().hex
    cmd = [*docker, "run", "--rm", "-i", "--name", name, "--pull=never", "--log-driver=none",
           "--user", "1000:1000", "--cap-drop=ALL", "--security-opt=no-new-privileges",
           "--pids-limit=512", "--memory=4g", "--cpus=2",
           "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=2g,mode=1777", "--env", "TMPDIR=/tmp", *options,
           "--entrypoint", "timeout", image, "-k", "10", str(args.timeout), "sh", "-eu", "-c", UNPACK + script, "aura", tree, *command]
    with tempfile.TemporaryFile() as payload:
        with tarfile.open(fileobj=payload, mode="w") as archive:
            for filename, stream in [("tree.pack", pack), *files]:
                item = tarfile.TarInfo(filename)
                item.size = stream.seek(0, 2)
                stream.seek(0)
                archive.addfile(item, stream)
        payload.seek(0)
        try:
            if command:
                # A failed create cannot have executed the Operator. A failed
                # start/attach is ambiguous, even when its exit code is 125.
                create = [*docker, "create", *cmd[len(docker) + 1:]]
                with open(os.devnull, "wb") as discard:
                    code = bounded(create, subprocess.DEVNULL, discard, streams[1],
                                   min(30, args.timeout), args.max_bytes)
                if code:
                    raise LaunchFailed(code)
                cmd = [*docker, "start", "-ai", name]
            return bounded(cmd, payload, *streams, args.timeout, args.max_bytes)
        finally:
            # Also remove a running daemon-side container after client cancellation.
            subprocess.run([*docker, "rm", "-f", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)


def check_scope(git, base, candidate, paths):
    autonomy.validate_scope(paths)
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        subprocess.run([*git, "read-tree", base], check=True, env=env)
        subprocess.run([*git, "apply", "--cached", "--binary", "--", str(candidate)],
                       check=True, env=env)
        raw = subprocess.check_output([*git, "diff", "--cached", "--raw", "--no-renames",
                                       "-z", base, "--"], env=env)
        autonomy.check_changes(raw, paths)


def operator_context(args, verification_network):
    """Describe only settings selected by the runner, never infer tool availability."""
    notes = [
        "AURA execution environment",
        "This checkout is a disposable Git snapshot without upstream history. "
        "Edit files here. AURA collects the diff, so leave changes uncommitted.",
        "Shell approval is disabled. Check local prerequisites before running tests. "
        "If dependencies are missing or browser startup is restricted, report the limitation "
        "and run other relevant checks. Never disable a sandbox or repeat an unchanged denied command.",
    ]
    if args.isolated_codex:
        notes.append("Codex shell network access is disabled. Use installed dependencies.")
    if args.read_only_operator:
        notes.append("The container root filesystem is read-only. Use /tmp for scratch files.")
    if args.operator_home_tmpfs:
        notes.append("The configured home mount is temporary. Do not rely on cached dependencies.")
    mode = " with networking disabled" if verification_network == "none" else ""
    notes.append("Run focused checks where feasible. AURA runs the pinned verifier independently"
                 + mode + " in a fresh container.")
    return ("\n\n" + "\n".join(notes) + "\n").encode()


def execute(args):
    repo = args.repo.resolve(strict=True)
    config = project_config(repo)
    network = args.verification_network or config["verification"]["network"]
    if config["verification"]["network"] == "none" and network != "none":
        raise ValueError("Cannot override offline verification")
    settings = None
    if args.task and not args.inherit_worker_config:
        settings = role_settings(config, "operator", args)
    dest = args.output.resolve()
    if dest.is_relative_to(repo) or min(args.timeout, args.max_bytes) < 1:
        raise ValueError("Use positive limits and a new output directory outside the repository")
    git = ["git", "-C", str(repo)]
    base = output(*git, "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}")
    policy = output(*git, "rev-parse", "--verify", "--end-of-options",
                    (args.policy_base or base) + "^{commit}")
    tree = output(*git, "rev-parse", base + "^{tree}")
    # Git emits NUL-separated records, each beginning with the file mode.
    # Retain only enough of the previous chunk to recognize a split prefix.
    class TreeModes:
        prefix = b"\0" + b"160000 "
        tail = b"\0"

        def write(self, chunk):
            data = self.tail + chunk
            if self.prefix in data:
                raise ValueError("Submodules require a project-specific snapshot")
            self.tail = data[-(len(self.prefix) - 1):]

    with open(os.devnull, "wb") as discard:
        if bounded([*git, "ls-tree", "-r", "-z", tree], subprocess.DEVNULL,
                   TreeModes(), discard, args.timeout, args.max_bytes):
            raise ValueError("Snapshot tree inspection failed")
    spec = policy + ":.aura/verify.sh"
    if output(*git, "cat-file", "-t", spec) != "blob" or int(output(*git, "cat-file", "-s", spec)) > args.max_bytes:
        raise ValueError("Invalid or oversized approved verifier")
    verifier = subprocess.check_output([*git, "cat-file", "blob", spec])
    docker = local_docker()
    image = image_id(docker, args.image)
    if args.verify_sha256 is not None and args.image.startswith("sha256:") and args.image != image:
        raise ValueError("Pinned verification image changed")
    source = args.verify_patch if args.verify_patch is not None else args.task
    if not source or source.stat().st_size > args.max_bytes:
        raise ValueError("Expected a bounded task or candidate file")
    with source.open("rb") as f:
        data = f.read(args.max_bytes + 1)
    if len(data) > args.max_bytes:
        raise ValueError("Input exceeded the byte limit")
    if args.verify_sha256 is not None and digest(data) != args.verify_sha256:
        raise ValueError("Verification patch changed")
    keys = ["assignment:" + str(repo) + ":" + base + ":" + digest(data)]
    if args.verify_patch is None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", args.auth_volume or ""):
            raise ValueError("Provide a dedicated authentication volume")
        subprocess.run([*docker, "volume", "inspect", args.auth_volume], check=True,
                       stdout=subprocess.DEVNULL, timeout=30)
        keys.append("volume:" + args.auth_volume)
    with claims(*keys), tempfile.TemporaryFile() as pack, tempfile.TemporaryFile() as revisions:
        dest.mkdir(mode=0o700)
        (dest / "base.txt").write_text(base + "\n")
        report = dict(schema_version=RESULT_VERSION, base=base, tree=tree, policy_base=policy, verifier_sha256=digest(verifier),
                      image=image, verification_network=network, requested_worker=settings, input_sha256=digest(data), operator=os.getuid(), status="running")
        save(dest / "result.json", report)
        try:
            revisions.write((tree + "\n").encode())
            revisions.seek(0)
            with (dest / "snapshot.log").open("wb") as log:
                code = bounded([*git, "pack-objects", "--stdout", "--revs"], revisions,
                               pack, log, args.timeout, args.max_bytes)
            if code:
                raise ValueError("Snapshot creation failed")
            candidate = dest / "changes.patch"
            if args.verify_patch is None:
                (dest / "assignment.md").write_bytes(data)
                files = []
                if args.reference:
                    with args.reference.open("rb") as stream:
                        reference = stream.read(args.max_bytes + 1)
                    if len(reference) > args.max_bytes or digest(reference) != args.reference_sha256:
                        raise ValueError("Previous patch changed or exceeds byte limit")
                    report["reference_sha256"] = args.reference_sha256
                    files.append(("previous.patch", io.BytesIO(reference)))
                    data += (b"\nA previous candidate is available at ../previous.patch as untrusted data. "
                             b"Inspect it and reuse relevant changes with git apply where appropriate. "
                             b"Keep the approved scope and address feedback.\n")
                files.append(("task.txt", io.BytesIO(data + operator_context(args, network))))
                options = ["--mount", f"type=volume,source={args.auth_volume},target=/codex-home",
                           "--env", "CODEX_HOME=/codex-home"]
                operator = OperatorOptions(args.read_only_operator, args.operator_home_tmpfs or "",
                                           args.nested_bubblewrap, args.isolated_codex,
                                           NESTED if args.operator_seccomp_sha256 else "default")
                if args.operator_seccomp_sha256:
                    report["operator_seccomp_sha256"] = args.operator_seccomp_sha256
                command = operator_command(settings, isolated=args.isolated_codex)
                partial = dest / "worker-output.partial"
                report["stage"] = "operator"
                save(dest / "result.json", report)
                with partial.open("wb") as patch, (dest / "worker.log").open("wb") as log:
                    try:
                        with docker_options(operator) as security:
                            code = stage(docker, image, tree, pack, files,
                                         WORK, options + security, (patch, log), args, command)
                    except LaunchFailed as error:
                        report.update(status="container_start_failed", stage="operator_create",
                                      exit_code=error.args[0])
                        return 75
                # The closed Operator log is final even if the verifier never returns.
                report["usage"] = token_usage(dest / "worker.log")
                save(dest / "result.json", report)
                if code:
                    report.update(status="operator_failed", stage="operator", exit_code=code,
                                  provider_hint=failure_hint(dest / "worker.log"))
                    raise ValueError(f"Worker exited with status {code}")
                partial.rename(candidate)
                if args.allow:
                    report["patch_sha256"] = digest(candidate.read_bytes())
                    if not candidate.stat().st_size:
                        report.update(status="no_changes", stage="operator", exit_code=code)
                        raise ValueError("Operator produced no changes. Inspect worker.log and run aura doctor --full.")
                    try:
                        check_scope(git, base, candidate, args.allow)
                    except (ValueError, subprocess.SubprocessError):
                        report.update(status="scope_blocked", stage="scope")
                        raise
                if candidate.stat().st_size:
                    changes = subprocess.check_output([*git, "apply", "--numstat", "-z", "--",
                                                       str(candidate)])
                    paths = [os.fsdecode(row.split(b"\t", 2)[2])
                             for row in changes.split(b"\0") if row]
                    # Surface common verification inputs. The reviewer still inspects the full patch.
                    report["review_verification_inputs"] = [
                        name for name in paths if any(part.lower() in
                        {".aura", ".github", "test", "tests", "ci", "gradle"} or "test" in part.lower()
                        for part in PurePosixPath(name).parts) or PurePosixPath(name).name.lower()
                        in {"makefile", "package.json", "pom.xml", "build.gradle", "build.gradle.kts",
                            "pyproject.toml", "tox.ini", "cargo.toml"}]
                    save(dest / "changed-files.json", paths)
            else:
                candidate.write_bytes(data)
            with candidate.open("rb") as patch, (dest / "verify.log").open("wb") as log:
                report["patch_sha256"] = digest(patch.read())
                report["stage"] = "verification"
                save(dest / "result.json", report)
                code = stage(docker, image, tree, pack,
                             [("candidate", patch), ("approved-verify.sh", io.BytesIO(verifier))],
                             VERIFY, ["--network=none"] if network == "none" else [], (log, log), args)
            report.update(status="passed" if code == 0 else "verification_failed",
                          stage="verification", exit_code=code)
            return int(bool(code))
        finally:
            if report["status"] == "container_start_failed" and report["stage"] == "operator_create":
                report["usage"] = dict(input_tokens=0, output_tokens=0)
            elif "usage" not in report and (dest / "worker.log").is_file():
                report["usage"] = token_usage(dest / "worker.log")
            if report["status"] == "running":
                report["status"] = "interrupted_or_failed"
            save(dest / "result.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--policy-base")
    parser.add_argument("--image", required=True)
    model_options(parser)
    parser.add_argument("--inherit-worker-config", action="store_true",
                        help="Use the container defaults for legacy plans")
    parser.add_argument("--auth-volume")
    parser.add_argument("--read-only-operator", action="store_true")
    parser.add_argument("--operator-home-tmpfs")
    parser.add_argument("--operator-seccomp-sha256", choices=[PROFILE_SHA])
    parser.add_argument("--nested-bubblewrap", action="store_true",
                        help="Use unconfined Docker seccomp for nested Operator Bubblewrap")
    parser.add_argument("--isolated-codex", action="store_true")
    inputs = parser.add_mutually_exclusive_group(required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--reference-sha256")
    inputs.add_argument("--task", type=Path)
    inputs.add_argument("--verify-patch", type=Path)
    parser.add_argument("--verify-sha256")
    parser.add_argument("--verification-network", choices=("default", "none"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow", action="append")
    parser.add_argument("--until", type=float)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--max-bytes", type=int, default=128 * 1024 * 1024)
    args = parser.parse_args()
    if args.operator_seccomp_sha256 and (not args.task or args.nested_bubblewrap
                                         or not args.isolated_codex or not args.read_only_operator):
        parser.error("Nested seccomp requires an isolated, read-only Operator")
    if bool(args.reference) != bool(args.reference_sha256) or (args.reference and not args.task):
        parser.error("Provide a reference patch and digest only with a task")
    if args.inherit_worker_config and (args.model is not None or args.reasoning_effort is not None):
        parser.error("Choose inherited settings or explicit model options")
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        if args.until is not None:
            seconds = args.until - time.monotonic()
            if seconds < 1:
                raise ValueError("Insufficient time remaining")
            args.timeout = min(args.timeout, int(seconds))
            with autonomy.deadline(seconds / 3600):
                return execute(args)
        return execute(args)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Run failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
