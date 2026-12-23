"""Lifecycle checks for host CLI wrappers and their subprocesses on Linux."""
import fcntl
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from test_runner import SRC
from runtime import bounded


class BoundedTests(unittest.TestCase):
    def test_limit_releases_resources_held_by_wrapped_process(self):
        # The wrapper waits on a child that holds a lock when it exceeds
        # the output budget. The lock probes liveness without relying on PIDs.
        child = """
import fcntl, os, sys, time
with open(sys.argv[1], "w") as stream:
    fcntl.flock(stream, fcntl.LOCK_EX)
    os.write(1, b"x" * 2048)
    time.sleep(4)
"""
        wrapper = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])"
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "child"
            cmd = [sys.executable, "-c", wrapper, child, str(lock)]
            with self.assertRaisesRegex(ValueError, "byte limit"):
                bounded(cmd, subprocess.DEVNULL, io.BytesIO(), io.BytesIO(), 5, 1024)
            end = time.monotonic() + 1
            with lock.open("r") as stream:
                while True:
                    try:
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() > end:
                            self.fail("Wrapped process survived cancellation")
                        time.sleep(.01)
