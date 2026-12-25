#!/usr/bin/env python3
"""Fail when the quirks guide's `Code:` lines name code that is gone.

Why: issue #2109. The guide kept warnings about deleted code. Advisory only:
run by .github/workflows/doc-health.yml, never a required check.
"""

import argparse
import os
import re
import subprocess
import sys

GUIDE = os.path.join("docs", "agents", "11-intentional-quirks.md")
SELF_FILES = {"scripts/check-quirks-code-refs.py", "scripts/test-check-quirks-code-refs.sh"}
WORD = re.compile(r"[A-Za-z0-9_]+")
TICKED = re.compile(r"`([^`]+)`")
# What may stand between references; anything else is a reference someone forgot to backtick.
JOINERS = re.compile(r"\([^)]*\)|\b(?:and|in|or)\b|[\s,;.]")
TEST_PATH = re.compile(r"(^|/)(tests?|e2e)/|(^|/)test[_-]|\.(test|spec)\.")


def sections(text):
    """Return (heading, body lines) for each section, ignoring code fences."""
    found, fenced = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith(("## ", "### ")):
            found.append((line.strip(), []))
        elif found and not fenced:
            found[-1][1].append(line)
    return [s for s in found if not s[0].startswith("## 11. ")]


def check(repo, text):
    secs, faults, refs = sections(text), [], []
    if not secs:
        faults.append("the guide has no sections")
    for heading, body in secs:
        codes = [line[len("Code: "):].strip() for line in body if line.startswith("Code: ")]
        if not codes:
            faults.append(f"{heading}: no Code: line")
        for rest in codes:
            none = re.match(r"none\b(.*)", rest)
            if none:
                if not none.group(1).strip(" ()"):
                    faults.append(f"{heading}: Code: none needs a reason")
                continue
            items = TICKED.findall(rest)
            if not items:
                faults.append(f"{heading}: Code: line has no `backticked` reference")
            elif stray := JOINERS.sub("", TICKED.sub("", rest)):
                faults.append(f"{heading}: Code: line has text outside backticks: {stray}")
            refs += [(heading, item) for item in items]

    # One git call; a file or directory "exists" if it is tracked or holds a tracked file.
    files = [p for p in subprocess.run(["git", "-C", repo, "ls-files", "-z"], capture_output=True,
                                       check=True).stdout.decode("utf-8").split("\0") if p]
    known = set(files) | {"/".join(p.split("/")[:i]) for p in files for i in range(1, p.count("/") + 1)}
    names = {item for _, item in refs if "/" not in item}
    simple = {n for n in names if WORD.fullmatch(n)}
    found = set()
    for path in files:
        searchable = not (path.endswith((".md", ".lock", "pnpm-lock.yaml")) or path in SELF_FILES
                          or path.startswith((".cache/", "docs/", "packages/db/migrations/"))
                          or TEST_PATH.search(path))  # a test alone does not keep a warning alive
        if found == names:
            break
        if not searchable:
            continue
        try:
            with open(os.path.join(repo, path), "rb") as fh:
                body = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found |= simple & set(WORD.findall(body))  # whole-word match is exact for plain names
        for name in names - simple - found:  # names with punctuation: boundary regex
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", body):
                found.add(name)
    for heading, item in refs:
        if "/" in item:
            ok, kind = item.rstrip("/") in known, "path"
        else:
            ok, kind = item in found, "name"
        if not ok:
            faults.append(f"{heading}: {kind} `{item}` is not in the repository")
    return len(secs), len(refs), faults


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    default = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(description="Check code references in the quirks guide.")
    parser.add_argument("--repo", default=default, help="repository root (default: this checkout)")
    repo = parser.parse_args().repo
    guide = os.path.join(repo, GUIDE)
    if not os.path.isfile(guide):
        print(f"check-quirks-code-refs: guide not found: {guide}", file=sys.stderr)
        return 2
    with open(guide, encoding="utf-8") as fh:
        text = fh.read()
    try:
        n_secs, n_refs, faults = check(repo, text)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"check-quirks-code-refs: cannot list tracked files: {exc}", file=sys.stderr)
        return 2
    for fault in faults:
        print(fault)
    if faults:
        return 1
    print(f"OK: {n_secs} sections, {n_refs} code references")
    return 0


if __name__ == "__main__":
    sys.exit(main())
