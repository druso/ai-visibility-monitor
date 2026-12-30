"""The checks before and after a release (docs/deployment.md, "Releasing"). It only checks: merging, tagging, pushing
and deploying stay with whoever releases.

    .venv/bin/python scripts/release_check.py [--commit REF] <instance folder>...
        before the tag, from the develop checkout: brand neutrality (check_neutral.py), the core's tests on SQLite and
        Postgres, each instance's configuration folder (src/check_config.py) and its instance_tests against this code,
        then a draft of the tag's message. It checks the tip
        of develop, or with --commit an earlier commit of it, in a temporary clone: no .env, no uncommitted file
    .venv/bin/python scripts/release_check.py --image vX.Y.Z <instance folder>...
        once the release's image is published: each instance's image built on it, its tests run inside

Every check runs even if one fails; the exit code is 1 if any did. Needs Docker.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = f"geo-release-{os.getpid()}"   # this run's containers and images: NAME-0, NAME-1, ...
# The names of the secrets: none reaches a check, not even of a commit whose own tests don't drop them
SECRETS = re.findall(r"^(\w+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M)
CORE_LIMIT_S = 1500                   # under POSTGRES_LIFE_S
LIMIT_S = 300                         # every other command
CLEANUP_LIMIT_S = 60
POSTGRES_LIFE_S = 1800                # the container ends by itself after this, whatever happens here
WORKERS = max(1, min(8, (os.cpu_count() or 2) // 2))
PYTEST = [sys.executable, "-m", "pytest", "-q", "--color=no", "-p", "no:cacheprovider"]
# pytest's own last line ("5 passed, 1 skipped in 0.12s"), not whatever else is printed at exit
COUNT = r"\d+ (?:subtests )?(?:passed|failed|skipped|deselected|xfailed|xpassed|warnings?|errors?)"
SUMMARY = re.compile(rf"^(?:=+ )?(no tests ran|{COUNT}(?:, {COUNT})*) in [\d.]+s\b", re.M)

# Waits until its input closes, which happens however the script ends (kill -9 too), then clears what is left: the
# command still running (its process group, the last line read), the scratch folder, the containers and images.
CLEANER = """
while read -r group; do running=$group; done
[ -z "$running" ] || kill -s KILL -- "-$running"
rm -rf "$0"
docker rm -f "$@"
docker rmi -f "$@"
"""


class Steps:
    """Runs commands one at a time, each with a time limit and its own process group, and leaves nothing behind."""

    def __init__(self, names):
        self.scratch = tempfile.mkdtemp(prefix="geo-release-")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GEO_", "PYTEST_")) and k not in ("TEST_DATABASE_URL", "NEUTRAL_WORDS")
                    and k.lower() not in map(str.lower, SECRETS)}
        self.env |= {"DATABASE_URL": "", "TMPDIR": self.scratch}
        self.cleaner = subprocess.Popen(["sh", "-c", CLEANER, self.scratch, *names], stdin=subprocess.PIPE, text=True,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleaner.stdin.close()
        try:
            self.cleaner.wait(timeout=CLEANUP_LIMIT_S)
        except subprocess.TimeoutExpired:
            print("WARNING: Docker doesn't answer; the containers and images go when it does", flush=True)

    def run(self, *command, cwd=ROOT, limit=LIMIT_S, **env):
        """(exit code, output) of a command; the code is None when it reached its time limit."""
        # To a file: a pipe stays open, and reading it blocks, while any process the command left behind holds it.
        fd, path = tempfile.mkstemp(dir=self.scratch)
        with open(fd, "wb") as file:
            process = subprocess.Popen(command, cwd=cwd, env=self.env | env, stdin=subprocess.DEVNULL, stdout=file,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        stopped = ""
        try:
            print(process.pid, file=self.cleaner.stdin, flush=True)
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            stopped = f"\nstopped at the time limit of {limit} s"
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            print(file=self.cleaner.stdin, flush=True)
        return process.returncode, Path(path).read_text(errors="replace") + stopped

    def git(self, folder, *args):
        code, output = self.run("git", *args, cwd=folder)
        if code != 0:
            sys.exit(f"{folder}: git {args[0]} failed\n{output}")
        return output.strip()

    def state(self, folder):
        """(branch, commit, uncommitted changes) of a checkout."""
        return (self.git(folder, "branch", "--show-current"), self.git(folder, "rev-parse", "HEAD"),
                self.git(folder, "status", "--porcelain"))


def pytest_result(code, output):
    """(passed, pytest's counts or what went wrong, output). A test left out (skipped, deselected) fails: pytest still
    exits 0, and without a database the Postgres tests are only skipped."""
    summaries = SUMMARY.findall(output)
    if code is None or not summaries:
        return False, output.strip().rpartition("\n")[2], output
    return code == 0 and not re.search("skipped|deselected", " ".join(summaries)), summaries[-1], output


# The checks: each returns (passed, one line, output to show if it failed).

def neutrality(steps, core, folders):
    """The core names nothing on the private word list, read fresh from the maintainer's file and the instances: here,
    since the clone has neither next to it."""
    code, output = steps.run(sys.executable, "scripts/check_neutral.py", "--print-words", *map(str, folders))
    if code == 0:
        code, output = steps.run(sys.executable, "scripts/check_neutral.py", "--require", cwd=core,
                                 NEUTRAL_WORDS=output.strip())
    return code == 0, output.strip().rpartition("\n")[2], output


def core_tests(steps, core, container):
    """The core's tests in parallel, on SQLite and on a throwaway Postgres."""
    code, output = steps.run(
        "docker", "run", "-d", "--rm", "--name", container, "-p", "127.0.0.1::5432",
        "-e", "POSTGRES_PASSWORD=test", "-e", "POSTGRES_DB=geo_test", "--tmpfs", "/var/lib/postgresql/data",
        "postgres:16", "timeout", "-s", "INT", str(POSTGRES_LIFE_S), "docker-entrypoint.sh", "postgres")
    if code == 0:   # over TCP: the server that first sets the database up listens on its socket only
        code, output = steps.run("docker", "exec", container, "sh", "-c",
                                 "until pg_isready -qh 127.0.0.1; do sleep 0.2; done")
    if code == 0:
        code, output = steps.run("docker", "port", container, "5432/tcp")
    if code != 0:
        return False, "Postgres did not start", output
    url = f"postgresql://postgres:test@{output.strip()}/geo_test"
    return pytest_result(*steps.run(*PYTEST, "-rs", "-n", str(WORKERS), cwd=core, limit=CORE_LIMIT_S,
                                    TEST_DATABASE_URL=url))


def instance_folder(steps, core, folder):
    """An instance's configuration folder is valid for the core's code."""
    code, output = steps.run(sys.executable, "src/check_config.py", str(folder / "config"), cwd=core)
    return code == 0, output.strip().rpartition("\n")[2], output


def instance_tests(steps, core, folder):
    """An instance's own tests against the core's code, writing nothing in its folder. Every secret is `off`, which its
    .env can't override."""
    off = {name: "off" for name in SECRETS if name != "DATABASE_URL"}   # that one is empty already: SQLite
    return pytest_result(*steps.run(*PYTEST, "instance_tests", cwd=folder, PYTHONPATH=str(core / "src"),
                                    GEO_CONFIG_DIR=str(folder / "config"),
                                    GEO_DATA_DIR=tempfile.mkdtemp(dir=steps.scratch), PYTHONDONTWRITEBYTECODE="1",
                                    **off))


def image_tests(steps, folder, version, name):
    """An instance's image built on a released core image, its tests run inside as its CI does."""
    code, output = steps.run("docker", "build", "--pull", "--build-arg", f"CORE_VERSION={version}", "-t", name, ".",
                             cwd=folder)
    if code != 0:
        return False, "the image did not build", output
    return pytest_result(*steps.run(
        "docker", "run", "--rm", "--name", name, "-e", "DATABASE_URL=", "-e", "PYTHONPATH=/app/src",
        "-v", f"{folder}/instance_tests:/app/instance_tests:ro", "-w", "/app", name,
        "sh", "-c", "pip install --user -q pytest && python -m pytest -q -p no:cacheprovider instance_tests"))


def pinned_version(folder):
    """The core version an instance's Dockerfile builds on by default: the one that gets deployed. Stops if its FROM
    doesn't take the version from ARG CORE_VERSION: the image would be built on another one."""
    before, *stages = re.split(r"^(?=FROM\s)", (folder / "Dockerfile").read_text(), flags=re.M | re.I)
    arg = re.search(r"^ARG\s.*?\bCORE_VERSION\b(?:=(\S+))?", before, re.M | re.I)
    if not arg or not any(re.match(r".*\$\{?CORE_VERSION\b", stage) for stage in stages):
        sys.exit(f"{folder}: its Dockerfile has no ARG CORE_VERSION used by its FROM")
    return arg[1]


def check_start(states, problems=()):
    """Stops at `problems`, or if a checkout has uncommitted changes."""
    problems = [*problems, *(f"{folder}: uncommitted changes\n{changes}"
                             for folder, (_, _, changes) in states.items() if changes)]
    if problems:
        sys.exit("Not started:\n" + "\n".join(problems))


def commit_to_check(steps, ref):
    """(commit, what is wrong with it). A given one must be in origin's develop. Without one it is the tip, and the
    checkout must be on it with nothing uncommitted: work that would be left out is not left out unnoticed."""
    steps.git(ROOT, "fetch", "origin")
    if ref:
        code, output = steps.run("git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=ROOT)
        commit = output.strip()
        if code != 0:
            return None, [f"{ROOT}: no commit {ref}"]
        if steps.run("git", "merge-base", "--is-ancestor", commit, "origin/develop", cwd=ROOT)[0] != 0:
            return commit, [f"{ROOT}: {ref} is not in origin/develop"]
        return commit, []
    branch, commit, changes = steps.state(ROOT)
    problems = [f"{ROOT}: uncommitted changes\n{changes}"] if changes else []
    if branch != "develop":
        problems.append(f"{ROOT}: on branch {branch or '(none)'}, not develop")
    elif commit != steps.git(ROOT, "rev-parse", "origin/develop"):
        problems.append(f"{ROOT}: develop differs from origin/develop")
    return commit, problems


def clone(steps, commit):
    """A clone at `commit` in the scratch folder, with the tags. Its objects are this repository's."""
    folder = Path(steps.scratch) / "core"
    steps.git(ROOT, "clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(folder))
    steps.git(folder, "checkout", "--quiet", "--detach", commit)
    return folder


def tag_message(steps, core):
    """A draft: the merges into develop since the highest version tag."""
    tag = steps.git(core, "tag", "--list", "v[0-9]*", "--no-contains", "HEAD",
                    "--sort=-version:refname").partition("\n")[0]
    merges = steps.git(core, "log", "--first-parent", "--merges", "--format=- %s", f"{tag}..HEAD" if tag else "HEAD")
    return (f"Release vX.Y.Z: <what is new, in one line>\n\nMerged since {tag or 'the start'}:\n{merges}\n\n"
            "To change in an instance: <what raising the pin asks, or nothing>")


def run_checks(checks):
    """Runs every (name, check), a line for each; whether all passed."""
    all_passed = True
    for name, check in checks:
        start = time.monotonic()
        passed, line, output = check()
        print(f"{'ok' if passed else 'FAILED':<7}{name}: {line} ({time.monotonic() - start:.0f} s)", flush=True)
        if not passed:
            print(output, flush=True)
        all_passed &= passed
    return all_passed


def version(text):
    if not re.fullmatch(r"v\d+\.\d+\.\d+", text):
        raise argparse.ArgumentTypeError(f"not a version like v1.2.3: {text!r}")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instances", nargs="+", type=lambda p: Path(p).resolve(), metavar="instance folder")
    ap.add_argument("--image", type=version, metavar="vX.Y.Z", help="check the instances on this released image")
    ap.add_argument("--commit", metavar="REF", help="before the tag: check this commit of develop, not its tip")
    args = ap.parse_args(argv)
    if args.image and args.commit is not None:
        ap.error("--commit is for the checks before the tag, --image for those after it")
    if args.commit == "":
        ap.error("--commit needs a commit")
    names = [f"{NAME}-{i}" for i in range(len(args.instances))]

    released = args.image is not None

    with Steps(names) as steps:
        states = {folder: steps.state(folder) for folder in args.instances}
        for folder, (branch, commit, _) in states.items():
            print(f"{folder.name}: {branch or '(no branch)'} {commit[:7]}", flush=True)
        if released:
            check_start(states)
            for folder in args.instances:
                if (pinned := pinned_version(folder)) != args.image:
                    print(f"WARNING {folder.name}: its Dockerfile builds on {pinned}, so that is what gets deployed")
            checks = [(f"{folder.name} in {args.image}", partial(image_tests, steps, folder, args.image, name))
                      for folder, name in zip(args.instances, names)]
        else:
            commit, problems = commit_to_check(steps, args.commit)
            check_start(states, problems)
            core = clone(steps, commit)
            print(f"core: {commit[:7]}", flush=True)
            checks = [("brand neutrality", partial(neutrality, steps, core, args.instances)),
                      ("core tests", partial(core_tests, steps, core, names[0])),
                      *[(f"{folder.name} {what}", partial(check, steps, core, folder)) for folder in args.instances
                        for what, check in (("folder", instance_folder), ("tests", instance_tests))]]
        passed = run_checks(checks)
        changed = [folder.name for folder, state in states.items() if steps.state(folder) != state]
        if changed:
            sys.exit(f"VOID: changed during the checks, run them again: {', '.join(changed)}")
        if not released:
            print(f"\nCore commit checked: {commit}\n\nDraft of the tag's message:\n\n{tag_message(steps, core)}\n")
    print("All checks passed" if passed else "Some checks FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Interrupted: nothing was validated")
