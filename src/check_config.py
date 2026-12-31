"""Check an instance's configuration folder before it is deployed: every file and setting by the app's own rules, every
problem at once. Opens no database, uses no network, writes nothing. docs/configuration.md, "Checking the folder".

    python src/check_config.py            # GEO_CONFIG_DIR, else the checkout's config/
    python src/check_config.py <folder>

Exit code: 0 valid (warnings allowed; an empty folder is valid), 1 at least one problem, 2 it could not run.
"""
import argparse
import os
import sys
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("folder", nargs="?", type=Path, help="default: GEO_CONFIG_DIR, else the checkout's config/")
default = os.environ.get("GEO_CONFIG_DIR") or Path(__file__).resolve().parent.parent / "config"
# Importing config applies its folder's settings.yaml and stops on a bad one: here no folder, so the core's settings.
os.environ["GEO_CONFIG_DIR"] = os.devnull

import instance  # noqa: E402
from dashboards import boards  # noqa: E402


def count(lines, word):
    return f"{len(lines)} {word}{'' if len(lines) == 1 else 's'}"


def main():
    folder = ap.parse_args().folder or Path(default)
    if not folder.is_dir():
        ap.error(f"no folder {folder}")
    problems, warnings = instance.check(folder, boards.problems)
    for line in problems:
        print(line)
    for line in warnings:
        print(f"warning: {line}")
    result = (count(problems, "problem") if problems else
              "empty, which is valid" if instance.is_empty(folder) else "valid")
    print(f"{folder}: {result}" + (f", {count(warnings, 'warning')}" if warnings else ""))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
