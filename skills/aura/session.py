"""Start a fresh interactive AURA Coordinator or Reviewer from the target checkout."""
import argparse
import os
from pathlib import Path

from codex_provider import interactive_command
from runtime import model_options, project_config, role_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("coordinator", "reviewer"))
    parser.add_argument("prompt", help="Epic or paths to the approved assignment and run evidence")
    model_options(parser)
    args = parser.parse_args()
    try:
        settings = role_settings(project_config(Path.cwd()), args.role, args)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    cmd = interactive_command(settings, args.role, args.prompt)
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
