"""Start a fresh interactive AURA Coordinator or Reviewer from the target checkout."""
import argparse
import os
from pathlib import Path

from runtime import codex_flags, model_options, project_config, role_settings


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
    flags = codex_flags(settings)
    skill = "$aura"
    if args.role == "reviewer":
        skill = "$aura-review"
        flags.extend(["--sandbox", "read-only"])
    os.execvp("codex", ["codex", *flags, skill + " " + args.prompt])


if __name__ == "__main__":
    main()
