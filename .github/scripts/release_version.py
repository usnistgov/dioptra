#!/usr/bin/env python
# This Software (Dioptra) is being made available as a public service by the
# National Institute of Standards and Technology (NIST), an Agency of the United
# States Department of Commerce. This software was developed in part by employees of
# NIST and in part by NIST contractors. Copyright in portions of this software that
# were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
# to Title 17 United States Code Section 105, works of NIST employees are not
# subject to copyright protection in the United States. However, NIST may hold
# international copyright in software created by its employees and domestic
# copyright (or licensing rights) in portions of software that were assigned or
# licensed to NIST. To the extent that NIST holds copyright in this software, it is
# being made available under the Creative Commons Attribution 4.0 International
# license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
# of the software developed or licensed by NIST.
#
# ACCESS THE FULL CC BY 4.0 LICENSE HERE:
# https://creativecommons.org/licenses/by/4.0/legalcode
# /// script
# requires-python = ">=3.11"
# dependencies = ["packaging>=23.2"]
# ///
"""Determine release and maintenance eligibility from the project version and Git tags."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from lib.constants import VERSION
from packaging.version import InvalidVersion, Version


class VersionName(NamedTuple):
    """Keep a version's original spelling alongside its PEP 440 comparison value.

    Attributes:
        raw: Exact version string from pyproject.toml or a Git tag.
        parsed: Version used for comparisons.
    """

    raw: str
    parsed: Version


def git(repo: Path, *arguments: str) -> bytes:
    """Read Git data from the selected checkout.

    Args:
        repo: Local repository root.
        *arguments: Git command and its arguments.

    Returns:
        The command's standard output as bytes.

    Raises:
        OSError: Git could not be started.
        ValueError: The Git command failed.
    """
    result = subprocess.run(
        ["git", *arguments],
        cwd=repo,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        capture_output=True,
    )
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(arguments)} failed: {message}")
    return result.stdout


def version_tags(repo: Path) -> list[VersionName]:
    """Read PEP 440 tags from a full checkout.

    Args:
        repo: Resolved local repository root.

    Returns:
        Parseable Git tags with their original spellings.

    Raises:
        OSError: Git could not be started.
        ValueError: Git failed, the path is not the repository root, or checkout
            history is shallow or cannot be determined.
    """
    checkout = git(repo, "rev-parse", "--show-toplevel", "--is-shallow-repository")
    root, shallow = checkout.removesuffix(b"\n").rsplit(b"\n", maxsplit=1)
    if Path(os.fsdecode(root)).resolve() != repo:
        raise ValueError(f"Use the repository root for --repo: {os.fsdecode(root)}")
    if shallow == b"true":
        raise ValueError(
            "A shallow checkout may omit version tags. Use full Git history."
        )
    if shallow != b"false":
        raise ValueError("Git did not report whether the checkout is shallow")

    tags = []
    for tag in git(repo, "tag", "--list").decode("utf-8", errors="replace").split("\n"):
        try:
            tags.append(VersionName(tag, Version(tag)))
        except InvalidVersion:
            continue
    return tags


def project_version(contents: bytes) -> VersionName:
    """Read the literal project version and parse it for comparison.

    Args:
        contents: Raw bytes of the checkout's pyproject.toml.

    Returns:
        The project version in its original and parsed forms.

    Raises:
        ValueError: The file is invalid TOML or project.version is missing, is of
            the wrong type, or cannot be parsed as a PEP 440 version.
    """
    try:
        project = tomllib.loads(contents.decode("utf-8")).get("project")
        version = project.get("version") if isinstance(project, dict) else None
        if not isinstance(version, str):
            raise ValueError("[project].version must be a string")
        return VersionName(version, Version(version))
    except ValueError as error:
        raise ValueError(f"Invalid pyproject.toml: {error}") from error


def highest_version(versions: Iterable[VersionName]) -> VersionName | None:
    """Find the highest version by PEP 440 order.

    Args:
        versions: Versions to compare.

    Returns:
        The highest version, with tied versions ordered by original spelling, or
        None if the input is empty.
    """
    return max(
        versions, key=lambda version: (version.parsed, version.raw), default=None
    )


def release_decision(
    branch: str,
    version: VersionName,
    highest_stable: VersionName | None,
    highest_tag: VersionName | None,
) -> tuple[str, str]:
    """Decide whether the supplied branch should publish its project version.

    Args:
        branch: Branch whose release rules apply.
        version: Project version of the selected checkout.
        highest_stable: Highest Dioptra stable tag, if one exists.
        highest_tag: Highest PEP 440 tag of any kind, if one exists.

    Returns:
        The release decision and its explanation.
    """
    if branch == "main":
        if version.parsed.is_prerelease or re.fullmatch(VERSION, version.raw) is None:
            return "fail", "main requires a stable version in X.Y.Z form"
        previous = highest_stable
    elif branch == "dev":
        if (
            not version.parsed.is_devrelease
            or re.fullmatch(VERSION, version.raw) is None
        ):
            return "fail", "dev requires a development version in X.Y.ZdevN form"
        previous = highest_tag
    else:
        return "fail", f"Release detection applies to main and dev, got {branch!r}"

    if previous is None:
        return "release", f"No applicable version tag exists for {branch}"
    if version.parsed > previous.parsed:
        return "release", f"{version.raw} is newer than {previous.raw}"
    if version.parsed == previous.parsed:
        return "none", f"{version.raw} equals existing tag {previous.raw}"
    return "fail", f"{version.raw} is older than {previous.raw}"


def maintenance_decision(
    repo: Path,
    version: VersionName,
    highest_stable: VersionName | None,
    contents: bytes,
) -> tuple[str, str]:
    """Decide whether main has an eligible stable release for maintenance.

    Args:
        repo: Local repository root.
        version: Project version of main.
        highest_stable: Highest Dioptra stable tag, if one exists.
        contents: Raw bytes of main's pyproject.toml.

    Returns:
        The maintenance decision and its explanation.

    Raises:
        OSError: Git could not be started.
        ValueError: Git could not read pyproject.toml at the stable tag.
    """
    if highest_stable is None:
        return "fail", "No stable tag exists"
    if version.parsed > highest_stable.parsed:
        return "skip", f"{version.raw} is newer than the highest stable tag"
    if version.parsed < highest_stable.parsed:
        return "fail", f"{version.raw} is older than the highest stable tag"

    tagged = git(
        repo, "show", "--no-textconv", f"refs/tags/{highest_stable.raw}:pyproject.toml"
    )
    if contents != tagged:
        return (
            "fail",
            f"pyproject.toml differs from the file at tag {highest_stable.raw}",
        )
    return "build", f"pyproject.toml matches the file at tag {highest_stable.raw}"


def main(argv: Sequence[str] | None = None) -> int:
    """Print a release or maintenance decision as JSON.

    Args:
        argv: Command arguments, defaulting to sys.argv when omitted.

    Returns:
        0 for a successful decision, 1 for a fail decision, or 2 when inputs
        prevent a decision.

    Raises:
        SystemExit: The caller requests help or supplies invalid arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="repository root")
    commands = parser.add_subparsers(dest="command", required=True)
    release = commands.add_parser("release", help="decide whether to publish a release")
    release.add_argument(
        "--branch", required=True, help="branch whose release rules apply"
    )
    commands.add_parser(
        "maintenance", help="decide whether to build maintenance images"
    )
    args = parser.parse_args(argv)

    try:
        if shutil.which("git") is None:
            raise ValueError("Required executable missing from PATH: git")
        repo = args.repo.resolve()
        contents = (repo / "pyproject.toml").read_bytes()
        version = project_version(contents)
        tags = version_tags(repo)
        highest_stable = highest_version(
            tag
            for tag in tags
            if not tag.parsed.is_prerelease and re.fullmatch(VERSION, tag.raw)
        )
        stable_tag = highest_stable.raw if highest_stable else None
        if args.command == "release":
            highest_tag = highest_version(tags)
            decision, reason = release_decision(
                args.branch, version, highest_stable, highest_tag
            )
            report = {
                "channel": "development" if version.parsed.is_prerelease else "stable",
                "highest_stable_tag": stable_tag,
                "highest_tag": highest_tag.raw if highest_tag else None,
            }
        else:
            decision, reason = maintenance_decision(
                repo, version, highest_stable, contents
            )
            report = {"tag": stable_tag}
    except (OSError, ValueError) as error:
        print(f"release_version.py: {error}", file=sys.stderr)
        return 2

    print(
        json.dumps(
            {"decision": decision, "reason": reason, "version": version.raw, **report}
        )
    )
    return int(decision == "fail")


if __name__ == "__main__":
    sys.exit(main())
