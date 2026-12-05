#!/usr/bin/env python3
"""Run one approved Codex assignment against a committed project snapshot."""

import argparse
import io
import re
import shutil
from pathlib import Path
import subprocess
import tarfile
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--image", required=True, help="Prebuilt AURA worker image")
    parser.add_argument("--auth-volume", required=True, help="Dedicated Docker volume for Codex login")
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    task = args.task.read_bytes()
    repo = args.repo.resolve(strict=True)
    output = args.output.resolve()
    if output.is_relative_to(repo):
        parser.error("Use an output directory outside the repository")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", args.auth_volume):
        parser.error("Invalid Docker volume name")

    docker_options = subprocess.check_output(
        ["docker", "info", "--format", "{{json .SecurityOptions}}"], text=True
    )
    if "name=rootless" not in docker_options:
        parser.error("Select a local rootless Docker daemon")
    base = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}"],
        text=True,
    ).strip()
    subprocess.run(["docker", "volume", "inspect", args.auth_volume],
                   stdout=subprocess.DEVNULL, check=True)
    output.mkdir(mode=0o700)
    (output / "base.txt").write_text(base + "\n")
    (output / "assignment.md").write_bytes(task)
    docker = [
        "docker", "run", "--rm", "-i", "--pull=never", "--user", "1000:1000",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=512", "--memory=4g", "--cpus=2",
    ]
    unpack = """
        work=$(mktemp -d)
        cd "$work"
        tar -xf -
        mkdir repo
        cd repo
        tar -xf ../source.tar
        git init -q
        git add -f -- .
        git -c user.name=AURA -c user.email=aura@localhost commit -qm Snapshot
    """
    with tempfile.TemporaryFile() as snapshot, tempfile.TemporaryFile() as patch:
        subprocess.run(["git", "-C", str(repo), "archive", base], stdout=snapshot, check=True)
        worker = docker + [
            "--mount", f"type=volume,source={args.auth_volume},target=/codex-home",
            "--env", "CODEX_HOME=/codex-home", "--entrypoint", "sh", args.image,
            "-eu", "-c", unpack + """
                base=$(git rev-parse HEAD)
                codex --sandbox workspace-write --ask-for-approval never exec - < ../task.txt >&2
                git add -A
                git diff --cached --binary "$base"
            """
        ]
        with (output / "worker.log").open("wb") as log:
            result = run_stage(worker, snapshot, "task.txt", io.BytesIO(task), patch, log)
        if result.returncode:
            return result.returncode
        verifier = docker + [
            "--entrypoint", "sh", args.image, "-eu", "-c", unpack + """
                if test -s ../changes.patch; then git apply --binary ../changes.patch; fi
                sh .aura/verify.sh
            """
        ]
        with (output / "verify.log").open("wb") as log:
            result = run_stage(verifier, snapshot, "changes.patch", patch, log, log)
        if result.returncode == 0:
            patch.seek(0)
            with (output / "changes.patch").open("wb") as dest:
                shutil.copyfileobj(patch, dest)
    return result.returncode


def run_stage(command, snapshot, filename, extra, stdout, stderr):
    with tempfile.TemporaryFile() as payload:
        with tarfile.open(fileobj=payload, mode="w") as archive:
            for name, stream in (("source.tar", snapshot), (filename, extra)):
                info = tarfile.TarInfo(name)
                info.size = stream.seek(0, 2)
                stream.seek(0)
                archive.addfile(info, stream)
        payload.seek(0)
        return subprocess.run(command, stdin=payload, stdout=stdout, stderr=stderr)


if __name__ == "__main__":
    raise SystemExit(main())
