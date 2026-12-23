from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


class BatchTest(unittest.TestCase):
    def test_overlap_failure_and_duplicate_volume(self):
        launcher = Path(__file__).resolve().parents[1] / "skills/aura/parallel.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(launcher, root)
            shutil.copy(launcher.with_name("runtime.py"), root)
            from test_runner import DOCKER, IMAGE
            docker = root / "docker"
            docker.write_text(DOCKER.replace("image) echo", 'image) echo pinned >> "$HOME/inspections"; echo'))
            docker.chmod(0o755)
            env = dict(os.environ, PATH=str(root) + ":" + os.environ["PATH"], HOME=str(root),
                       DOCKER_HOST="unix:///fixture", DOCKER_CONTEXT="")

            (root / "run.py").write_text("""
import sys, time
from pathlib import Path
out = Path(sys.argv[-1])
out.mkdir()
(out / 'image').write_text(sys.argv[sys.argv.index('--image') + 1])
(out / 'base').write_text(sys.argv[sys.argv.index('--base') + 1])
for _ in range(100):
    if len(list(out.parent.glob('*/base'))) == 2:
        break
    time.sleep(.02)
else:
    sys.exit(9)
sys.exit(int(out.name.startswith('2-')))
""")
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", repo], env=env, check=True)
            subprocess.run(["git", "-c", "user.name=Batch", "-c", "user.email=batch@example.org",
                            "commit", "-qm", "base", "--allow-empty"], cwd=repo, env=env, check=True)
            tasks = [root / name for name in ("first.md", "second.md")]
            for task in tasks:
                task.touch()
            cmd = [sys.executable, str(root / "parallel.py"), "--image", "fixture",
                   "--repo", str(repo), "--output", str(root / "batch"),
                   "--assignment", str(tasks[0]), "volume1", "--assignment", str(tasks[1])]
            invalid = subprocess.run(cmd + ["volume1"], capture_output=True, env=env)
            self.assertEqual(invalid.returncode, 2)
            result = subprocess.run(cmd + ["volume2"], capture_output=True, text=True, env=env)
            self.assertEqual(result.returncode, 1)
            self.assertIn("1-first: exit 0", result.stdout)
            self.assertIn("2-second: exit 1", result.stdout)
            self.assertEqual((root / "inspections").read_text().splitlines(), ["pinned"])
            self.assertEqual([p.read_text() for p in (root / "batch").glob("*/image")], [IMAGE, IMAGE])
            bases = [p.read_text() for p in (root / "batch").glob("*/base")]
            self.assertEqual(len(set(bases)), 1)
