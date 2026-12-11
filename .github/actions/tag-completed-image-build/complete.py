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
# dependencies = []
# ///
"""Assign a numbered build to seven signed image indexes and update release aliases."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Literal, NamedTuple

VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:dev[0-9]+)?"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
TIMESTAMP = re.compile(
    r"(?P<seconds>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]+))?(?P<offset>Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
    re.IGNORECASE,
)
CREATED = "org.opencontainers.image.created"
SERVICE_COUNT = 7
RegistryCommand = Callable[..., dict[str, Any]]
Timestamp = tuple[datetime, str]


class Build(NamedTuple):
    """Identify a numbered build by its package version and build number.

    Attributes:
        version: Exact version as spelled in its Git and image tags.
        number: Positive build number within the version.
    """

    version: str
    number: int

    @property
    def tag(self) -> str:
        """Format the build's immutable registry tag.

        Returns:
            The exact version followed by its numbered build suffix.
        """
        return f"{self.version}-build{self.number}"


class Outcome(NamedTuple):
    """Report the outcome and the number used for this build, if any.

    Attributes:
        result: Whether the action assigned, reused or refused a build number.
        build_number: Selected number, or None after a refusal.
    """

    result: Literal["new", "reused", "refused"]
    build_number: int | None


def run_registry(
    script: Path, owner: str, command: str, *arguments: str
) -> dict[str, Any]:
    """Call the registry CLI and preserve its diagnostic on failure.

    Args:
        script: Caller-supplied path to the registry CLI.
        owner: GitHub login that owns the image repositories.
        command: Registry subcommand.
        *arguments: Arguments to pass to the registry subcommand.

    Returns:
        The JSON object reported by the registry CLI.

    Raises:
        OSError: The subprocess cannot start.
        ValueError: The command fails or its output is not a JSON object.
    """
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--script",
            str(script),
            command,
            "--owner",
            owner,
            *arguments,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ValueError(
            f"registry {command} {' '.join(arguments)} failed: {result.stderr.strip()}"
        )
    report = json.loads(result.stdout)
    if not isinstance(report, dict):
        raise ValueError(f"Expected a JSON object from registry {command}")
    return report


def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Decode an object while detecting a duplicated service name.

    Args:
        pairs: Object entries in the order they appear in the input.

    Returns:
        The decoded object with unique names.

    Raises:
        ValueError: The input contains duplicate names.
    """
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate service in digests: {name}")
        result[name] = value
    return result


def parse_digests(value: str) -> dict[str, str]:
    """Parse a service-to-index map and require full SHA-256 digests.

    Args:
        value: Raw JSON supplied to the digests option.

    Returns:
        The index digest reported for each supplied service.

    Raises:
        ValueError: The JSON is invalid, a service is duplicated, or a digest is invalid.
    """
    digests = json.loads(value, object_pairs_hook=unique_fields)
    if not isinstance(digests, dict):
        raise ValueError("Expected a JSON object mapping services to index digests")
    for service, digest in digests.items():
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError(f"Expected a full sha256 index digest for {service}")
    return digests


def timestamp(value: str, *, require_utc: bool = False) -> Timestamp:
    """Return a timestamp sortable by UTC time with its full fractional precision.

    Args:
        value: Time with a UTC offset in RFC 3339 form.
        require_utc: Require a zero offset for the workflow input.

    Returns:
        Whole seconds in UTC followed by the fractional digits without trailing zeros.

    Raises:
        ValueError: The date, syntax or required offset is invalid.
    """
    match = TIMESTAMP.fullmatch(value)
    if match is None:
        raise ValueError(f"Expected an ISO 8601 timestamp with a UTC offset: {value!r}")
    seconds = datetime.fromisoformat(match["seconds"] + match["offset"].upper())
    if require_utc and seconds.utcoffset() != timedelta(0):
        raise ValueError(f"Expected started-at in UTC: {value!r}")
    return seconds.astimezone(UTC), (match["fraction"] or "").rstrip("0")


def read_inventory(
    registry: RegistryCommand, digests: dict[str, str]
) -> dict[Build, set[str]]:
    """Group numbered tags by build and confirm the input covers the service set.

    Args:
        registry: Registry CLI bound to the selected script.
        digests: Requested image digests keyed by service.

    Returns:
        The services that already have each numbered build tag.

    Raises:
        OSError: The registry CLI cannot start.
        ValueError: The inventory is unusable or the digests omit or add services.
        KeyError: The registry response lacks a required field.
    """
    inventory = registry("list-tags")
    services = set(inventory["repositories"])
    if len(services) != SERVICE_COUNT or services != inventory["tags"].keys():
        raise ValueError(
            "Expected tag lists for the seven registered service repositories"
        )
    if services != digests.keys():
        missing = ", ".join(sorted(services - digests.keys())) or "none"
        extra = ", ".join(sorted(digests.keys() - services)) or "none"
        raise ValueError(
            f"Expected exactly the registered services (missing: {missing}, extra: {extra})"
        )
    builds: dict[Build, set[str]] = {}
    for service, tags in inventory["tags"].items():
        for tag in tags:
            version, number = tag.rsplit("-build", 1)
            builds.setdefault(Build(version, int(number)), set()).add(service)
    return builds


def matching_build(
    registry: RegistryCommand, builds: dict[Build, set[str]], digests: dict[str, str]
) -> Build | None:
    """Identify a previously assigned number that can accept all requested digests.

    Args:
        registry: Registry CLI bound to the selected script.
        builds: Numbered tags of this version, including partially tagged builds.
        digests: Requested image digests keyed by service.

    Returns:
        The build with at least one matching digest, or None if none matches.

    Raises:
        OSError: The registry CLI cannot start.
        ValueError: A registry command fails, more than one build matches, or the
            matched build already has a different digest on one of its services.
        KeyError: The registry response lacks a required field.
    """
    matches, conflicts = set(), set()
    for build, services in builds.items():
        for service in sorted(services):
            previous = registry("resolve", service, build.tag)["digest"]
            if previous == digests[service]:
                matches.add(build)
            else:
                conflicts.add(build)
    if len(matches) > 1:
        raise ValueError("The supplied digests match more than one build number")
    if matches & conflicts:
        build = next(iter(matches))
        raise ValueError(f"Existing {build.tag} has a conflicting service digest")
    return next(iter(matches), None)


def latest_creation(
    registry: RegistryCommand, build: Build, services: set[str]
) -> Timestamp:
    """Find the latest OCI creation time across every platform of a tagged build.

    Args:
        registry: Registry CLI bound to the selected script.
        build: Build whose existing numbered tags supply the labels.
        services: Services included in the complete build.

    Returns:
        The latest UTC platform timestamp across all service indexes.

    Raises:
        OSError: The registry CLI cannot start.
        ValueError: The registry fails, labels are absent or a timestamp is invalid.
        KeyError: The registry response lacks a required field.
    """
    created = []
    for service in sorted(services):
        platforms = registry("labels", service, build.tag)["platforms"]
        if not platforms:
            raise ValueError(f"No platform labels for {service}:{build.tag}")
        for platform in platforms:
            created.append(timestamp(platform["labels"][CREATED]))
    return max(created)


def version_aliases(version: str, completed: set[str]) -> list[str]:
    """Choose aliases for the highest stable version in each applicable series.

    Args:
        version: Exact spelling of the build's version.
        completed: Versions with a numbered tag present across all services.

    Returns:
        The exact-version alias and eligible stable series aliases in write order.
    """
    if "dev" in version:
        return [version]
    current = tuple(int(part) for part in version.split("."))
    newer = [
        stable
        for candidate in completed
        if "dev" not in candidate
        and (stable := tuple(int(part) for part in candidate.split("."))) > current
    ]
    aliases = [version]
    major, minor, _ = version.split(".")
    if not any(stable[:2] == current[:2] for stable in newer):
        aliases.append(f"{major}.{minor}")
    if not any(stable[0] == current[0] for stable in newer):
        aliases.append(major)
    if not newer:
        aliases.append("latest")
    return aliases


def apply_tags(
    registry: RegistryCommand,
    digests: dict[str, str],
    tags: Sequence[str],
    public_key: Path,
    dry_run: bool,
) -> None:
    """Apply or preview each tag across the service images.

    The caller orders numbered tags before moving aliases so all service images
    have the numbered tag before aliases move. Write each result and any
    readback timing to the completion job log through standard error.

    Args:
        registry: Registry CLI bound to the selected script.
        digests: Requested image digests keyed by service.
        tags: Build tag followed by any eligible aliases.
        public_key: Trusted public key used to verify the indexes.
        dry_run: Ask the registry CLI to verify and preview each tag write.

    Raises:
        OSError: The registry CLI cannot start.
        ValueError: A tag operation or signature check fails, or the registry
            CLI does not return a JSON object.
        KeyError: A tag result or its reported timing lacks a required field.
    """
    options = ["--public-key", str(public_key)]
    if dry_run:
        options.append("--dry-run")
    for tag in tags:
        for service, digest in sorted(digests.items()):
            report = registry("tag", service, digest, tag, *options)
            message = f"{service}:{tag} {report['action']} {digest}"
            if readback := report.get("readback"):
                message += (
                    f" (readback in {readback['elapsed_seconds']:.3f}s "
                    f"after {readback['reads']} reads)"
                )
            print(message, file=sys.stderr)


def complete(
    registry: RegistryCommand,
    version: str,
    digests: dict[str, str],
    started_at: Timestamp,
    public_key: Path,
    dry_run: bool,
) -> Outcome:
    """Reuse or assign a build number and move aliases for the newest build.

    Args:
        registry: Registry CLI bound to the selected script.
        version: Package version to complete, in exact tag spelling.
        digests: Verified index identifiers for the current build.
        started_at: Workflow run start time in UTC.
        public_key: Trusted public key used to verify the indexes.
        dry_run: Verify the inputs and preview all proposed writes.

    Returns:
        The result of the completion attempt and its selected build number.

    Raises:
        OSError: The registry CLI cannot start.
        ValueError: An input, registry response, tag operation or verification fails.
        KeyError: The registry response lacks a required field.
    """
    inventory = read_inventory(registry, digests)
    builds = {
        build: services
        for build, services in inventory.items()
        if build.version == version
    }
    finished = {
        build for build, services in inventory.items() if len(services) == SERVICE_COUNT
    }
    latest = max(
        (build.number for build in finished if build.version == version), default=0
    )
    existing = matching_build(registry, builds, digests)
    if existing is not None:
        selected = existing
        result: Literal["new", "reused"] = "reused"
    else:
        if (
            latest
            and latest_creation(registry, Build(version, latest), set(digests))
            > started_at
        ):
            print(
                f"The run started before {Build(version, latest).tag}", file=sys.stderr
            )
            return Outcome("refused", None)
        number = max((build.number for build in builds), default=0) + 1
        selected = Build(version, number)
        result = "new"

    tags = [selected.tag]
    # Repairing an older numbered build must preserve the aliases of a newer build.
    if selected.number >= latest:
        tags.extend(version_aliases(version, {build.version for build in finished}))
    apply_tags(registry, digests, tags, public_key, dry_run)
    return Outcome(result, selected.number)


def boolean(value: str) -> bool:
    """Parse the dry-run input exposed by the composite action.

    Args:
        value: The supplied boolean in text form.

    Returns:
        True for true or false for false, regardless of case.

    Raises:
        argparse.ArgumentTypeError: The value is not true or false.
    """
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value.lower() == "true"


def report_outcome(outcome: Outcome) -> None:
    """Write the CLI result and set step outputs when run in GitHub Actions.

    Args:
        outcome: Result and selected build number returned by completion.

    Raises:
        OSError: The GitHub Actions step output file cannot be opened or written.
    """
    outputs = {
        "result": outcome.result,
        "build-number": str(outcome.build_number)
        if outcome.build_number is not None
        else "",
        "new-build": str(outcome.result == "new").lower(),
    }
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as file:
            for name, value in outputs.items():
                file.write(f"{name}={value}\n")
    print(json.dumps(outputs))


def main(argv: Sequence[str] | None = None) -> int:
    """Parse completion inputs and run the action.

    Args:
        argv: Command-line arguments, defaulting to the process command line.

    Returns:
        Zero after a decision or one after reporting an operational error.

    Raises:
        SystemExit: Argument parsing displays help or rejects the command line.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry-script", type=Path, required=True)
    parser.add_argument(
        "--owner", required=True, help="GitHub owner of the image repositories"
    )
    parser.add_argument("--version", required=True)
    parser.add_argument("--digests", required=True)
    parser.add_argument("--started-at", required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--dry-run", type=boolean, default=False, nargs="?", const=True)
    args = parser.parse_args(argv)

    try:
        tools = ("uv", "cosign") if args.dry_run else ("uv", "cosign", "crane")
        for tool in tools:
            if shutil.which(tool) is None:
                raise ValueError(f"Required executable missing from PATH: {tool}")
        for name, path in (
            ("registry script", args.registry_script),
            ("public key", args.public_key),
        ):
            if not path.is_file() or not os.access(path, os.R_OK):
                raise ValueError(f"Expected a readable {name} file at {path}")
        if re.fullmatch(VERSION, args.version) is None:
            raise ValueError(
                "Expected a package version of the form X.Y.Z or X.Y.ZdevN"
            )
        outcome = complete(
            partial(run_registry, args.registry_script.resolve(), args.owner),
            args.version,
            parse_digests(args.digests),
            timestamp(args.started_at, require_utc=True),
            args.public_key,
            args.dry_run,
        )
        report_outcome(outcome)
    except (OSError, ValueError, KeyError) as error:
        print(f"Image build completion failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
