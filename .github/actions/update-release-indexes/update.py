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
# dependencies = ["httpx>=0.28", "pydantic>=2.0"]
# ///
"""Generate stable and development release indexes from published records and GHCR."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
from release_index import (
    CHANNELS,
    DIGEST,
    BuildKey,
    Channel,
    CompletedBuild,
    Records,
    ReleaseIndex,
    make_index,
    merge_records,
    read_index,
    utc_timestamp,
)

Registry = Callable[..., dict[str, Any]]
OCI = "org.opencontainers.image."


@dataclass
class PublishedFile:
    """A host's file at the start of this run.

    Attributes:
        document: Decoded file if present and readable.
        records: Immutable records extracted from the document.
        unavailable: A full rebuild could not compare this file.
    """

    document: ReleaseIndex | None
    records: Records
    unavailable: bool = False


def _registry(
    registry_script: Path, owner: str, command: str, *arguments: str
) -> dict[str, Any]:
    """Invoke the shared registry CLI, preserving its diagnostics on failure.

    Args:
        registry_script: Path to the registry CLI supplied by the caller.
        owner: GitHub login that owns the image repositories.
        command: Registry subcommand.
        *arguments: Arguments to pass to the registry subcommand.

    Returns:
        The JSON object written to standard output by the command.

    Raises:
        ValueError: The CLI fails or does not return a JSON object.
        OSError: The subprocess cannot start.
    """
    result = subprocess.run(
        [
            "uv",
            "run",
            "--script",
            str(registry_script),
            command,
            "--owner",
            owner,
            *arguments,
        ],
        text=True,
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(f"registry {command} failed: {result.stderr.strip()}")
    report = json.loads(result.stdout)
    if not isinstance(report, dict):
        raise ValueError(f"Expected an object from registry {command}")
    return report


def _published(
    client: httpx.Client,
    base_url: str,
    source: str,
    channel: Channel,
    repositories: dict[str, str],
    full_rebuild: bool,
) -> PublishedFile:
    """Fetch one channel for comparison and, during an update, for reuse.

    Args:
        client: HTTP client configured to follow release asset redirects.
        base_url: URL of the directory containing the published files.
        source: Expected GitHub repository URL in the index.
        channel: Release channel to download.
        repositories: Service repositories returned by the registry CLI.
        full_rebuild: Allow a registry-only recovery when this copy is unreadable.

    Returns:
        The file and its records, or its missing or unavailable state.

    Raises:
        ValueError: An ordinary update cannot read or validate the file.
    """
    url = f"{base_url}/{channel}.json"
    try:
        response = client.get(url)
        if response.status_code == 404:
            return PublishedFile(None, {})
        response.raise_for_status()
        document, records = read_index(response.content, channel, repositories, source)
        return PublishedFile(document, records)
    except (httpx.HTTPError, ValueError) as error:
        if not full_rebuild:
            raise ValueError(f"Cannot read {url}: {error}") from error
        print(f"Cannot compare {url}: {error}", file=sys.stderr)
        return PublishedFile(None, {}, unavailable=True)


def _platform_labels(
    registry: Registry, digests: dict[str, str]
) -> Iterator[tuple[str, dict[str, str]]]:
    """Read platform configurations through the verified index digests.

    Args:
        registry: Callable providing the registry labels command.
        digests: Index digest returned by classification for each service.

    Yields:
        The service and platform description paired with its release labels.

    Raises:
        ValueError: A digest is invalid, the command fails, or it returns
            a different digest or an empty set of platforms.
        OSError: The registry subprocess cannot start.
        KeyError: A required field is missing in the registry CLI response.
    """
    for service, digest in digests.items():
        if not DIGEST.fullmatch(digest):
            raise ValueError(f"Invalid index digest for {service}: {digest!r}")
        report = registry("labels", service, digest)
        if report["digest"] != digest or not report["platforms"]:
            raise ValueError(f"Expected platform labels for {service}@{digest}")
        for platform in report["platforms"]:
            yield f"{service}@{digest} {platform['platform']}", platform["labels"]


def _build_metadata(
    registry: Registry, digests: dict[str, str], version: str
) -> tuple[str, str]:
    """Derive the shared revision and latest creation time across all platforms.

    Args:
        registry: Callable providing the registry labels command.
        digests: Verified service index digests.
        version: Package version from the numbered registry tag.

    Returns:
        Full source commit and canonical UTC timestamp.

    Raises:
        ValueError: The registry command fails or returns invalid digest or platform
            data, including inconsistent revisions, versions or creation times.
        OSError: The registry subprocess cannot start.
        KeyError: A required field is missing in the registry CLI response.
    """
    revision = None
    times = []
    for location, labels in _platform_labels(registry, digests):
        if labels[OCI + "version"] != version:
            raise ValueError(f"Expected version {version} on {location}")
        current_revision = labels[OCI + "revision"]
        if revision is not None and revision != current_revision:
            raise ValueError(
                f"Expected revision {revision} on {location}, found {current_revision}"
            )
        revision = current_revision
        try:
            times.append(utc_timestamp(labels[OCI + "created"]))
        except ValueError as error:
            raise ValueError(f"Invalid creation time on {location}: {error}") from error
    if revision is None:
        raise ValueError(f"No platform labels found for {version}")
    # UTC timestamps sort chronologically after removing the common Z suffix.
    return revision, max(times, key=lambda value: value.removesuffix("Z"))


def _verified_build(
    registry: Registry, key: BuildKey, repositories: dict[str, str], public_key: Path
) -> CompletedBuild | None:
    """Admit a build only after signature and platform metadata checks.

    Args:
        registry: Callable providing registry classification and platform labels.
        key: Package version and build number found in the inventory.
        repositories: Service names and repository names from the same scan.
        public_key: Key selected by the caller for signature verification.

    Returns:
        The completed-build record, or None for a partial or unsigned build.

    Raises:
        ValueError: The registry CLI fails, the classification identifies a
            different build, or verified metadata is inconsistent.
        OSError: The registry subprocess cannot start.
        KeyError: A required field is missing in the registry CLI response.
    """
    report = registry(
        "classify",
        key.version,
        "--build",
        str(key.number),
        "--public-key",
        str(public_key),
    )
    (classification,) = report["builds"]
    tag = classification["tag"]
    if (report["version"], classification["number"], tag) != (
        key.version,
        key.number,
        f"{key.version}-build{key.number}",
    ):
        raise ValueError(f"Unexpected classification for {key}")
    if not classification["complete"]:
        print(
            f"Excluded {tag}: missing={classification['missing']}, "
            f"signature failures={classification['signature_failures']}",
            file=sys.stderr,
        )
        return None

    digests = classification["digests"]
    if digests.keys() != repositories.keys():
        raise ValueError(f"Missing or unexpected service digests for {tag}")
    revision, created = _build_metadata(registry, digests, key.version)
    images = {
        service: f"{repositories[service]}@{digest}"
        for service, digest in digests.items()
    }
    return CompletedBuild(tag=tag, revision=revision, created=created, images=images)


def _discovered_builds(inventory: dict[str, Any]) -> set[BuildKey]:
    """Collect the union of numbered tags and report versions awaiting import.

    Args:
        inventory: The shared registry command's list-tags result.

    Returns:
        Build identities observed on at least one service.

    Raises:
        ValueError: The registry returns inconsistent service or tag data.
        KeyError: The inventory lacks a required field.
    """
    if (
        not inventory["repositories"]
        or inventory["tags"].keys() != inventory["repositories"].keys()
    ):
        raise ValueError(
            "Registry inventory has inconsistent service repositories and tags"
        )
    builds = set()
    for tags in inventory["tags"].values():
        for tag in tags:
            version, number = tag.rsplit("-build", 1)
            builds.add(BuildKey(version, int(number)))
    for version in inventory["exact_versions"]:
        if BuildKey(version, 1) not in builds:
            print(f"No numbered {version}-build1 tag on any service.", file=sys.stderr)
    return builds


def _host_difference(
    previous: PublishedFile, current: ReleaseIndex, records: Records
) -> dict[str, Any]:
    """Report one channel's missing tags and reject a destructive replacement.

    Args:
        previous: File observed on this host.
        current: Newly generated document for the same channel.
        records: All build records selected for this generation.

    Returns:
        The comparison status and the tags absent from this host.

    Raises:
        ValueError: A previously published build would disappear or its
            digests or immutable metadata would change.
    """
    if previous.unavailable:
        return {"status": "unavailable", "missing_builds": None}
    for key, record in previous.records.items():
        if key not in records:
            raise ValueError(f"Registry rebuild would drop published {record.tag}")
        if record != records[key]:
            raise ValueError(
                f"Conflicting digests or metadata for published {record.tag}"
            )
    missing = []
    for package in current.versions:
        for number, build in package.builds.items():
            if BuildKey(package.version, int(number)) not in previous.records:
                missing.append(build.tag)
    status = "current" if previous.document == current else "outdated"
    if previous.document is None:
        status = "missing"
    return {"status": status, "missing_builds": missing}


def generate(
    client: httpx.Client,
    registry: Registry,
    public_key: Path,
    full_rebuild: bool,
    source: str,
    site_url: str | None,
) -> tuple[dict[Channel, ReleaseIndex], dict[str, dict[str, Any]]]:
    """Generate both indexes and determine the differences for each host.

    Args:
        client: Anonymous HTTP client configured to follow download redirects.
        registry: Callable providing list-tags, classify and labels JSON results.
        public_key: Caller-selected public key for verifying new numbered builds.
        full_rebuild: Reconstruct every build from the registry. Published files
            serve only for comparison in this mode.
        source: GitHub repository URL used in the index and to find release assets.
        site_url: Base URL of the documentation site, or None to skip its indexes.

    Returns:
        Documents keyed by channel and differences keyed by host and channel.

    Raises:
        ValueError: Registry commands fail, a required host file is unreadable,
            build metadata is invalid or published records conflict or would be lost.
        OSError: A registry subprocess cannot start.
        KeyError: A registry response omits a required field.
    """
    inventory = registry("list-tags")
    repositories = inventory["repositories"]
    candidates = _discovered_builds(inventory)
    records: Records = {}
    published = {}
    hosts = {"release": f"{source}/releases/download/release-indexes"}
    if site_url is not None:
        hosts["site"] = f"{site_url}/release-indexes"
    for host, base_url in hosts.items():
        for channel in CHANNELS:
            previous = _published(
                client, base_url, source, channel, repositories, full_rebuild
            )
            published[host, channel] = previous
            if not full_rebuild:
                merge_records(records, previous.records)

    for key in sorted(candidates - records.keys()):
        build = _verified_build(registry, key, repositories, public_key)
        if build is not None:
            records[key] = build

    indexes = {channel: make_index(channel, records, source) for channel in CHANNELS}
    differences: dict[str, dict[str, Any]] = {}
    for (host, channel), previous in published.items():
        differences.setdefault(host, {})[channel] = _host_difference(
            previous, indexes[channel], records
        )
    return indexes, differences


def _save(indexes: dict[Channel, ReleaseIndex], output_dir: Path) -> None:
    """Stage both documents before replacing either local channel file.

    Args:
        indexes: Complete documents for both channels.
        output_dir: Destination directory for this run.

    Raises:
        OSError: The directory or either file cannot be written or replaced.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir) as directory:
        staging = Path(directory)
        for channel, document in indexes.items():
            filename = f"{channel}.json"
            if (output_dir / filename).is_dir():
                raise IsADirectoryError(output_dir / filename)
            (staging / filename).write_text(
                document.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        # Restore earlier replacements if installing the second channel fails.
        with ExitStack() as rollback:
            for channel in CHANNELS:
                filename = f"{channel}.json"
                target = output_dir / filename
                previous = staging / f"{filename}.previous"
                existed = target.exists() or target.is_symlink()
                if existed:
                    shutil.copy2(target, previous, follow_symlinks=False)
                (staging / filename).replace(target)
                if existed:
                    rollback.callback(previous.replace, target)
                else:
                    rollback.callback(target.unlink)
            rollback.pop_all()


def _boolean(value: str) -> bool:
    """Read a boolean passed from a composite action input.

    Args:
        value: Lowercase true or false.

    Returns:
        The corresponding boolean.

    Raises:
        argparse.ArgumentTypeError: The value has another spelling.
    """
    if value not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value == "true"


def _report(output_dir: Path, differences: dict[str, dict[str, Any]]) -> None:
    """Report local file paths and comparisons to the workflow and CLI caller.

    Args:
        output_dir: Resolved directory for the generated files, including dry runs.
        differences: Per-host comparison for each release channel.

    Raises:
        OSError: The GitHub Actions output file cannot be written.
    """
    paths = {channel: str(output_dir / f"{channel}.json") for channel in CHANNELS}
    hosts = {host: differences.get(host, "") for host in ("site", "release")}
    if output_file := os.getenv("GITHUB_OUTPUT"):
        with Path(output_file).open("a", encoding="utf-8") as stream:
            for channel, path in paths.items():
                print(f"{channel}-file={path}", file=stream)
            for host, result in hosts.items():
                value = json.dumps(result) if result else ""
                print(f"{host}-status={value}", file=stream)
    print(json.dumps({"files": paths, "hosts": hosts}, indent=2))


def _repository_source(value: str) -> str:
    """Build the GitHub source URL from a repository name.

    Args:
        value: GitHub repository in OWNER/NAME form.

    Returns:
        The repository URL used in release indexes and downloads.

    Raises:
        argparse.ArgumentTypeError: The value does not name a GitHub repository.
    """
    repository = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]+", value)
    if repository is None or value.endswith(("/.", "/..")):
        raise argparse.ArgumentTypeError(
            "expected a GitHub repository in OWNER/NAME form"
        )
    return f"https://github.com/{value}"


def _site_base_url(value: str) -> str:
    """Validate and normalize a documentation site URL.

    Args:
        value: HTTPS base URL of the documentation site.

    Returns:
        The base URL with trailing slashes removed.

    Raises:
        argparse.ArgumentTypeError: The value is not an HTTPS base URL.
    """
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as error:
        raise argparse.ArgumentTypeError("expected an HTTPS site base URL") from error
    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or any(character.isspace() or character in "?#" for character in value)
    ):
        raise argparse.ArgumentTypeError("expected an HTTPS site base URL")
    return str(url).rstrip("/")


def main(argv: Sequence[str] | None = None) -> int:
    """Run generation, optionally write the files, and report publication gaps.

    Args:
        argv: Script arguments, or the process command line when omitted.

    Returns:
        Zero on success or one after reporting an operational error.

    Raises:
        SystemExit: Argument parsing prints help or rejects invalid usage.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry-script",
        type=Path,
        required=True,
        help="path to the registry CLI providing list-tags, classify and labels",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="directory for the two release indexes",
    )
    parser.add_argument(
        "--public-key", type=Path, required=True, help="trusted Dioptra public key"
    )
    parser.add_argument(
        "--dry-run",
        type=_boolean,
        nargs="?",
        const=True,
        default=False,
        help="report intended files without writing them",
    )
    parser.add_argument(
        "--full-rebuild",
        type=_boolean,
        nargs="?",
        const=True,
        default=False,
        help="derive all build records from the registry",
    )
    parser.add_argument(
        "--owner", required=True, help="GitHub owner of the image repositories"
    )
    parser.add_argument(
        "--repository",
        dest="source",
        type=_repository_source,
        required=True,
        metavar="OWNER/NAME",
        help="GitHub repository for the release assets and index source",
    )
    parser.add_argument(
        "--site-url", type=_site_base_url, help="HTTPS documentation site base URL"
    )
    args = parser.parse_args(argv)

    try:
        for executable in ("uv", "cosign"):
            if shutil.which(executable) is None:
                raise ValueError(f"Required executable missing from PATH: {executable}")
        registry_script = args.registry_script.resolve()
        for name, path in (
            ("registry script", registry_script),
            ("public key", args.public_key),
        ):
            if not path.is_file() or not os.access(path, os.R_OK):
                raise ValueError(f"Expected a readable {name} file at {path}")
        output_dir = args.output_dir.resolve()
        if any(character in str(output_dir) for character in "\r\n"):
            raise ValueError("Output paths must fit on one GitHub Actions output line")
        with httpx.Client(follow_redirects=True, timeout=30) as client:
            indexes, differences = generate(
                client,
                partial(_registry, registry_script, args.owner),
                args.public_key,
                args.full_rebuild,
                source=args.source,
                site_url=args.site_url,
            )
        if not args.dry_run:
            _save(indexes, output_dir)
        _report(output_dir, differences)
    except (ValueError, OSError, KeyError) as error:
        print(f"Release index generation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
