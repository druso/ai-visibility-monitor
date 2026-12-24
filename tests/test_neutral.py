"""scripts/check_neutral.py: which spellings are the same name, what it reads of a repository, where the words come
from, and that in CI it never says a word or a place. Git is real, on repositories made here; every name is invented."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "check_neutral.py"
sys.path.insert(0, str(SCRIPT.parent))

import check_neutral  # noqa: E402


@pytest.fixture(autouse=True)
def no_settings(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NEUTRAL_WORDS", raising=False)


# Matching

@pytest.mark.parametrize("word,text", [
    ("Orchard Hall", "at ORCHARD  hall."), ("Orchard Hall", "orchard-hall"), ("Orchard Hall", "ORCHARD_HALL_URL"),
    ("Orchard Hall", "www.orchardhall.example"), ("Orchard Hall", "the orchard\n    hall"),
    ("Orchard Hall", "> orchard\n> **hall**"), ("Orchard Hall", r"'orchard\nhall'"), ("Orchard Hall", "myorchardhalls"),
    ("Plum Café", "plum cafe"), ("plum cafe", "Plum Café"), ("Plum Café", "Plum Cafe\u0301"),
    ("Plum Café", r"Plum Caf\u00e9"), ("Plum Café", r"Plum Caf\\u00E9"), ("Plum Café", "plum%20caf%C3%A9"),
    ("Plum Café", "Plum&nbsp;Caf&eacute;"), ("Plum Café", "Plum Caf&#233;"), ("Plum Café", "Plum Caf&#xE9;"),
    ("Møllebæk Garð", "mollebaek gard"), ("Þórsłeß", "thorsless"), ("Œdđa", "oedda"),
    ("Ivy", "the Ivy, open"), ("Ivy", "ivy_url"), ("Ivy", "ivy2"), ("Ivy", r"'\nIvy'"), ("Ivy", r"\bivy\b"),
    ("Orchard Hall", "orchard" + "\n" + " " * 39 + "hall"), ("Orchard Hall", 'Orchard <b class="x">Hall</b>'),
    ("Orchard Hall", "Orchard<br/>Hall"), ("Orchard Hall", 'f"the Orchard "\n    f"Hall"'),
    ("Fairgrounds", "LIKE '%fairgrounds%'"), ("Dean Café", "LIKE '%dean%20caf%C3%A9%'"),
    ("41st Street", "LIKE '%41st street%'"), ("ivy*", "ivyhouse"), ("*ivy", "myivy"), ("*ivy*", "myivyhouse"),
    ("Вальдория", "в вальдории и Вальдория"), ("果樹園", "果樹園 の"), ("*果樹園*", "この果樹園の"),
])
def test_found(word, text):
    assert list(check_neutral.find([("x", text)], [check_neutral.entry(word)]))


@pytest.mark.parametrize("word,text", [
    ("Ivy", "ivyhouse"), ("Ivy", "myivy"), ("ivy*", "myivy"), ("*ivy", "ivyhouse"), ("Ivy", "myivyhouse"),
    ("Ivy", "éivy"), ("Orchard Hall", "orchard town hall"), ("Orchard Hall", "orchard" + " " * 41 + "hall"),
    ("Orchard Hall", "orchard <b>town</b> hall"),
])
def test_not_found(word, text):
    assert not list(check_neutral.find([("x", text)], [check_neutral.entry(word)]))


def test_the_line_is_the_file_s_own():
    text = "one%0Aone\none&#10;one \\u000a\nOrchard\nHall and Ivy"
    assert list(check_neutral.find([("a.md", text)], ["ivy", "orchard hall"])) == [
        "a.md:3: orchard hall", "a.md:4: ivy"]


@pytest.mark.parametrize("raw", [
    "Plum Café".encode("latin-1"), "Plum Café".encode("utf-16"), b"\xfe\xff" + "Plum Café".encode("utf-16-be")])
def test_other_encodings(raw):
    assert check_neutral.read(raw) == "Plum Café"


@pytest.mark.parametrize("text", [
    "\\" * 300_000, "orchard" + " " * 300_000, "ivy\n" * 200_000, "orchard" + "<b>" * 100_000,
    ("orchard" + r'\b"' * 50) * 2000, ("orchard" + "<1>" * 50) * 2000,
    "&#" + "9" * 300_000 + ";", "orchard <a " * 30_000])
def test_a_hostile_text_takes_no_time(text):
    start = time.monotonic()
    list(check_neutral.find([("x", text)], ["orchard hall", "ivy"]))
    assert time.monotonic() - start < 10


def test_the_list_s_format():
    words, dropped = check_neutral.parse("# a comment\n\nPlum Café  # another\nplum-cafe\nivy*\n! Fern\n")
    assert words == {"plum cafe", "ivy*"} and dropped == {"fern"}


@pytest.mark.parametrize("line", ["*", "2024", "!", "--"])
def test_an_entry_without_letters_is_an_error(line):
    with pytest.raises(ValueError, match="without letters"):
        check_neutral.parse(line)


# In a repository

def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=folder, check=True,
                   capture_output=True)


def commit(folder, message="work", **files):
    for name, text in files.items():
        (folder / name).write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "--allow-empty", "-m", message)


def brands(folder, *names):
    (folder / "config").mkdir(parents=True)
    (folder / "config" / "brands.json").write_text(json.dumps({name: {} for name in names}))
    return folder


@pytest.fixture
def core(tmp_path, monkeypatch):
    """A released checkout, with a word file above it and an instance next to it."""
    folder = tmp_path / "core"
    git(tmp_path, "init", "-b", "develop", "core")
    commit(folder, "first", readme="A tool")
    git(folder, "tag", "-a", "v0.1.0", "-m", "Release")
    commit(folder, "second")
    (tmp_path / "neutral-words.txt").write_text("valdoria\n!Fern\n")
    brands(tmp_path / "instance", "Orchard Hall", "Fern")
    monkeypatch.setattr(check_neutral, "ROOT", folder)
    return folder


def run(capsys, *args):
    """(exit code, lines printed on either output)."""
    code = check_neutral.main([*map(str, args)])
    return code, "".join(capsys.readouterr()).splitlines()


def test_clean(core, capsys):
    commit(core, "A fern", readme="A fern in a hall")
    code, lines = run(capsys, "--require")
    assert code == 0 and len(lines) == 1 and lines[0].startswith("clean: 2 words (list ")


def in_a_file(core):
    commit(core, readme="A tool\nfor Orchard Hall")


def in_a_file_not_committed(core):
    (core / "readme").write_text("for Orchard Hall")


def in_a_path(core):
    commit(core, **{"orchard_hall.md": "x"})


def in_a_path_of_any_bytes(core):
    (core / os.fsdecode(b"\xff_orchard_hall")).touch()
    git(core, "add", "-A")


def in_a_link_s_target(core):
    (core / "link").symlink_to("../orchard-hall")
    git(core, "add", "-A")


def in_a_commit_message(core):
    commit(core, "Work\n\nfor Orchard Hall")


def in_a_tag_message(core):
    git(core, "tag", "-a", "note", "-m", "for Orchard Hall")


def in_the_message_of_the_release_being_made(core):
    git(core, "tag", "-a", "v0.2.0", "-m", "for Orchard Hall")


def in_a_file_since_removed(core):
    commit(core, **{"notes": "x\nfor Orchard Hall"})
    (core / "notes").unlink()
    commit(core)


def in_a_path_since_renamed(core):
    commit(core, **{"orchard_hall.md": "x"})
    git(core, "mv", "orchard_hall.md", "other.md")
    commit(core)


def in_a_merge_s_own_change(core):
    git(core, "checkout", "-b", "task")
    commit(core)
    git(core, "checkout", "develop")
    git(core, "merge", "--no-ff", "--no-commit", "task")
    commit(core, "Merge", **{"orchard_hall.md": "x"})
    git(core, "rm", "orchard_hall.md")
    commit(core)


PLACES = [
    (in_a_file, "readme:2: orchard hall"), (in_a_file_not_committed, "readme:1: orchard hall"),
    (in_a_path, "path orchard_hall.md:1: orchard hall"),
    (in_a_path_of_any_bytes, r"path \udcff_orchard_hall:1:"), (in_a_link_s_target, "link:1: orchard hall"),
    (in_a_commit_message, "message of "), (in_a_tag_message, "message of note:1: orchard hall"),
    (in_the_message_of_the_release_being_made, "message of v0.2.0:1: orchard hall"),
    (in_a_file_since_removed, "notes (blob "), (in_a_path_since_renamed, "path orchard_hall.md in a commit:1:"),
    (in_a_merge_s_own_change, "path orchard_hall.md in a commit:1:")]


@pytest.mark.parametrize("change,place", PLACES)
def test_finds_a_name(core, capsys, change, place):
    change(core)
    code, lines = run(capsys)
    assert code == 1 and lines[0].startswith(place) and lines[0].endswith(": orchard hall")
    assert len(lines) == 2 and lines[1].startswith("1 places name a private word; 2 words (list ")


@pytest.mark.parametrize("change", [change for change, _ in PLACES])
def test_in_ci_no_word_line_or_place(core, capsys, monkeypatch, change):
    change(core)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("NEUTRAL_WORDS", "orchard hall\nvaldoria\n")
    code, lines = run(capsys, "--require")
    code_of_list = check_neutral.hashlib.sha256(b"orchard hall\nvaldoria").hexdigest()[:8]
    assert (code, lines) == (1, [
        f"1 places name a private word: run it locally; 2 words (list {code_of_list})"])


def test_an_untracked_or_binary_file_is_ignored(core, capsys):
    commit(core)
    (core / "image").write_bytes(b"\x89\0 Orchard Hall")
    git(core, "add", "image")
    (core / "orchard_hall").write_text("Orchard Hall")
    assert run(capsys)[0] == 0


def test_the_last_release_is_the_highest_version_even_when_not_an_ancestor(core, capsys):
    """The release's merge commit is on main only. A name before it was accepted; a name after it is found."""
    in_a_commit_message(core)
    git(core, "checkout", "-b", "main", "v0.1.0")
    git(core, "merge", "--no-ff", "-m", "Release", "develop")
    git(core, "tag", "-a", "v0.10.0", "-m", "Release")
    git(core, "checkout", "develop")
    git(core, "tag", "-a", "v0.9.0", "-m", "Release", "HEAD~1")
    commit(core)
    assert run(capsys)[0] == 0
    in_a_commit_message(core)
    assert run(capsys)[0] == 1


def test_removing_a_released_path_is_clean(core, capsys):
    in_a_path(core)
    git(core, "tag", "v0.2.0")
    git(core, "rm", "orchard_hall.md")
    commit(core)
    assert run(capsys)[0] == 0


def test_since(core, capsys):
    in_a_commit_message(core)
    assert run(capsys, "--since", "HEAD")[0] == 0
    git(core, "tag", "v0.2.0")
    git(core, "tag", "vnext", "v0.1.0")   # no version, so no release
    commit(core)
    assert run(capsys)[0] == 0
    assert run(capsys, "--since", "root")[0] == 1
    assert run(capsys, "--since", "v0.1.0")[0] == 1


def test_since_root_reads_the_first_commit_s_paths(tmp_path, capsys, monkeypatch):
    git(tmp_path, "init", "core")
    git(tmp_path / "core", "config", "log.showRoot", "false")
    commit(tmp_path / "core", **{"orchard_hall.md": "x"})
    git(tmp_path / "core", "mv", "orchard_hall.md", "other.md")
    commit(tmp_path / "core")
    monkeypatch.setattr(check_neutral, "ROOT", tmp_path / "core")
    monkeypatch.setenv("NEUTRAL_WORDS", "orchard hall")
    code, lines = run(capsys, "--since", "root")
    assert code == 1 and lines[0] == "path orchard_hall.md in a commit:1: orchard hall"


def test_a_shallow_clone_is_not_checked(core, capsys, monkeypatch):
    git(core.parent, "clone", "--depth", "1", core.as_uri(), "shallow")
    monkeypatch.setattr(check_neutral, "ROOT", core.parent / "shallow")
    code, lines = run(capsys)
    assert code == 2 and "shallow" in lines[0]


def test_one_text(core, capsys, tmp_path):
    in_a_file(core)
    draft = tmp_path / "draft"
    draft.write_text("Release")
    assert run(capsys, "--text", draft)[0] == 0
    draft.write_text("Release\nfor Valdoria")
    code, lines = run(capsys, "--text", draft)
    assert code == 1 and lines[0] == f"{draft}:2: valdoria"


# Where the words come from

def test_print_words_gives_the_same_list_back(core, capsys, monkeypatch, tmp_path):
    given = brands(tmp_path / "elsewhere" / "other", "Plum Café")
    linked = brands(tmp_path / "linked", "Granary")
    (linked / ".git").write_text("gitdir: elsewhere")
    assert check_neutral.main(["--print-words", str(given)]) == 0
    printed = capsys.readouterr()
    assert printed.out == "orchard hall, plum cafe, valdoria\n"
    monkeypatch.setenv("NEUTRAL_WORDS", printed.out)
    assert run(capsys, "--require") == (0, [f"clean: {printed.err.strip()}"])


def test_a_failed_print_words_leaves_the_secret_empty(core, capsys, monkeypatch):
    """`--print-words | gh secret set` sets whatever is printed, whether it failed or not."""
    for fail in without_a_file, with_a_bad_entry, in_ci:
        fail(core, monkeypatch)
        assert check_neutral.main(["--print-words"]) == 2
        assert capsys.readouterr().out == ""


def test_print_words_refuses_in_ci(core, capsys, monkeypatch):
    monkeypatch.setenv("CI", "true")
    assert run(capsys, "--print-words") == (2, ["--print-words refuses to run in CI: its log is public"])


def without_a_file(core, monkeypatch):
    (core.parent / "neutral-words.txt").unlink()


def without_instances(core, monkeypatch):
    (core.parent / "instance" / "config" / "brands.json").unlink()


def with_a_bad_entry(core, monkeypatch):
    (core.parent / "neutral-words.txt").write_text("2024")


def in_ci(core, monkeypatch):
    monkeypatch.setenv("CI", "true")


def with_an_empty_secret(core, monkeypatch):
    monkeypatch.setenv("NEUTRAL_WORDS", "")


@pytest.mark.parametrize("change", [without_a_file, without_instances, with_an_empty_secret])
@pytest.mark.parametrize("option", ["--require", "--print-words"])
def test_a_missing_list_fails_when_required(core, capsys, monkeypatch, change, option):
    change(core, monkeypatch)
    code, lines = run(capsys, option)
    assert code == 2 and len(lines) == 1 and lines[0].startswith("FAILED: no word list")


def test_no_word_list_is_skipped_unless_required(core, capsys, monkeypatch):
    without_a_file(core, monkeypatch)
    without_instances(core, monkeypatch)
    assert run(capsys) == (0, ["SKIPPED: no word list"])


@pytest.mark.parametrize("args,words", [
    (["--require"], "orchard hall\n*2024*"), (["--since", "orchard-hall"], "ivy"), (["--text", "orchard-hall"], "ivy")])
def test_an_error_in_ci_says_nothing_of_what_it_holds(core, monkeypatch, args, words):
    """The script as CI runs it, both outputs read: a bad entry, git's own error, a missing file."""
    in_a_file(core)
    (core / "scripts").mkdir()
    (core / "scripts" / SCRIPT.name).write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("NEUTRAL_WORDS", words)
    result = subprocess.run([sys.executable, f"scripts/{SCRIPT.name}", *args], cwd=core, capture_output=True,
                            text=True)
    assert result.returncode == 2
    assert result.stdout + result.stderr == "FAILED: the check did not run: run it locally\n"
