from pathlib import Path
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
            (root / "run.py").write_text("""
import sys, time
from pathlib import Path
out = Path(sys.argv[-1])
out.mkdir()
(out / 'base').write_text(sys.argv[sys.argv.index('--base') + 1])
for _ in range(100):
    if len(list(out.parent.glob('*/base'))) == 2:
        break
    time.sleep(.02)
else:
    sys.exit(9)
sys.exit(int(out.name.startswith('2-')))
""")
            tasks = [root / name for name in ("first.md", "second.md")]
            for task in tasks:
                task.touch()
            cmd = [sys.executable, str(root / "parallel.py"), "--image", "fixture",
                   "--repo", str(launcher.parents[2]), "--output", str(root / "batch"),
                   "--assignment", str(tasks[0]), "volume1", "--assignment", str(tasks[1])]
            invalid = subprocess.run(cmd + ["volume1"], capture_output=True)
            self.assertEqual(invalid.returncode, 2)
            result = subprocess.run(cmd + ["volume2"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("1-first: exit 0", result.stdout)
            self.assertIn("2-second: exit 1", result.stdout)
            bases = [p.read_text() for p in (root / "batch").glob("*/base")]
            self.assertEqual(len(set(bases)), 1)
