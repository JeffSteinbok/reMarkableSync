"""Classify version-bump diffs and verify release provenance from committed files only."""

import argparse
import json
import re
import subprocess
import sys

VERSION_FILE = "remarkablesync/__version__.py"
NUMBER = r"(?:0|[1-9][0-9]*)"
SEMVER = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}")
LINE = re.compile(r'^__version__ = "([^"]*)"$', re.MULTILINE)
BRANCH = re.compile(rf"(release|prerelease)/({NUMBER}\.{NUMBER}\.{NUMBER})")


def git(*args):
    return subprocess.check_output(["git", *args])


def parse(text):
    """Return the one version in a version file, or raise ValueError."""
    found = LINE.findall(text)
    if len(found) != 1 or not SEMVER.fullmatch(found[0]):
        raise ValueError("Expected exactly one major.minor.patch __version__ line")
    return found[0]


def version_at(ref):
    return parse(git("show", f"{ref}:{VERSION_FILE}").decode())


def bump(version, part):
    major, minor, patch = map(int, version.split("."))
    return {
        "major": f"{major + 1}.0.0",
        "minor": f"{major}.{minor + 1}.0",
        "patch": f"{major}.{minor}.{patch + 1}",
    }[part]


def exact_bump(base, head="HEAD"):
    """Return the new version if head only increments the version line of base, else ''."""
    if not base or set(base) == {"0"}:
        return ""
    new = version_at(head)
    paths = git("diff", "--no-renames", "--name-only", "-z", base, head, "--").split(b"\0")
    # --summary catches mode changes, additions and deletions.
    if paths != [VERSION_FILE.encode(), b""] or git("diff", "--summary", base, head, "--"):
        return ""
    old = version_at(base)
    if new not in (bump(old, part) for part in ("major", "minor", "patch")):
        return ""
    original = git("show", f"{base}:{VERSION_FILE}").decode()
    if git("show", f"{head}:{VERSION_FILE}").decode() != original.replace(
        f'__version__ = "{old}"', f'__version__ = "{new}"', 1
    ):
        return ""
    return new


def verify_release(repository, sha, version, pulls):
    """Return 'release' or 'prerelease' for the exact merge of a release PR, else raise."""
    if git("rev-parse", "HEAD").decode().strip() != sha or version_at("HEAD") != version:
        raise ValueError("Checkout does not match the release")
    for pr in pulls:
        match = BRANCH.fullmatch(pr["head"]["ref"])
        if (
            pr["merged_at"]
            and pr["merge_commit_sha"] == sha
            and pr["base"]["ref"] == "main"
            and pr["head"]["repo"]
            and pr["head"]["repo"]["full_name"] == repository
            and match
            and match.group(2) == version
        ):
            return match.group(1)
    raise ValueError("Expected the exact merge of a release PR from this repository into main")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    classify = commands.add_parser("classify")
    classify.add_argument("base")
    classify.add_argument("head", nargs="?", default="HEAD")
    prepare = commands.add_parser("bump")
    prepare.add_argument("part", choices=["major", "minor", "patch"])
    verify = commands.add_parser("verify")
    verify.add_argument("repository")
    verify.add_argument("sha")
    verify.add_argument("version")
    args = parser.parse_args()
    if args.command == "classify":
        print(exact_bump(args.base, args.head))
    elif args.command == "bump":
        old = version_at("HEAD")
        new = bump(old, args.part)
        text = open(VERSION_FILE, encoding="utf-8", newline="").read()
        open(VERSION_FILE, "w", encoding="utf-8", newline="").write(
            text.replace(f'__version__ = "{old}"', f'__version__ = "{new}"', 1)
        )
        print(new)
    else:
        print(verify_release(args.repository, args.sha, args.version, json.load(sys.stdin)))
