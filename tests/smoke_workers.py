"""Run three disposable language fixtures in a local rootless Docker daemon."""
import argparse
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

SRC = Path(__file__).resolve().parents[1] / "skills/aura"
sys.path.insert(0, str(SRC))
from runtime import image_id, local_docker

SAMPLES = {
    "python": ("check.py", "assert 2 + 2 == 4\n", "python3 check.py"),
    "java": ("Smoke.java", "class Smoke { public static void main(String[] args) {} }\n",
             "javac Smoke.java && java Smoke"),
    "javascript": ("check.js", "require('node:assert').equal(2 + 2, 4)\n", "node check.js"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Local Git, timeout, JDK, Node and Python image")
    parser.add_argument("--node-binary", type=Path, help="Optional compatible standalone Node executable")
    args = parser.parse_args()
    docker = local_docker()
    image = image_id(docker, args.image)
    name = "aura-smoke-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        context = root / "context"
        context.mkdir()
        node_layer = ""
        if args.node_binary:
            shutil.copyfile(args.node_binary, context / "node")
            (context / "node").chmod(0o755)
            node_layer = "COPY node /usr/local/bin/node\n"
        (context / "Dockerfile").write_text("ARG BASE=scratch\nFROM ${BASE}\nUSER 0\n" + node_layer +
            "COPY codex /usr/local/bin/aura-test-codex/codex\n"
            "ENV PATH=/usr/local/bin/aura-test-codex:${PATH}\nUSER 1000:1000\n")
        stub = context / "codex"
        stub.write_text("#!/bin/sh\ncat >/dev/null\nprintf 'ok\\n' > worker-result\n")
        stub.chmod(0o755)
        # A temporary tag keeps the Dockerfile FROM reference local and stable.
        base_tag = name + "-base"
        subprocess.run([*docker, "tag", image, base_tag], check=True)
        try:
            subprocess.run([*docker, "build", "--pull=false", "--network=none",
                            "--build-arg", "BASE=" + base_tag, "-t", name, str(context)], check=True)
            subprocess.run([*docker, "volume", "create", name], check=True)
            task = root / "task"
            task.write_text("Create worker-result containing ok.")
            for language, (filename, source, check) in SAMPLES.items():
                repo = root / language
                (repo / ".aura").mkdir(parents=True)
                (repo / filename).write_text(source)
                (repo / ".aura/verify.sh").write_text('set -eu\ntest -f worker-result\n' + check + '\n')
                for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=Smoke", "-c",
                             "user.email=smoke@localhost", "commit", "-qm", "fixture"]):
                    subprocess.run(["git", *cmd], cwd=repo, check=True)
                dest = root / (language + "-out")
                cmd = [sys.executable, "-B", str(SRC / "run.py"), "--repo", str(repo),
                       "--image", name, "--auth-volume", name, "--task", str(task), "--output", str(dest)]
                r = subprocess.run(cmd, env=dict(os.environ, XDG_STATE_HOME=str(root / "state")))
                if r.returncode:
                    for log in dest.glob("*.log"):
                        print(log.read_text(errors="replace")[-2000:], file=sys.stderr)
                    raise SystemExit(r.returncode)
                print(language, "passed")
        finally:
            subprocess.run([*docker, "volume", "rm", name], stdout=subprocess.DEVNULL)
            subprocess.run([*docker, "image", "rm", name, base_tag], stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
