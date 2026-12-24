"""Checks that this public repository names nothing on a private word list: the brands, places and sites of the
instances built on it. The words are never in the repository (docs/testing.md, "Brand neutrality").

    python3 scripts/check_neutral.py [--require] [<instance folder>...]
        the tracked files, and every commit and tag message since the last release
    python3 scripts/check_neutral.py --text FILE        one text, before it is published
    python3 scripts/check_neutral.py --print-words      the whole list, to fill CI's secret

Exit code: 0 clean (or no word list), 1 names found, 2 not checked, with the reason on stderr (with --require, also when
there is no word list). With CI set it prints neither the words nor where they are: a place in a public file gives the
word away.
"""
import argparse
import codecs
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
WORDS_FILE = "neutral-words.txt"      # the maintainer's own list, in the folder above the checkout
ANYWHERE = 8                          # a name with this many letters is found inside other words too
LETTER = r"[^\W\d_]"
ESCAPE = r"\\[bnrt]"                  # \n or \b as typed in code: not the first letter of the word after it
TAG = r"</?[a-z][^<>]{0,200}>"
PREFIX = r"(?<!\\)[bfru]{1,2}[\"']"      # of a Python string continued on the next line: f"
# What may stand between the words of a name: a line break and the next line's indent too. No text can be read as two of
# these alternatives, or a long one would take exponential time.
GAP = rf"(?:{ESCAPE}|{TAG}|{PREFIX}|[\W\d_]){{0,40}}"
ENCODED = re.compile(r"(?<!\\)\\+u[0-9a-f]{4}|(?:%[0-9a-f]{2})+|&#?\w{1,31};", re.I)
NO_ACCENT_TO_DROP = str.maketrans({"ð": "d", "þ": "th", "æ": "ae", "ø": "o", "ß": "ss", "ł": "l", "đ": "d", "œ": "oe"})


# Text: the same name, however it is written, becomes the same letters. Line breaks stay, for the line numbers.

def decoded(match):
    code = match[0]
    if code[0] == "\\":
        text = chr(int(code[-4:], 16))
    elif code[0] == "%":
        try:
            text = unquote(code, errors="strict")
        except UnicodeDecodeError:   # not a URL's: '%fa' starts a word in LIKE '%fair%'
            text = code
    else:
        text = html.unescape(code)
    return text.replace("\n", " ")


@lru_cache(maxsize=None)
def plain(char):
    kept = [c for c in unicodedata.normalize("NFKD", char) if unicodedata.category(c) not in ("Mn", "Mc", "Me", "Cf")]
    return "".join(kept).lower().translate(NO_ACCENT_TO_DROP)


def fold(text):
    return re.sub(r"[^\x00-\x7f]", lambda m: plain(m[0]), text).lower()


def read(raw):
    """The text of a file or message; empty for a binary file, recognised as git does."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    if b"\0" in raw[:8000]:
        return ""
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return raw.decode("latin-1")


# Words

def entry(line):
    """An entry in its one spelling: folded words, one space between them, and its * at either end."""
    name = line.strip()
    words = " ".join(re.findall(r"[^\W_]+", fold(ENCODED.sub(decoded, name))))
    if not re.search(LETTER, words):
        raise ValueError(f"an entry without letters: {line!r}")
    return "*" * name.startswith("*") + words + "*" * name.endswith("*")


def parse(text):
    """(entries, entries dropped with !) of a list."""
    lines = [re.split(r"(?:^|\s)#", line)[0].strip() for line in text.splitlines()]
    return ({entry(line) for line in lines if line and line[0] != "!"},
            {entry(line[1:]) for line in lines if line and line[0] == "!"})


def word_list(instances, require):
    """The resolved entries, sorted: those in NEUTRAL_WORDS if it is set, else the maintainer's file and the brands of
    the instances next to this checkout and of those given. Empty when `require` misses one of the two."""
    if "NEUTRAL_WORDS" in os.environ:
        return sorted(parse(os.environ["NEUTRAL_WORDS"].replace(",", "\n"))[0])
    file = ROOT.parent / WORDS_FILE
    words, dropped = parse(file.read_text(encoding="utf-8")) if file.exists() else (set(), set())
    # In a linked worktree .git is a file: its main checkout has the list
    lists = [path for path in ROOT.parent.glob("*/config/brands.json") if not (path.parents[1] / ".git").is_file()]
    lists += [folder / "config" / "brands.json" for folder in instances]
    if require and not (words and lists):
        return []
    brands = {entry(name) for path in lists for name in json.loads(path.read_text(encoding="utf-8"))}
    return sorted(words | (brands - dropped))


def pattern(word):
    name = word.strip("*")
    found = GAP.join(name.split())
    if sum(map(str.isalpha, name)) < ANYWHERE:
        if word[0] != "*":
            found = rf"(?:(?<!{LETTER})|(?<={ESCAPE})){found}"
        if word[-1] != "*":
            found = rf"{found}(?!{LETTER})"
    return re.compile(found)


# What is public: each function yields (place, text).

def git(*args, **options):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, **options)
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(result.stderr).strip()}")
    return result.stdout


def names(*args):
    """The names a git command prints between zero bytes."""
    return sorted({os.fsdecode(name) for name in git(*args).split(b"\0") if name})


def last_release():
    """The highest version tag, or None. Not one on the commit checked: that is the release being made."""
    tags = git("tag", "--list", "v[0-9]*", "--no-contains", "HEAD", "--sort=-version:refname").decode().split()
    return tags[0] if tags else None


def tracked_files():
    for name in names("ls-files", "-z"):
        path = ROOT / name
        yield f"path {name}", name
        if path.is_symlink():
            yield name, os.readlink(path)
        elif path.is_file():
            yield name, read(path.read_bytes())


def history(since):
    """Every commit's message, paths and file versions after `since` (None: from the first commit), and the messages of
    the tags after it."""
    if git("rev-parse", "--is-shallow-repository").strip() == b"true":
        raise RuntimeError("a shallow clone lacks the history to check")
    commits = f"{since}..HEAD" if since else "HEAD"
    # -c: of a merge, only what differs from all its parents; the rest is in the commits it merges
    for name in names("log", "-c", "--root", "--diff-filter=d", "--name-only", "-z", "--format=",
                      commits):
        yield f"path {name} in a commit", name
    objects = [line.partition(" ")[::2] for line in os.fsdecode(git("rev-list", "--objects", commits)).split("\n")
               if line]
    objects += [(tag, "") for tag in git("tag", *(["--no-merged", since] if since else [])).decode().split()]
    output, position = git("cat-file", "--batch", input="\n".join(name for name, _ in objects).encode()), 0
    for name, path in objects:
        start = output.index(b"\n", position) + 1
        _, kind, size = output[position:start].split()
        position = start + int(size) + 1
        content = output[start:position - 1]
        if kind == b"blob":
            yield f"{path} (blob {name[:10]})", read(content)
        elif kind != b"tree":     # a commit or a tag: its headers, an empty line, its message
            yield f"message of {name[:10]}", read(content.partition(b"\n\n")[2])


def find(places, words):
    """A line for each place that names a word. A text already seen, such as a file's committed version, is skipped."""
    patterns, seen = [(word, pattern(word)) for word in words], set()
    for place, text in places:
        if text in seen:
            continue
        seen.add(text)
        # Decoded, and as written: the '%41' of LIKE '%41st street%' is no code
        readings, lines = {fold(ENCODED.sub(decoded, text)), fold(text)}, set()
        for folded in readings:
            for word, regex in patterns:
                line, counted = 1, 0
                for match in regex.finditer(folded):
                    line, counted = line + folded.count("\n", counted, match.start()), match.start()
                    lines.add((line, word))
        yield from (f"{place}:{line}: {word}" for line, word in sorted(lines))


def check(args, in_ci):
    if args.print_words and in_ci:
        print("--print-words refuses to run in CI: its log is public", file=sys.stderr)
        return 2
    words = word_list(args.instances, args.require or args.print_words)
    if not words:
        if not (args.require or args.print_words):
            print("SKIPPED: no word list")
            return 0
        print("FAILED: no word list" if "NEUTRAL_WORDS" in os.environ else
              f"FAILED: no word list: it needs {WORDS_FILE} above the checkout and an instance's config/brands.json",
              file=sys.stderr)
        return 2
    listed = f"{len(words)} words (list {hashlib.sha256(chr(10).join(words).encode()).hexdigest()[:8]})"
    if args.print_words:
        # One line: GitHub masks each line of a secret by itself, and *** inside a public name gives the word away
        print(*words, sep=", ")
        print(listed, file=sys.stderr)
        return 0
    if args.text:
        places = [(args.text, read(args.text.read_bytes()))]
    else:
        since = None if args.since == "root" else args.since or last_release()
        places = [*tracked_files(), *history(since)]
    found = list(find(places, words))
    if found and not in_ci:
        print(*found, sep="\n")
    if found:
        print(f"{len(found)} places name a private word{': run it locally' if in_ci else ''}; {listed}")
        return 1
    print(f"clean: {listed}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instances", nargs="*", type=Path, metavar="instance folder",
                    help="add its brands (those next to this checkout are always read)")
    ap.add_argument("--require", action="store_true", help="fail when there is no word list")
    ap.add_argument("--since", metavar="REF", help="check the commits after REF, or all with 'root'")
    ap.add_argument("--text", type=Path, metavar="FILE", help="check only this text")
    ap.add_argument("--print-words", action="store_true", help="print the word list")
    args = ap.parse_args(argv)
    in_ci = bool(os.environ.get("CI"))
    sys.stdout.reconfigure(errors="backslashreplace")   # a file's name can be any bytes
    try:
        return check(args, in_ci)
    except Exception as error:   # its message or traceback could hold a word or a place
        print("FAILED: the check did not run" + (": run it locally" if in_ci else f": {type(error).__name__}: {error}"),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
