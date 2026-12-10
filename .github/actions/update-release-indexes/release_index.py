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
"""Read and assemble Dioptra's version 1 release index files."""

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

Channel = Literal["stable", "development"]
CHANNELS: tuple[Channel, ...] = ("stable", "development")
Version = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(dev[0-9]+)?$")]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
TIMESTAMP = re.compile(
    r"(?P<seconds>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]+))?(?P<offset>Z|[+-][0-9]{2}:[0-9]{2})",
    re.IGNORECASE,
)


class BuildKey(NamedTuple):
    """Identify one build independently of its publication host.

    Attributes:
        version: Package version in registry tag spelling.
        number: Positive build number within the version.
    """

    version: str
    number: int


class _IndexModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class CompletedBuild(_IndexModel):
    """Immutable registry facts for a build admitted to the release index.

    Attributes:
        tag: Numbered tag verified across all service images.
        revision: Source commit agreed by every platform.
        created: Latest platform creation time, in UTC.
        images: Service names and their digest-pinned pull references.
    """

    tag: str
    revision: Revision
    created: str
    images: dict[str, str]


Records = dict[BuildKey, CompletedBuild]


class PackageVersion(_IndexModel):
    """Completed builds and current maintenance status of a package version.

    Attributes:
        version: Package version in registry tag spelling.
        maintained: Whether the version currently receives maintenance builds.
        superseded_by: Next higher stable version, when one exists.
        latest_build: Highest completed build number.
        builds: Records keyed by decimal build number.
    """

    version: Version
    maintained: bool
    superseded_by: Version | None
    latest_build: Annotated[int, Field(gt=0)]
    builds: Annotated[dict[str, CompletedBuild], Field(min_length=1)]


class ReleaseIndex(_IndexModel):
    """The published document for one release channel.

    Attributes:
        format_version: Release index format understood by this reader.
        channel: Stable releases or development snapshots.
        source: Repository containing the source commits.
        versions: Versions with at least one completed build.
    """

    format_version: Annotated[int, Field(ge=1, le=1)]
    channel: Channel
    source: str
    versions: list[PackageVersion]


def utc_timestamp(value: str) -> str:
    """Normalize a platform creation label without rounding fractional seconds.

    Args:
        value: An RFC 3339 timestamp with a UTC offset.

    Returns:
        The UTC timestamp with insignificant fractional zeros removed.

    Raises:
        ValueError: The timestamp has invalid syntax, date, time or offset.
    """
    match = TIMESTAMP.fullmatch(value)
    if match is None:
        raise ValueError(f"Invalid platform creation time: {value!r}")
    offset = match["offset"].upper()
    if offset != "Z" and (int(offset[1:3]) > 23 or int(offset[4:]) > 59):
        raise ValueError(f"Invalid UTC offset: {offset}")
    seconds = datetime.fromisoformat(match["seconds"] + offset)
    base = seconds.astimezone(UTC).replace(tzinfo=None).isoformat()
    fraction = (match["fraction"] or "").rstrip("0")
    if fraction:
        return f"{base}.{fraction}Z"
    return f"{base}Z"


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys before a decoder can discard either value.

    Args:
        pairs: Members of one JSON object in input order.

    Returns:
        The decoded object with one value per name.

    Raises:
        ValueError: A member name occurs twice in the same object.
    """
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate JSON field: {name}")
        result[name] = value
    return result


def _check_build(
    key: BuildKey, build: CompletedBuild, repositories: dict[str, str]
) -> None:
    """Check the immutable identity and service references from a published file.

    Args:
        key: Identity from the version and build number containing the record.
        build: Record to check before reusing it without signature verification.
        repositories: Authoritative service names and repository paths.

    Raises:
        ValueError: The number, tag, creation time or service references are invalid.
    """
    if build.tag != f"{key.version}-build{key.number}":
        raise ValueError(f"Unexpected tag {build.tag!r} for {key}")
    if utc_timestamp(build.created) != build.created:
        raise ValueError(f"Noncanonical creation time in {build.tag}")
    if build.images.keys() != repositories.keys():
        raise ValueError(f"Incomplete or unknown service set in {build.tag}")
    for service, reference in build.images.items():
        repository, _, digest = reference.partition("@")
        if repository != repositories[service] or not DIGEST.fullmatch(digest):
            raise ValueError(f"Invalid {service} image reference in {build.tag}")


def read_index(
    content: bytes, channel: Channel, repositories: dict[str, str], source: str
) -> tuple[ReleaseIndex, Records]:
    """Read a published file and extract its immutable completed-build records.

    Args:
        content: UTF-8 JSON retrieved from one host.
        channel: Channel requested from that host.
        repositories: Service names and repositories reported by the registry CLI.
        source: Expected GitHub repository URL in the index.

    Returns:
        The document and a lookup by package version and numeric build number.

    Raises:
        ValueError: The JSON, format, channel, source, package version, build identity,
            timestamp or service references are invalid or duplicated.
    """
    raw = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_fields)
    document = ReleaseIndex.model_validate(raw)
    if document.channel != channel or document.source != source:
        raise ValueError(f"Unexpected channel or source in {channel}.json")
    records: Records = {}
    seen_versions: set[str] = set()
    for package in document.versions:
        if package.version in seen_versions or channel_for(package.version) != channel:
            raise ValueError(
                f"Duplicate or misplaced package version: {package.version}"
            )
        seen_versions.add(package.version)
        for number, build in package.builds.items():
            if not re.fullmatch(r"[1-9][0-9]*", number):
                raise ValueError(
                    f"Invalid build number {number!r} for {package.version}"
                )
            key = BuildKey(package.version, int(number))
            _check_build(key, build, repositories)
            records[key] = build
    return document, records


def channel_for(version: str) -> Channel:
    """Return the channel for a package version in registry spelling.

    Args:
        version: Stable version or development snapshot identifier.

    Returns:
        The name of its release channel.
    """
    return "development" if "dev" in version else "stable"


def merge_records(target: Records, incoming: Records) -> None:
    """Keep the union of builds and reject disagreements about a shared identity.

    Args:
        target: Records accumulated so far, updated in place.
        incoming: Records to add or compare.

    Raises:
        ValueError: Two copies identify different service images or immutable
            metadata for the same numbered build.
    """
    for key, record in incoming.items():
        existing = target.get(key)
        if existing is not None and existing != record:
            if existing.images != record.images:
                raise ValueError(f"Conflicting image digests for {record.tag}")
            raise ValueError(f"Conflicting build metadata for {record.tag}")
        target[key] = record


def _version_numbers(version: str) -> tuple[int, ...]:
    """Convert a package version to numeric sort keys.

    Args:
        version: Package version in registry tag spelling.

    Returns:
        Major, minor and patch numbers, followed by the development number if present.
    """
    return tuple(int(part) for part in version.replace("dev", ".").split("."))


def make_index(channel: Channel, records: Records, source: str) -> ReleaseIndex:
    """Arrange a channel's completed builds and derive its maintenance history.

    Args:
        channel: Channel to select from the available records.
        records: All completed builds, including those known to either host.
        source: GitHub repository URL to record in the index.

    Returns:
        A document ordered by descending numeric version, ascending numeric
        build and alphabetical service name.
    """
    packages: dict[str, dict[int, CompletedBuild]] = defaultdict(dict)
    for (version, number), build in records.items():
        if channel_for(version) == channel:
            images = dict(sorted(build.images.items()))
            packages[version][number] = build.model_copy(update={"images": images})

    versions = []
    successor = None
    for version in sorted(packages, key=_version_numbers, reverse=True):
        builds = packages[version]
        versions.append(
            PackageVersion(
                version=version,
                maintained=channel == "stable" and successor is None,
                superseded_by=successor,
                latest_build=max(builds),
                builds={str(number): builds[number] for number in sorted(builds)},
            )
        )
        if channel == "stable":
            successor = version
    return ReleaseIndex(
        format_version=1, channel=channel, source=source, versions=versions
    )
