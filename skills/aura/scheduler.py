"""Plan-order selection and lifecycle handling for bounded independent waves."""
from contextlib import ExitStack
import subprocess
import time
from typing import Callable, Iterable, Iterator


def waves(tasks: dict, jobs: int) -> Iterator[list[str]]:
    """Re-evaluate dependencies after the caller integrates each yielded batch."""
    pending = [key for key, task in tasks.items() if task["state"] in ("approved", "review", "running")]
    while pending:
        selected = []
        volumes = set()
        for key in pending:
            task = tasks[key]
            if any(tasks[dep]["state"] != "integrated" for dep in task["depends"]):
                continue
            if task["state"] == "approved":
                if task["volume"] in volumes:
                    continue
                volumes.add(task["volume"])
            selected.append(key)
            if len(selected) == jobs:
                break
        if not selected:
            return
        yield selected
        pending = [key for key in pending if key not in selected]


def review_groups(tasks: dict, keys: list[str], shared: bool) -> Iterable[list[str]]:
    groups = {}
    for key in keys:
        task = tasks[key]
        if task["state"] == "review" and not task.get("review") and not task.get("blocked"):
            groups.setdefault(task["run_base"] if shared else key, []).append(key)
    return groups.values()


def run_wave(commands: list, lease: tuple, checkpoint: Callable[[], None]) -> list[int]:
    """The main thread owns every child so an alarm can stop the full wave."""
    with ExitStack() as stack:
        children = []
        try:
            for cmd in commands:
                checkpoint()
                children.append(stack.enter_context(subprocess.Popen(cmd, pass_fds=lease)))
            return [child.wait() for child in children]
        except BaseException:
            for child in children:
                if child.poll() is None:
                    child.terminate()
            until = time.monotonic() + 35
            for child in children:
                try:
                    child.wait(timeout=max(0, until - time.monotonic()))
                except subprocess.TimeoutExpired:
                    child.kill()
            raise
