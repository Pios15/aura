"""Dispatch a batch of approved independent assignments from one base commit."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import sys

from runtime import image_id, local_docker, model_options, project_config, role_settings, worker_flags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD")
    model_options(parser)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int)
    parser.add_argument("--assignment", nargs=2, metavar=("TASK_FILE", "AUTH_VOLUME"),
                        action="append", required=True)
    args = parser.parse_args()
    repo = args.repo.resolve()
    output = args.output.resolve()
    try:
        config = project_config(repo)
        flags = worker_flags(role_settings(config, "operator", args))
        flags.extend(["--verification-network", config["verification"]["network"]])
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.jobs is None:
        args.jobs = config["dispatch"]["jobs"]
    if not 1 <= args.jobs <= 16 or output.is_relative_to(repo):
        parser.error("Use 1–16 jobs and a new output directory outside the checkout")
    tasks = set()
    volumes = set()
    assignments = []
    base = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--end-of-options",
         args.base + "^{commit}"], text=True).strip()
    for filename, volume in args.assignment:
        task = Path(filename).resolve()
        if not task.is_file() or task in tasks:
            parser.error(f"Missing or duplicate task file: {task}")
        if volume in volumes or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", volume):
            parser.error("Each assignment needs its own valid Docker login volume")
        tasks.add(task)
        volumes.add(volume)
        assignments.append((task, volume))
    try:
        image = image_id(local_docker(), args.image)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Could not pin batch image: {error}\n")
    commands = []
    for index, (task, volume) in enumerate(assignments, 1):
        destination = output / f"{index}-{task.stem}"
        commands.append([sys.executable, str(Path(__file__).with_name("run.py")),
                         "--repo", str(repo), "--base", base, "--image", image, *flags,
                         "--auth-volume", volume, "--task", str(task),
                         "--output", str(destination)])
    output.mkdir(mode=0o700)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(subprocess.call, commands))
    for command, code in zip(commands, results):
        print(f"{command[-1]}: exit {code}")
    return int(any(results))


if __name__ == "__main__":
    raise SystemExit(main())
