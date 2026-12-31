import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "skills/aura"
sys.path.insert(0, str(SRC))
from runtime import claims, local_docker

IMAGE = "sha256:" + "a" * 64
DOCKER = """#!/bin/sh
if [ "$1" = context ]; then
    case "$2" in show) echo fixture;; inspect) echo unix:///fixture;; esac
    exit
fi
shift 2
case "$1" in
    info) echo '["name=rootless"]';;
    image) echo IMAGE_ID;;
    volume|rm) exit 0;;
    create)
        while [ "$1" != --name ]; do shift; done
        name=$2
        while [ "$1" != IMAGE_ID ]; do shift; done
        shift
        printf '%s\\0' "$@" > "$HOME/$name";;
    start)
        exec python3 -c 'import os,sys; os.execvp("timeout", [b"timeout", *open(sys.argv[1],"rb").read().split(b"\\0")[:-1]])' "$HOME/$3";;
    run)
        while [ "$1" != IMAGE_ID ]; do shift; done
        shift
        exec timeout "$@";;
    *) exit 99;;
esac
""".replace("IMAGE_ID", IMAGE)


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        (self.repo / ".aura").mkdir()
        (self.repo / ".aura/verify.sh").write_text("test -f required && test -f result\n")
        (self.repo / ".gitattributes").write_text("required export-ignore\n")
        (self.repo / "required").touch()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.tool("docker", DOCKER)
        self.tool("fixture-review", """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
assert "--ephemeral" in sys.argv and "read-only" in sys.argv and "never" in sys.argv
assert "--json" in sys.argv
print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=20, output_tokens=3, cached_input_tokens=5))))
evidence = json.loads(sys.stdin.read().splitlines()[-1])
answer = {}
for key, item in evidence.items():
    report = json.loads((Path(item["directory"]) / "result.json").read_bytes())
    answer[key] = dict(verdict=os.getenv("VERDICT_" + key, "approved"),
                       patch_sha256=os.getenv("WRONG_HASH") or report["patch_sha256"],
                       findings="Fixture review")
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text(json.dumps(answer))
""")
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\ntouch result\n")
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ["PATH"],
                        HOME=str(self.root), TMPDIR=str(self.root), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
                        GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                        GIT_AUTHOR_EMAIL="test@localhost", GIT_COMMITTER_EMAIL="test@localhost",
                        XDG_STATE_HOME=str(self.root / "state"), PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("DOCKER_CONTEXT", None)
        self.env.pop("DOCKER_HOST", None)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c",
                     "user.email=test@localhost", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True)

    def tool(self, name, content):
        path = self.bin / name
        if name == "codex":
            content = content.replace("#!/bin/sh\n", '#!/bin/sh\ncase " $* " in *" --output-schema "*) exec fixture-review "$@";; esac\n')
        path.write_text(content)
        path.chmod(0o700)

    def cli(self, name, *args):
        return subprocess.run([sys.executable, "-B", str(SRC / name), *map(str, args)],
                              cwd=self.repo, env=self.env, capture_output=True, text=True)

    def worker(self, *args):
        task = self.root / "task"
        task.touch()
        return self.cli("run.py", "--image", "fixture", "--task", task, "--auth-volume",
                        "fixture-vol", "--output", self.root / "out", *args)


class RunnerTests(Fixture):
    def test_verifier_rejects_changed_image_before_execution(self):
        from runtime import digest
        candidate = self.root / "candidate"
        candidate.write_bytes(b"")
        dest = self.root / "recheck"
        result = self.cli("run.py", "--image", "sha256:" + "b" * 64,
                          "--verify-patch", candidate, "--verify-sha256", digest(b""), "--output", dest)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pinned verification image changed", result.stderr)
        self.assertFalse(dest.exists())

    def test_worker_context_distinguishes_shell_and_verification(self):
        import json
        from runtime import digest
        assignment = b"Implement a focused change."
        (self.root / "task").write_bytes(assignment)
        self.tool("codex", '#!/bin/sh\ncat > "$HOME/prompt"\ntouch result\n')
        result = self.worker("--isolated-codex", "--read-only-operator",
                             "--operator-home-tmpfs", "/home/demo", "--verification-network", "none")
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt = (self.root / "prompt").read_text()
        self.assertIn("shell network access is disabled", prompt)
        self.assertIn("root filesystem is read-only", prompt)
        self.assertIn("home mount is temporary", prompt)
        self.assertIn("Check local prerequisites", prompt)
        self.assertIn("Never disable a sandbox", prompt)
        self.assertIn("independently with networking disabled", prompt)
        self.assertNotIn("fixture-vol", prompt)
        self.assertEqual((self.root / "out/assignment.md").read_bytes(), assignment)
        report = json.loads((self.root / "out/result.json").read_bytes())
        self.assertEqual(report["input_sha256"], digest(assignment))

    def test_offline_verifier_does_not_imply_isolated_shell(self):
        self.tool("codex", '#!/bin/sh\ncat > "$HOME/prompt"\ntouch result\n')
        result = self.worker("--verification-network", "none")
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt = (self.root / "prompt").read_text()
        self.assertIn("independently with networking disabled", prompt)
        self.assertNotIn("shell network access is disabled", prompt)
        self.assertNotIn("root filesystem is read-only", prompt)

    def test_exact_snapshot_and_patch(self):
        r = self.worker()
        self.assertEqual(r.returncode, 0, r.stderr)
        subprocess.run(["git", "apply", "--check", str(self.root / "out/changes.patch")],
                       cwd=self.repo, check=True)
        self.assertFalse((self.repo / "result").exists())

    def test_base_policy_and_failure_evidence(self):
        self.tool("codex", "#!/bin/sh\ncat >/dev/null\nprintf 'true\\n' > .aura/verify.sh\n")
        self.assertNotEqual(self.worker().returncode, 0)
        self.assertTrue((self.root / "out/changes.patch").stat().st_size)
        self.assertIn("verification_failed", (self.root / "out/result.json").read_text())

    def test_local_endpoint_and_volume_claim(self):
        with patch.dict(os.environ, dict(self.env, DOCKER_HOST="tcp://example.invalid:2376"),
                        clear=True), self.assertRaises(ValueError):
            local_docker()
        with patch.dict(os.environ, self.env, clear=True), claims("volume:test"):
            with self.assertRaises(ValueError), claims("volume:test"):
                pass

    def test_output_limits(self):
        self.tool("codex", "#!/bin/sh\nhead -c 8192 /dev/zero >&2\n")
        result = self.worker("--max-bytes", "4096")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("byte limit", result.stderr)
        self.assertLessEqual((self.root / "out/worker.log").stat().st_size, 4096)

    def test_deadline(self):
        self.tool("codex", "#!/bin/sh\nsleep 8\n")
        self.assertNotEqual(self.worker("--timeout", "1").returncode, 0)
        self.assertTrue((self.root / "out/result.json").exists())

    def test_tree_inspection_budget_precedes_worker(self):
        result = self.worker("--max-bytes", "64")
        self.assertIn("byte limit", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_submodule_snapshot_is_rejected(self):
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", "160000", base, "child"],
                       cwd=self.repo, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                        "commit", "-qm", "gitlink"], cwd=self.repo, check=True)
        result = self.worker()
        self.assertIn("Submodules require", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_tree_inspection_timeout_precedes_worker(self):
        import shutil
        import shlex
        git = shlex.quote(shutil.which("git"))
        self.tool("git", '#!/bin/sh\nif [ "$3" = ls-tree ]; then exec sleep 8; fi\n'
                  + 'exec ' + git + ' "$@"\n')
        result = self.worker("--timeout", "1")
        self.assertIn("deadline", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_worker_selection_and_fresh_sessions(self):
        import json
        self.tool("codex", "#!/bin/sh\necho \"$@\" > \"$HOME/flags\"\ntouch result\n")
        flags = self.root / "flags"
        for role in ("coordinator", "reviewer"):
            result = self.cli("session.py", role, "fixture")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('gpt-6.3-astra -c model_reasoning_effort="high"', flags.read_text())
            self.assertEqual("--sandbox read-only" in flags.read_text(), role == "reviewer")
        result = self.worker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('gpt-6.2-sol -c model_reasoning_effort="medium"', flags.read_text())
        report = json.loads((self.root / "out/result.json").read_text())
        self.assertEqual(report["requested_worker"], {"model": "gpt-6.2-sol", "reasoning_effort": "medium"})
