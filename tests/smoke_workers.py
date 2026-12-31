"""Run three disposable language fixtures in a local rootless Docker daemon."""
import argparse
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

SRC = Path(__file__).resolve().parents[1] / "skills/aura"
sys.path.insert(0, str(SRC))
from runtime import digest, image_id, local_docker
from preflight import check_sandbox, check_slot
from operator_sandbox import OperatorOptions

SAMPLES = {
    "python": ("check.py", "assert 2 + 2 == 4\n", "python3 check.py"),
    "java": ("Smoke.java", "class Smoke { public static void main(String[] args) {} }\n",
             "javac Smoke.java && java Smoke"),
    "javascript": ("check.js", "require('node:assert').equal(2 + 2, 4)\n", "node check.js"),
}


def autonomous_smoke(root, repo, name, nested=False):
    """Use a deterministic host reviewer. Do not contact a provider or GitHub."""
    reviewer = root / "codex"
    reviewer.write_text("""#!/usr/bin/env python3
import hashlib, json, sys
from pathlib import Path
if "--ephemeral" not in sys.argv or "read-only" not in sys.argv:
    sys.exit(1)
item = json.loads(sys.stdin.read().splitlines()[-1])["objective"]
run = Path(item["directory"])
patch = (run / "changes.patch").read_bytes()
result = json.loads((run / "result.json").read_bytes())
if result["status"] != "passed" or b"+ok" not in patch:
    sys.exit(2)
out = Path(sys.argv[sys.argv.index("--output-last-message") + 1])
out.write_text(json.dumps(dict(objective=dict(verdict="approved", findings="Fixture passed",
                                             patch_sha256=hashlib.sha256(patch).hexdigest()))))
""")
    reviewer.chmod(0o700)
    env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
               XDG_STATE_HOME=str(root / "state"))
    number = "2" if nested else "1"
    cmd = [sys.executable, "-B", str(SRC / "workflow.py"), "--github", "fixture/sample",
           "--epic", number, "do", "--objective", "Create worker-result containing ok.",
           "--image", name, "--volume", name, "--hours", "0.1", "--target", "main",
           "--allow", "worker-result"]
    if nested:
        cmd.extend(["--operator-sandbox", "nested-v1"])
    subprocess.run(cmd, check=True, cwd=repo, env=env)
    epic = root / "state/aura" / digest(f"workflow:fixture/sample:{number}".encode())
    state = json.loads((epic / "state.json").read_bytes())
    task = state["tasks"]["objective"]
    check = json.loads((epic / task["combined_check"] / "result.json").read_bytes())
    if (task["state"] != "integrated" or task["review"]["verdict"] != "approved"
            or check["base"] != state["head"] or check["status"] != "passed"
            or "publication" in state or (repo / "worker-result").exists()):
        raise RuntimeError("Autonomous integration or checkout isolation failed")
    print("Autonomous review and combined verification passed")


def cancellation_smoke(root, repo, name, docker):
    """Stop the runner after Docker create and again during a running Operator."""
    tools = root / "startup"
    tools.mkdir()
    wrapper = tools / "docker"
    wrapper.write_text("""#!/bin/sh
set -eu
if [ "$3" = create ]; then
    "$REAL_DOCKER" "$@"
    touch "$CREATED"
    exec sleep 45
fi
exec "$REAL_DOCKER" "$@"
""")
    wrapper.chmod(0o755)
    task = root / "hold"
    task.write_text("hold")
    marker = root / "created"

    def containers(*extra):
        return subprocess.check_output([*docker, "ps", "-q", "--filter", "volume=" + name, *extra],
                                       timeout=10).strip()

    for stage in ("startup", "running"):
        dest = root / ("cancel-" + stage)
        env = dict(os.environ, XDG_STATE_HOME=str(root / "state"))
        if stage == "startup":
            env.update(PATH=str(tools) + os.pathsep + env["PATH"],
                       REAL_DOCKER=shutil.which("docker"), CREATED=str(marker))
        cmd = [sys.executable, "-B", str(SRC / "run.py"), "--repo", str(repo), "--image", name,
               "--auth-volume", name, "--task", str(task), "--output", str(dest)]
        with subprocess.Popen(cmd, env=env, stderr=subprocess.PIPE) as proc:
            try:
                deadline = time.monotonic() + 30
                while proc.poll() is None and time.monotonic() < deadline:
                    ready = marker.exists() if stage == "startup" else bool(containers())
                    if ready:
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError("Unable to reach Docker " + stage)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.communicate(timeout=40)
        report = json.loads((dest / "result.json").read_bytes())
        if (proc.returncode == 0 or report["status"] != "interrupted_or_failed"
                or (dest / "changes.patch").exists() or containers("-a")):
            raise RuntimeError("Incomplete cleanup after " + stage)
        print("Docker cancellation passed during", stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Local Git, timeout, JDK, Node and Python image")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--node-binary", type=Path, help="Optional compatible standalone Node executable")
    mode.add_argument("--sandbox-only", action="store_true", help="Probe the actual image's Codex sandbox offline")
    mode.add_argument("--sandbox-pair", action="store_true", help="Require a baseline namespace denial and nested-v1 success")
    args = parser.parse_args()
    docker = local_docker()
    image = image_id(docker, args.image)
    if args.sandbox_pair:
        try:
            check_sandbox(docker, image)
        except ValueError as error:
            if "Nested namespace creation denied" not in str(error):
                raise
            print("Default namespace denial confirmed on", image)
        else:
            sys.exit("Expected a default namespace denial on this regression host")
        check_sandbox(docker, image, OperatorOptions.nested())
        print("nested-v1 shell, scratch write, outside write denial and network namespace checks passed on", image)
        return
    if args.sandbox_only:
        try:
            check_sandbox(docker, image)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            sys.exit(f"Operator shell sandbox failed. {error}")
        print("Operator shell sandbox passed on", image)
        return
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
        stub.write_text("""#!/bin/sh
set -eu
case "$*" in
  "exec --help") echo '--json --ignore-user-config --ignore-rules'; exit 0;;
  "login status") test ! -w /codex-home; exit;;
  "sandbox -- true")
    test "$CODEX_HOME" = /codex-home
    test -w "$CODEX_HOME"
    grep -q ' /codex-home .* - tmpfs ' /proc/self/mountinfo
    exit;;
  "sandbox -c "*' -- touch readiness') touch readiness; exit;;
  "sandbox -c "*' -- sh -eu -c '*'/aura-control/forbidden'*) touch readiness; exit;;
  sandbox*) exit 99;;
esac
test "$CODEX_HOME" = /codex-home
grep -q ' /codex-home ' /proc/self/mountinfo
if [ "$(head -n 1)" = hold ]; then exec sleep 45; fi
echo ok > worker-result
""")
        stub.chmod(0o755)
        # A temporary tag keeps the Dockerfile FROM reference local and stable.
        base_tag = name + "-base"
        subprocess.run([*docker, "tag", image, base_tag], check=True)
        try:
            subprocess.run([*docker, "build", "--pull=false", "--network=none",
                            "--build-arg", "BASE=" + base_tag, "-t", name, str(context)], check=True)
            subprocess.run([*docker, "volume", "create", name], check=True)
            previous = os.environ.get("XDG_STATE_HOME")
            try:
                os.environ["XDG_STATE_HOME"] = str(root / "state")
                check_slot(docker, image_id(docker, name), name)
                print("Read-only slot preflight passed")
                check_sandbox(docker, image_id(docker, name))
                print("Credential-free shell probe wiring passed")
            finally:
                if previous is None:
                    os.environ.pop("XDG_STATE_HOME", None)
                else:
                    os.environ["XDG_STATE_HOME"] = previous
            task = root / "task"
            task.write_text("Create worker-result containing ok.")
            for language, (filename, source, check) in SAMPLES.items():
                repo = root / language
                (repo / ".aura").mkdir(parents=True)
                (repo / filename).write_text(source)
                (repo / ".aura/config.json").write_text(json.dumps({"verification": {"network": "none"}}))
                (repo / ".aura/verify.sh").write_text(
                    "set -eu\nif grep -q ' /codex-home ' /proc/self/mountinfo; then exit 1; fi\n"
                    'test "$(ls /sys/class/net)" = lo\n'
                    "test -f worker-result\n" + check + "\n")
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
            repo = root / "python"
            subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
            cancellation_smoke(root, repo, name, docker)
            autonomous_smoke(root, repo, name)
            if os.uname().machine == "x86_64":
                autonomous_smoke(root, repo, name, nested=True)
        finally:
            subprocess.run([*docker, "volume", "rm", name], stdout=subprocess.DEVNULL)
            subprocess.run([*docker, "image", "rm", name, base_tag], stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
