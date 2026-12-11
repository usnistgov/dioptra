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
# dependencies = ["httpx>=0.28"]
# ///
"""Inspect, verify and tag the seven Dioptra service images on GHCR."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import httpx
from lib.constants import BUILD_TAG, DIGEST, SERVICES, TAG, VERSION
from lib.ghcr import RegistryError, Repository

TAG_READBACK_TIMEOUT = 300
TAG_READBACK_INTERVAL = 5


class SignatureError(RegistryError):
    """Cosign could not verify a signature for the expected digest."""


def verify(
    repository: Repository, reference: str, expected: str, public_key: Path
) -> None:
    """Verify that Dioptra signed the expected image index.

    A tag can move between registry requests. Checking the digest in Cosign's
    verified payload ties the signature to the index the caller inspected.

    Args:
        repository: Service repository containing the index.
        reference: Tag or digest to pass to Cosign.
        expected: SHA-256 digest the signed payload must identify.
        public_key: Path to the trusted Dioptra public key.

    Raises:
        SignatureError: No valid signature identifies the expected digest.
        RegistryError: GHCR returns an invalid token, Cosign reports an operational
            error, or its verified output cannot be read.
        httpx.HTTPError: The anonymous pull token cannot be retrieved.
        OSError: Cosign cannot be started.
        subprocess.TimeoutExpired: Cosign exceeds the verification timeout.
    """
    separator = "@" if DIGEST.fullmatch(reference) else ":"
    image = f"{repository.image}{separator}{reference}"
    result = subprocess.run(
        [
            "cosign",
            "verify",
            "--key",
            str(public_key),
            "--output",
            "json",
            "--registry-token",
            repository.pull_token,
            image,
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    # Cosign v3 distinguishes absent or nonmatching signatures from tool failures.
    if result.returncode in (10, 12, 13):
        raise SignatureError(
            f"No verified signature for {image} (cosign exit {result.returncode})"
        )
    if result.returncode:
        raise RegistryError(f"Cosign failed for {image} (exit {result.returncode})")
    try:
        payloads = json.loads(result.stdout)
        if not isinstance(payloads, list):
            raise RegistryError(f"Expected a list of verified signatures for {image}")
        for payload in payloads:
            if payload["critical"]["image"]["docker-manifest-digest"] == expected:
                return
    except (ValueError, TypeError, KeyError) as error:
        raise RegistryError(
            f"Invalid signature data from Cosign for {image}"
        ) from error
    raise SignatureError(f"Cosign did not verify {expected} through {image}")


@dataclass(frozen=True, order=True)
class Build:
    """A package version and its numbered container build.

    Attributes:
        version: Package version as it appears in GHCR tags.
        number: Positive build number within that version.
        tag: Registry tag identifying this build.
    """

    version: str
    number: int

    @property
    def tag(self) -> str:
        """Format the registry tag for this build.

        Returns:
            The package version followed by ``-build`` and its build number.
        """
        return f"{self.version}-build{self.number}"


def numbered_builds(tags: Iterable[str], version: str | None) -> set[Build]:
    """Find numbered builds in one service repository.

    Args:
        tags: Published tags from one service repository.
        version: Exact package version to include, or ``None`` for all versions.

    Returns:
        The distinct builds advertised by this service's numbered tags.

    Raises:
        RegistryError: The registry returns an invalid token, tag list or page link.
        httpx.HTTPError: A registry request fails.
    """
    builds = set()
    for tag in tags:
        match = BUILD_TAG.fullmatch(tag)
        if match is None:
            continue
        if version is None or match["version"] == version:
            builds.add(Build(match["version"], int(match["number"])))
    return builds


def list_tags(
    repositories: dict[str, Repository], version: str | None
) -> dict[str, Any]:
    """List numbered tags and the exact versions visible during the same scan.

    Args:
        repositories: Service repositories, keyed by service name.
        version: Exact version filter, or ``None`` for the full inventory.

    Returns:
        Numbered tags by service, repository names, and the union of exact
        version tags. An exact version tag alone does not identify a build.

    Raises:
        RegistryError: A registry token, tag list or pagination link is invalid.
        httpx.HTTPError: A registry request fails.
    """
    numbered = {}
    exact_versions: set[str] = set()
    for service, repository in repositories.items():
        tags = list(repository.tags())
        builds = numbered_builds(tags, version)
        numbered[service] = [build.tag for build in sorted(builds)]
        exact_versions.update(tag for tag in tags if re.fullmatch(VERSION, tag))
    if version is not None:
        exact_versions.intersection_update([version])
    return {
        "tags": numbered,
        "repositories": {
            service: repository.image for service, repository in repositories.items()
        },
        "exact_versions": sorted(exact_versions),
    }


def classify_build(
    build: Build,
    repositories: dict[str, Repository],
    inventory: dict[str, set[Build]],
    public_key: Path,
) -> dict[str, Any]:
    """Check whether one build has a signed index for every service.

    Args:
        build: Package version and build number to check.
        repositories: The seven service repositories, keyed by service name.
        inventory: Numbered builds found on each service during tag discovery.
        public_key: Path to the trusted Dioptra public key.

    Returns:
        The build number, tag, completion status and missing services.
        A fully tagged build also reports the digest observed on each service
        and any signature failures. A failed signature makes the build incomplete.

    Raises:
        RegistryError: An index cannot be read or Cosign reports an operational error.
        httpx.HTTPError: A registry request fails.
        OSError: Cosign cannot be started.
        subprocess.TimeoutExpired: Cosign exceeds the verification timeout.
    """
    tag = build.tag
    missing = [service for service in repositories if build not in inventory[service]]
    digests = {}
    failures = {}
    if not missing:
        for service, repository in repositories.items():
            digest, _ = repository.index(tag)
            digests[service] = digest
            try:
                verify(repository, tag, digest, public_key)
            except SignatureError as error:
                failures[service] = str(error)
    return {
        "tag": tag,
        "number": build.number,
        "complete": not missing and not failures,
        "missing": missing,
        "digests": digests,
        "signature_failures": failures,
    }


def classify(
    repositories: dict[str, Repository],
    version: str,
    build: int | None,
    public_key: Path,
) -> dict[str, Any]:
    """Classify builds of a package version and find its highest build number.

    A tag on even one service reserves that build number. Selecting a single
    build limits signature verification while preserving the version-wide count.

    Args:
        repositories: The seven service repositories, keyed by service name.
        version: Exact package version to inspect.
        build: Positive build number to check, or ``None`` for all observed builds.
        public_key: Path to the trusted Dioptra public key.

    Returns:
        The package version, the highest observed number (zero if none), and
        the results for the selected builds in numeric order.

    Raises:
        RegistryError: Tag discovery, index validation or running Cosign fails.
        httpx.HTTPError: A registry request fails.
        OSError: Cosign cannot be started.
        subprocess.TimeoutExpired: Cosign exceeds the verification timeout.
    """
    inventory = {}
    observed: set[Build] = set()
    for service, repository in repositories.items():
        builds = numbered_builds(repository.tags(), version)
        inventory[service] = builds
        observed.update(builds)
    selected = sorted(observed) if build is None else [Build(version, build)]
    return {
        "version": version,
        "highest_build": max((item.number for item in observed), default=0),
        "builds": [
            classify_build(item, repositories, inventory, public_key)
            for item in selected
        ],
    }


def write_tag(repository: Repository, digest: str, tag: str) -> None:
    """Apply a tag to an existing index in the same repository.

    Args:
        repository: Service whose tag will be written using the caller's
            Docker credentials.
        digest: SHA-256 digest of the source index.
        tag: Destination tag name.

    Raises:
        RegistryError: Crane reports a failed write.
        OSError: Crane cannot be started.
        subprocess.TimeoutExpired: Crane exceeds the write timeout.
    """
    result = subprocess.run(
        ["crane", "tag", f"{repository.image}@{digest}", tag],
        capture_output=True,
        timeout=120,
    )
    if result.returncode:
        raise RegistryError(
            f"crane tag failed for {repository.image}:{tag} (exit {result.returncode})"
        )


def wait_for_tag(
    repository: Repository, tag: str, digest: str, previous: str | None
) -> dict[str, int | float]:
    """Wait for a tag to resolve to the digest that was just written.

    GHCR can acknowledge a write before readers see it. Reads of the pre-write
    digest or a missing manifest may resolve within the polling deadline.
    A different digest can indicate a competing write and fails immediately.

    Args:
        repository: Service repository containing the tag.
        tag: Tag just written by Crane.
        digest: Expected signed index digest.
        previous: Digest observed before the write, or None for a missing tag.

    Returns:
        A dictionary containing ``elapsed_seconds`` since the write completed
        and ``reads``, the number of tag resolution attempts.

    Raises:
        RegistryError: The deadline expires, the tag resolves to an unexpected
            digest, or the registry response or index fails validation.
        httpx.HTTPError: A tag or token request fails. A timeout at the
            polling deadline is reported as a RegistryError.
    """
    started = monotonic()
    deadline = started + TAG_READBACK_TIMEOUT
    reads = 0
    observed = "no manifest response"
    image = f"{repository.image}:{tag}"
    while monotonic() < deadline:
        reads += 1
        try:
            actual = repository.existing_digest(tag, deadline=deadline)
        except (TimeoutError, httpx.TimeoutException):
            if monotonic() < deadline:
                raise
            break
        now = monotonic()
        observed = actual or "manifest missing"
        if now >= deadline:
            break
        if actual == digest:
            return {"elapsed_seconds": round(now - started, 3), "reads": reads}
        if actual not in (None, previous):
            raise RegistryError(
                f"{image} resolves to {actual}, expected {digest} "
                f"after {now - started:.3f}s and {reads} reads"
            )
        sleep(min(TAG_READBACK_INTERVAL, deadline - now))

    raise RegistryError(
        f"Timed out waiting for {image} to resolve to {digest} "
        f"after {monotonic() - started:.3f}s and {reads} reads. "
        f"Last observation: {observed}"
    )


def tag_image(
    repository: Repository,
    digest: str,
    tag: str,
    dry_run: bool,
    public_key: Path,
    *,
    keep_existing: bool = False,
) -> dict[str, Any]:
    """Apply or preview a tag and check that it identifies the signed index.

    A failed check after a write can leave the tag present. A retry with the
    same digest verifies that tag again. Callers must serialize competing
    writes because reading the destination and writing it are separate requests.

    Args:
        repository: Service containing both the source index and destination tag.
        digest: SHA-256 digest of the signed source index.
        tag: Destination tag. A numbered build tag may only identify one digest.
        dry_run: Whether to preview a change without writing the tag.
        public_key: Path to the trusted Dioptra public key.
        keep_existing: Preserve an existing non-numbered tag on a different digest.

    Returns:
        The repository name, tag, digest and action. The action is ``tagged``
        after a verified write, ``unchanged`` for an existing match, or
        ``would_tag`` for a proposed write. An existing conflicting non-numbered
        tag preserved by ``keep_existing`` reports ``kept`` and its ``existing_digest``.
        A verified write includes ``readback`` with elapsed seconds since the
        write completed and the number of attempts to resolve the updated tag.

    Raises:
        SignatureError: Verification fails for the source or destination.
        RegistryError: A numbered tag conflicts, readback expires or observes an
            unexpected digest, registry or signature data is invalid, or an
            external tool reports an operational error.
        httpx.HTTPError: A registry request fails.
        OSError: A required executable cannot be started.
        subprocess.TimeoutExpired: An external command exceeds its timeout.
    """
    repository.index(digest)
    verify(repository, digest, digest, public_key)
    previous = repository.existing_digest(tag)
    result: dict[str, Any] = {
        "service_image": repository.image,
        "tag": tag,
        "digest": digest,
    }
    if previous == digest:
        actual, _ = repository.index(tag)
        if actual != digest:
            raise RegistryError(
                f"{repository.image}:{tag} resolves to {actual}, expected {digest}"
            )
        action = "unchanged"
    elif previous is not None and BUILD_TAG.fullmatch(tag):
        raise RegistryError(
            f"Numbered tag {repository.image}:{tag} already identifies {previous}"
        )
    elif previous is not None and keep_existing:
        return {**result, "action": "kept", "existing_digest": previous}
    elif dry_run:
        action = "would_tag"
    else:
        write_tag(repository, digest, tag)
        result["readback"] = wait_for_tag(repository, tag, digest, previous)
        action = "tagged"

    if action != "would_tag":
        verify(repository, tag, digest, public_key)
    return {**result, "action": action}


def owner_login(value: str) -> str:
    """Validate the GitHub login that owns the image repositories.

    Args:
        value: Owner supplied on the command line.

    Returns:
        The login in lowercase for use in GHCR repository names.

    Raises:
        argparse.ArgumentTypeError: The value is not a supported GitHub login.
    """
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", value) is None:
        raise argparse.ArgumentTypeError(
            "expected a GitHub login with 1 to 39 ASCII letters, digits or hyphens,"
            " beginning with a letter or digit"
        )
    return value.lower()


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse and validate the command line.

    Args:
        argv: Arguments after the script name, or ``None`` to use the process
            command line.

    Returns:
        Parsed arguments for the selected registry command.

    Raises:
        SystemExit: Help was requested or an argument is missing or invalid.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    common_options = argparse.ArgumentParser(add_help=False)
    common_options.add_argument(
        "--owner",
        type=owner_login,
        required=True,
        help="GitHub owner of the image repositories",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser(
        "list-tags", parents=[common_options], help="list numbered tags on each service"
    )
    listing.add_argument("--version", help="limit results to this package version")
    signing_options = argparse.ArgumentParser(add_help=False)
    signing_options.add_argument(
        "--public-key",
        type=Path,
        required=True,
        metavar="PATH",
        help="path to the public key used to verify Dioptra image signatures",
    )
    classification = commands.add_parser(
        "classify",
        parents=[common_options, signing_options],
        help="check numbered builds of one version",
    )
    classification.add_argument("version")
    classification.add_argument(
        "--build", type=int, help="verify only this build number"
    )
    resolve = commands.add_parser(
        "resolve", parents=[common_options], help="resolve an image index to its digest"
    )
    labels = commands.add_parser(
        "labels", parents=[common_options], help="read release labels for each platform"
    )
    verification = commands.add_parser(
        "verify",
        parents=[common_options, signing_options],
        help="verify the signature on a tag or digest",
    )
    for subcommand in (resolve, labels, verification):
        subcommand.add_argument("service", choices=SERVICES)
        subcommand.add_argument("reference", help="image tag or sha256 digest")
    tagging = commands.add_parser(
        "tag",
        parents=[common_options, signing_options],
        help="apply a tag to a signed index digest",
    )
    tagging.add_argument("service", choices=SERVICES)
    tagging.add_argument("digest", help="source index digest")
    tagging.add_argument("tag", help="destination tag in the same repository")
    tagging.add_argument(
        "--dry-run", action="store_true", help="check the source and preview the write"
    )
    tagging.add_argument(
        "--keep-existing",
        action="store_true",
        help="keep an existing non-numbered tag on a different digest",
    )
    args = parser.parse_args(argv)
    if getattr(args, "version", None) is not None and not re.fullmatch(
        VERSION, args.version
    ):
        parser.error("expected a package version of the form X.Y.Z or X.Y.ZdevN")
    if getattr(args, "build", None) is not None and args.build < 1:
        parser.error("build numbers start at 1")
    if hasattr(args, "reference") and not (
        TAG.fullmatch(args.reference) or DIGEST.fullmatch(args.reference)
    ):
        parser.error("expected a tag or sha256 digest")
    if args.command == "tag" and not (
        DIGEST.fullmatch(args.digest) and TAG.fullmatch(args.tag)
    ):
        parser.error("tag requires a source sha256 digest and a valid destination tag")
    return args


def check_requirements(args: argparse.Namespace) -> None:
    """Check the local requirements for the selected registry command.

    Args:
        args: Parsed command arguments, including the public key path for
            commands that verify signatures.

    Raises:
        RegistryError: A required executable is missing from PATH or the
            supplied key path does not identify a file.
    """
    if args.command not in {"verify", "classify", "tag"}:
        return
    tools = ["cosign"]
    if args.command == "tag" and not args.dry_run:
        tools.append("crane")
    for executable in tools:
        if shutil.which(executable) is None:
            raise RegistryError(f"{args.command} requires {executable} on PATH")
    if not args.public_key.is_file():
        raise RegistryError(f"Expected a public key file at {args.public_key}")


def run(args: argparse.Namespace, client: httpx.Client) -> dict[str, Any]:
    """Run one registry operation with a shared HTTP client.

    Args:
        args: Parsed arguments for the command.
        client: Open HTTP client for registry reads. The caller closes it.

    Returns:
        The selected command's result as a JSON-compatible dictionary.

    Raises:
        SignatureError: Standalone verification or tagging cannot verify the image.
        RegistryError: The registry response is invalid, a tag conflicts with
            an existing build, or Cosign or crane reports an operational error.
        httpx.HTTPError: A registry request fails.
        OSError: A required executable cannot be started.
        subprocess.TimeoutExpired: An external command exceeds its timeout.
        KeyError: A required field is missing from the image data.
    """
    repositories = {
        service: Repository(client, args.owner, service) for service in SERVICES
    }
    if args.command == "list-tags":
        return list_tags(repositories, args.version)
    if args.command == "classify":
        return classify(repositories, args.version, args.build, args.public_key)
    repository = repositories[args.service]
    if args.command == "tag":
        return tag_image(
            repository,
            args.digest,
            args.tag,
            args.dry_run,
            args.public_key,
            keep_existing=args.keep_existing,
        )
    if args.command == "labels":
        return repository.labels(args.reference)
    digest, _ = repository.index(args.reference)
    if args.command == "verify":
        verify(repository, args.reference, digest, args.public_key)
    return {
        "service_image": repository.image,
        "reference": args.reference,
        "digest": digest,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Run the registry CLI and write its result or diagnostic.

    Args:
        argv: Arguments after the script name, or ``None`` to use the process
            command line.

    Returns:
        Zero after writing the result to standard output, or one after
        reporting an operational error on standard error.

    Raises:
        SystemExit: Argument parsing prints help or reports invalid usage.
    """
    args = arguments(argv)
    try:
        check_requirements(args)
        with httpx.Client(follow_redirects=True, timeout=30) as client:
            result = run(args, client)
    except subprocess.TimeoutExpired as error:
        # The subprocess arguments can contain an anonymous pull token.
        message = f"{error.cmd[0]} timed out"
    except httpx.HTTPStatusError as error:
        # Blob redirects can contain signed query parameters. Report only the path.
        message = f"HTTP {error.response.status_code} reading {error.request.url.path}"
    except httpx.RequestError as error:
        message = f"{type(error).__name__} reading {error.request.url.host}{error.request.url.path}"
    except (RegistryError, OSError, ValueError, KeyError, TypeError) as error:
        message = str(error)
    else:
        print(json.dumps(result))
        return 0
    print(json.dumps({"error": message}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
