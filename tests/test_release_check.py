"""scripts/release_check.py: what stops it, what fails a check, the tag message's starting point, and that nothing is
left behind however it ends. Git is real, on repositories made here; Docker and pytest are faked."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = str(Path(__file__).parent.parent / "scripts")
sys.path.insert(0, SCRIPTS)

import release_check  # noqa: E402


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=folder, check=True,
                   capture_output=True)


def commit(folder, message):
    git(folder, "commit", "--allow-empty", "-m", message)


def merge(folder, message):
    git(folder, "checkout", "-b", "task")
    commit(folder, "work")
    git(folder, "checkout", "develop")
    git(folder, "merge", "--no-ff", "-m", message, "task")
    git(folder, "branch", "-d", "task")


@pytest.fixture
def docker_log(tmp_path, monkeypatch):
    """A `docker` on the PATH that only logs its arguments."""
    log = tmp_path / "docker.log"
    log.touch()
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    return log


@pytest.fixture
def core(tmp_path, monkeypatch, docker_log):
    """A core checkout on develop, equal to its origin's, as the script's ROOT."""
    folder = tmp_path / "core"
    git(tmp_path, "init", "--bare", "-b", "develop", "origin.git")
    git(tmp_path, "init", "-b", "develop", "core")
    commit(folder, "first")
    git(folder, "remote", "add", "origin", str(tmp_path / "origin.git"))
    git(folder, "push", "-u", "origin", "develop")
    monkeypatch.setattr(release_check, "ROOT", folder)
    return folder


@pytest.fixture
def instance(tmp_path):
    folder = tmp_path / "orchard_hall"
    git(tmp_path, "init", "-b", "main", "orchard_hall")
    (folder / "Dockerfile").write_text("ARG CORE_VERSION=v0.1.0\nFROM core:${CORE_VERSION}\n")
    git(folder, "add", ".")
    commit(folder, "first")
    return folder


@pytest.fixture
def commands(monkeypatch):
    """Answers every command but git: {a word of the command: (exit code, output)}. Records each (command, options)."""
    answers, ran, real = {"port": (0, "127.0.0.1:5999\n")}, [], release_check.Steps.run

    def run(self, *command, **options):
        if command[0] == "git":
            return real(self, *command, **options)
        ran.append((command, options))
        return next((answer for word, answer in answers.items() if word in command), (0, "5 passed in 1.00s"))
    monkeypatch.setattr(release_check.Steps, "run", run)
    run.answers, run.ran = answers, ran
    return run


def test_all_passed(core, instance, commands, capsys):
    assert release_check.main([str(instance)]) == 0
    out = capsys.readouterr().out
    assert "ok     brand neutrality: " in out
    assert "ok     core tests: 5 passed" in out and "ok     orchard_hall tests: 5 passed" in out
    assert "ok     orchard_hall folder: 5 passed" in out   # the last line the command printed
    (words, _), (neutral, neutral_options) = commands.ran[:2]
    assert words[1:] == ("scripts/check_neutral.py", "--print-words", str(instance))
    assert neutral[1:] == ("scripts/check_neutral.py", "--require")
    checked = neutral_options["cwd"]
    assert neutral_options["NEUTRAL_WORDS"] == "5 passed in 1.00s" and checked != core   # what the first one printed
    core_run, folder_run, instance_run = commands.ran[-3:]
    assert "-n" in core_run[0]
    assert core_run[1] == {"cwd": checked, "limit": release_check.CORE_LIMIT_S,
                           "TEST_DATABASE_URL": "postgresql://postgres:test@127.0.0.1:5999/geo_test"}
    assert folder_run[0][1:] == ("src/check_config.py", str(instance / "config")) and folder_run[1] == {"cwd": checked}
    options = instance_run[1]
    assert options["cwd"] == instance and options["PYTHONPATH"] == str(checked / "src")
    assert options["AZURE_API_KEY"] == options["oxylab_key"] == "off" and "DATABASE_URL" not in options
    assert options["GEO_CONFIG_DIR"] == str(instance / "config")
    assert Path(options["GEO_DATA_DIR"]).name.startswith("tmp")


def test_the_shell_s_settings_do_not_reach_the_commands(docker_log, tmp_path, monkeypatch):
    for name in ("GEO_DB", "PYTEST_ADDOPTS", "TEST_DATABASE_URL", "DATABASE_URL", "NEUTRAL_WORDS", "oxylab_key",
                 "OXYLAB_KEY", "AZURE_API_KEY"):
        monkeypatch.setenv(name, "from the shell")
    with release_check.Steps([]) as steps:
        _, output = steps.run("env", cwd=tmp_path)
        assert f"TMPDIR={steps.scratch}\n" in output
    assert "from the shell" not in output and "DATABASE_URL=\n" in output


def test_an_earlier_commit_is_checked_in_a_clone_of_its_own(core, instance, commands, monkeypatch, capsys):
    """Whatever the checkout holds by then: a later commit, another branch, a .env."""
    git(core, "tag", "v0.1.0")
    merge(core, "Merge task/one: in the release")
    release = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=core, text=True).strip()
    merge(core, "Merge task/two: after it")
    git(core, "push")
    git(core, "checkout", "-b", "task")
    (core / ".env").write_text("oxylab_key=real\n")
    seen = []

    def check(steps, folder, *args):
        seen.append((release_check.Steps.git(steps, folder, "rev-parse", "HEAD"), (folder / ".env").exists()))
        return True, "", ""
    monkeypatch.setattr(release_check, "core_tests", check)
    assert release_check.main(["--commit", release[:10], str(instance)]) == 0
    out = capsys.readouterr().out
    assert seen == [(release, False)] and f"Core commit checked: {release}" in out
    assert "task/one" in out and "task/two" not in out


@pytest.mark.parametrize("ref,reason", [("HEAD", "not in origin/develop"), ("nothing", "no commit nothing")])
def test_a_commit_must_be_in_origin_s_develop(core, instance, commands, ref, reason):
    commit(core, "not pushed")
    with pytest.raises(SystemExit, match=reason):
        release_check.main(["--commit", ref, str(instance)])
    assert not commands.ran


def make_dirty(core, instance):
    (core / "new.txt").touch()


def leave_develop(core, instance):
    git(core, "checkout", "-b", "task")


def get_ahead(core, instance):
    commit(core, "not pushed")


def fall_behind(core, instance):
    git(core.parent, "clone", "origin.git", "other")
    commit(core.parent / "other", "pushed by someone else")
    git(core.parent / "other", "push")


def make_instance_dirty(core, instance):
    (instance / "new.txt").touch()


@pytest.mark.parametrize("change,reason", [
    (make_dirty, "uncommitted changes"), (leave_develop, "not develop"), (get_ahead, "differs from origin/develop"),
    (fall_behind, "differs from origin/develop"), (make_instance_dirty, "orchard_hall: uncommitted changes")])
def test_does_not_start(core, instance, commands, change, reason):
    change(core, instance)
    with pytest.raises(SystemExit, match=reason):
        release_check.main([str(instance)])
    assert not commands.ran


@pytest.mark.parametrize("word,answer,line", [
    ("-n", (0, "5 passed, 1 skipped in 1.00s"), "FAILED core tests: 5 passed, 1 skipped"),
    ("-n", (0, "4 passed, 1 deselected in 1.00s"), "FAILED core tests: 4 passed, 1 deselected"),
    ("-n", (0, "4 passed, 1 skipped in 1.00s\n3 files closed in 1.0s"), "FAILED core tests: 4 passed, 1 skipped"),
    ("-n", (0, "nothing pytest says"), "FAILED core tests: nothing pytest says"),
    ("src/check_config.py", (1, "brands.json: no\n/x/config: 1 problem"),
     "FAILED orchard_hall folder: /x/config: 1 problem"),
    ("instance_tests", (0, "5 passed, 1 skipped in 1.00s"), "FAILED orchard_hall tests: 5 passed, 1 skipped"),
    ("instance_tests", (1, "1 failed, 4 passed in 1.00s"), "FAILED orchard_hall tests: 1 failed, 4 passed"),
    ("instance_tests", (5, "no tests ran in 0.01s"), "FAILED orchard_hall tests: no tests ran"),
    ("-n", (None, "5 passed in 1.00s\nstopped at the time limit"), "FAILED core tests: stopped at the time limit"),
    ("--require", (1, "a.md:1: ivy\n1 places name a private word"),
     "FAILED brand neutrality: 1 places name a private word"),
    ("--print-words", (2, "FAILED: no word list"), "FAILED brand neutrality: FAILED: no word list"),
    ("--require", (None, "stopped at the time limit"), "FAILED brand neutrality: stopped at the time limit"),
    ("run", (125, "no such image"), "FAILED core tests: Postgres did not start"),
])
def test_a_failed_check_fails_the_run_and_the_others_still_run(core, instance, commands, capsys, word, answer, line):
    commands.answers[word] = answer
    assert release_check.main([str(instance)]) == 1
    out = capsys.readouterr().out
    assert line in out and out.count("ok  ") == 3


def passes_while(change, core, instance):
    """A check that passes, while a checkout changes."""
    def check(*args):
        change(core, instance)
        return True, "", ""
    return check


@pytest.mark.parametrize("change", [make_instance_dirty, lambda core, instance: commit(instance, "another")])
def test_void_when_an_instance_changes_meanwhile(core, instance, commands, monkeypatch, change):
    monkeypatch.setattr(release_check, "instance_tests", passes_while(change, core, instance))
    with pytest.raises(SystemExit, match="VOID"):
        release_check.main([str(instance)])


def test_the_checkout_may_change_meanwhile(core, instance, commands, monkeypatch):
    monkeypatch.setattr(release_check, "instance_tests", passes_while(get_ahead, core, instance))
    assert release_check.main([str(instance)]) == 0


IMAGE = ["--image", "v0.2.0"]


def test_image_mode_only_checks_the_images_and_warns_of_another_pin(core, instance, commands, capsys):
    make_dirty(core, instance)   # the core's state doesn't matter here
    assert release_check.main([*IMAGE, str(instance)]) == 0
    (build, build_options), (run, _) = commands.ran
    assert build[:2] == ("docker", "build") and run[:2] == ("docker", "run")
    assert "--pull" in build and "CORE_VERSION=v0.2.0" in build and build_options["cwd"] == instance
    assert "DATABASE_URL=" in run and "PYTHONPATH=/app/src" in run
    assert f"{instance}/instance_tests:/app/instance_tests:ro" in run
    assert "WARNING orchard_hall: its Dockerfile builds on v0.1.0" in capsys.readouterr().out


@pytest.mark.parametrize("word,answer,line", [
    ("build", (1, "no such version"), "the image did not build"),
    ("run", (0, "5 passed, 1 skipped in 1.00s"), "5 passed, 1 skipped"),
])
def test_image_mode_fails(core, instance, commands, capsys, word, answer, line):
    commands.answers[word] = answer
    assert release_check.main([*IMAGE, str(instance)]) == 1
    assert f"FAILED orchard_hall in v0.2.0: {line}" in capsys.readouterr().out


def test_image_mode_needs_a_clean_instance(core, instance, commands, monkeypatch):
    monkeypatch.setattr(release_check, "image_tests", passes_while(make_instance_dirty, core, instance))
    with pytest.raises(SystemExit, match="VOID.*orchard_hall"):
        release_check.main([*IMAGE, str(instance)])
    with pytest.raises(SystemExit, match="orchard_hall: uncommitted changes"):
        release_check.main([*IMAGE, str(instance)])


@pytest.mark.parametrize("version", ["", "0.2.0", "v0.2", "develop"])
def test_image_mode_needs_a_version(core, instance, commands, version):
    with pytest.raises(SystemExit):
        release_check.main(["--image", version, str(instance)])
    assert not commands.ran


def test_image_mode_takes_no_commit(core, instance, commands):
    with pytest.raises(SystemExit):
        release_check.main([*IMAGE, "--commit", "HEAD", str(instance)])
    assert not commands.ran


@pytest.mark.parametrize("dockerfile", [
    "FROM core:v0.1.0\n", "ARG CORE_VERSION=v0.1.0\nFROM core:v0.1.0\n",
    "FROM core:${CORE_VERSION}\nARG CORE_VERSION=v0.1.0\n"])
def test_image_mode_needs_the_dockerfile_to_take_the_version(core, instance, commands, dockerfile):
    (instance / "Dockerfile").write_text(dockerfile)
    git(instance, "commit", "-am", "another Dockerfile")
    with pytest.raises(SystemExit, match="no ARG CORE_VERSION used by its FROM"):
        release_check.main([*IMAGE, str(instance)])
    assert not commands.ran


def test_tag_message_starts_from_the_highest_version(core, docker_log):
    """The release's merge commit is on main only, so its tag is not one of develop's own commits."""
    git(core, "tag", "v0.9.0")
    merge(core, "Merge task/old: released")
    git(core, "checkout", "-b", "main", "v0.9.0")
    git(core, "merge", "--no-ff", "-m", "Release", "develop")
    git(core, "tag", "v0.10.0")
    git(core, "tag", "vnext", "v0.9.0")
    git(core, "checkout", "develop")
    merge(core, "Merge task/new: not released")
    with release_check.Steps([]) as steps:
        message = release_check.tag_message(steps, core)
    assert "Merged since v0.10.0:\n- Merge task/new: not released\n\n" in message


def gone(pid):
    """Whether a process ended (a zombie counts), given a moment for it."""
    for _ in range(100):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


def test_a_time_limit_kills_the_whole_group(docker_log, tmp_path):
    start = time.monotonic()
    with release_check.Steps([]) as steps:
        code, output = steps.run("sh", "-c", "sleep 60 & echo $!; wait", limit=1, cwd=tmp_path)
    assert code is None and output.endswith("stopped at the time limit of 1 s")
    assert gone(output.split()[0])
    assert time.monotonic() - start < 30


def test_a_time_limit_holds_when_a_process_left_the_group(docker_log, tmp_path):
    """It keeps the command's output open, so waiting for the output to end would wait for it."""
    start = time.monotonic()
    with release_check.Steps([]) as steps:
        code, output = steps.run("sh", "-c", "setsid sh -c 'echo $$; exec sleep 60' & wait", limit=3, cwd=tmp_path)
    os.kill(int(output.split()[0]), signal.SIGKILL)
    assert code is None and time.monotonic() - start < 30


def test_ends_when_docker_does_not_answer(docker_log, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release_check, "CLEANUP_LIMIT_S", 1)
    (tmp_path / "bin" / "docker").write_text("#!/bin/sh\nexec sleep 60\n")
    start = time.monotonic()
    with release_check.Steps(["geo-release-test-0"]) as steps:
        pass
    os.killpg(steps.cleaner.pid, signal.SIGKILL)
    assert time.monotonic() - start < 30
    assert "Docker doesn't answer" in capsys.readouterr().out and not Path(steps.scratch).exists()


def test_cleans_up_after_an_error(docker_log):
    with pytest.raises(KeyboardInterrupt), release_check.Steps(["geo-release-test-0"]) as steps:
        raise KeyboardInterrupt
    assert not Path(steps.scratch).exists()
    assert docker_log.read_text() == "rm -f geo-release-test-0\nrmi -f geo-release-test-0\n"


def test_cleans_up_when_killed(docker_log, tmp_path):
    """kill -9 on the script: the command it was running, the container and the scratch folder still go."""
    pid_file = tmp_path / "pid"
    script = subprocess.Popen([sys.executable, "-c", f"""
import sys
sys.path.insert(0, {SCRIPTS!r})
import release_check
with release_check.Steps(["geo-release-test-0"]) as steps:
    print(steps.scratch, flush=True)
    steps.run("sh", "-c", "sleep 60 & echo $! > {pid_file}.new; mv {pid_file}.new {pid_file}; wait")
"""], stdout=subprocess.PIPE, text=True)
    scratch = Path(script.stdout.readline().strip())
    while script.poll() is None and not pid_file.exists():
        time.sleep(0.05)
    script.send_signal(signal.SIGKILL)
    script.communicate()
    assert gone(pid_file.read_text().strip())
    for _ in range(100):   # the cleaner removes the folder first, then the container
        if not scratch.exists() and "rm -f geo-release-test-0" in docker_log.read_text():
            break
        time.sleep(0.05)
    assert not scratch.exists()
    assert "rm -f geo-release-test-0" in docker_log.read_text()
