#!/usr/bin/env python3
"""Run one approved Codex assignment against a committed project snapshot."""

import argparse
import io
import re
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
    output.mkdir(mode=0o700)
    (output / "base.txt").write_text(base + "\n")
    subprocess.run(["docker", "volume", "inspect", args.auth_volume],
                   stdout=subprocess.DEVNULL, check=True)
    with tempfile.TemporaryFile() as snapshot, tempfile.TemporaryFile() as payload:
        subprocess.run(["git", "-C", str(repo), "archive", base], stdout=snapshot, check=True)
        snapshot_size = snapshot.tell()
        snapshot.seek(0)
        with tarfile.open(fileobj=payload, mode="w") as archive:
            source = tarfile.TarInfo("source.tar")
            source.size = snapshot_size
            archive.addfile(source, snapshot)
            assignment = tarfile.TarInfo("task.txt")
            assignment.size = len(task)
            archive.addfile(assignment, io.BytesIO(task))
        payload.seek(0)
        patch = output / "changes.patch"
        with patch.open("wb") as changes, (output / "worker.log").open("wb") as log:
            result = subprocess.run(
                ["docker", "run", "--rm", "-i", "--pull=never", "--user", "1000:1000",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--pids-limit=512", "--memory=4g", "--cpus=2",
                 "--mount", f"type=volume,source={args.auth_volume},target=/codex-home",
                 "--env", "CODEX_HOME=/codex-home",
                 "--entrypoint", "sh", args.image, "-eu", "-c",
                 """
                 work=$(mktemp -d)
                 cd "$work"
                 tar -xf -
                 mkdir repo
                 cd repo
                 tar -xf ../source.tar
                 git init -q
                 git add -f -- .
                 git -c user.name=AURA -c user.email=aura@localhost commit -qm Snapshot
                 codex --sandbox workspace-write --ask-for-approval never exec - < ../task.txt >&2
                 sh .aura/verify.sh >&2
                 git add -A
                 git diff --cached --binary HEAD
                 """],
                stdin=payload, stdout=changes, stderr=log,
            )
        if result.returncode:
            patch.unlink()
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
