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
"""Verify original release image digests and import them as the first numbered build."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from lib.constants import DIGEST, VERSION

RegistryCommand = Callable[..., dict[str, Any]]


def read_digests(pairs: list[tuple[str, Any]]) -> dict[str, str]:
    """Decode a JSON service map without silently replacing duplicate entries.

    Args:
        pairs: Name and value pairs from the dispatch input.

    Returns:
        The expected image index digest for each supplied service.

    Raises:
        ValueError: A service is repeated or its digest is malformed.
    """
    digests = {}
    for service, digest in pairs:
        if service in digests:
            raise ValueError(f"Duplicate service in digests: {service!r}")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError(f"Expected a full sha256 index digest for {service!r}")
        digests[service] = digest
    return digests


def release_revision(version: str) -> str:
    """Resolve the exact local Git tag, peeling annotated tags to their commit.

    Args:
        version: Validated stable or development package version.

    Returns:
        Full source commit from the release tag.

    Raises:
        ValueError: The release tag is missing or does not identify a commit.
        OSError: Git cannot be started.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{version}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ValueError(f"Cannot resolve Git tag {version} to a commit")
    return result.stdout.strip()


def run_registry(
    script: Path, owner: str, command: str, *arguments: str
) -> dict[str, Any]:
    """Run the registry CLI and read its JSON report.

    Args:
        script: Registry script selected by the caller.
        owner: GitHub login that owns the image repositories.
        command: Registry subcommand.
        *arguments: Arguments to pass to the registry subcommand.

    Returns:
        The command's JSON object.

    Raises:
        ValueError: The command fails or does not return a JSON object.
        OSError: The process cannot start.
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


def check_inventory(
    registry: RegistryCommand, version: str, digests: dict[str, str]
) -> None:
    """Require release evidence for every service and an unused build number.

    Args:
        registry: Registry CLI bound to the trusted script.
        version: Version whose numbered tags are listed.
        digests: Expected index digests supplied by the operator.

    Raises:
        ValueError: The input services differ from the registry inventory or
            a numbered tag already exists on any service.
    """
    tags = registry("list-tags", "--version", version)["tags"]
    if not isinstance(tags, dict) or not tags:
        raise ValueError("The registry returned no service inventory")
    if tags.keys() != digests.keys():
        raise ValueError(
            f"Supply exactly one digest for each service: {', '.join(sorted(tags))}"
        )
    for service, numbered in tags.items():
        if not isinstance(numbered, list):
            raise ValueError(f"Expected a list of numbered tags for {service}")
        if numbered:
            raise ValueError(
                f"{service} already has numbered tags for {version}: {', '.join(numbered)}"
            )


def verify_source(
    registry: RegistryCommand,
    service: str,
    version: str,
    digest: str,
    revision: str,
    public_key: str,
) -> None:
    """Verify one original release index through both references and on every platform.

    Args:
        registry: Registry CLI bound to the trusted script.
        service: Service repository name.
        version: Exact release tag in the repository.
        digest: Expected image index digest for this version.
        revision: Source commit identified by the Git release tag.
        public_key: Caller-selected key for Cosign verification.

    Raises:
        ValueError: A signature, digest or platform revision does not match.
    """
    for reference, separator in ((version, ":"), (digest, "@")):
        report = registry("verify", service, reference, "--public-key", public_key)
        if report["digest"] != digest:
            raise ValueError(
                f"{service}{separator}{reference} resolved to {report['digest']}, expected {digest}"
            )
        print(f"Verified signature through {service}{separator}{reference}")

    labels = registry("labels", service, digest)
    if labels["digest"] != digest or not labels["platforms"]:
        raise ValueError(f"{service}: expected platform labels from {digest}")
    for entry in labels["platforms"]:
        actual = entry["labels"]["org.opencontainers.image.revision"]
        if actual != revision:
            raise ValueError(
                f"{service} {entry['platform']}: revision {actual}, expected {revision}"
            )
    print(f"{service}: all platform revisions match {revision}")


def verify_imported_build(
    registry: RegistryCommand, version: str, digests: dict[str, str], public_key: str
) -> None:
    """Verify the signed set through its numbered tags after the last write.

    Args:
        registry: Registry CLI bound to the trusted script.
        version: Imported package version.
        digests: Expected index digest for each service.
        public_key: Public key for numbered-tag verification.

    Raises:
        ValueError: The build is incomplete or a digest differs from the supplied value.
    """
    report = registry("classify", version, "--build", "1", "--public-key", public_key)
    (build,) = report["builds"]
    tag = f"{version}-build1"
    if build["tag"] != tag or not build["complete"]:
        raise ValueError(
            f"Could not verify {tag}: missing services {build['missing']}, "
            f"signature failures {build['signature_failures']}"
        )
    for service, expected in digests.items():
        actual = build["digests"].get(service)
        if actual != expected:
            raise ValueError(
                f"{service}:{tag} resolved to {actual}, expected {expected}"
            )
    print(f"Verified completed build {tag} against all supplied digests.")


def import_build(
    registry: RegistryCommand,
    version: str,
    digests: dict[str, str],
    revision: str,
    public_key: str,
    apply: bool,
) -> None:
    """Check the entire release before the first write and verify each new tag.

    Args:
        registry: Registry CLI bound to the trusted script.
        version: Package version to import.
        digests: Complete map of service names to expected image index digests.
        revision: Commit of the Git release tag.
        public_key: Public key for source and numbered-tag verification.
        apply: Whether to write the tags after all source checks pass.

    Raises:
        ValueError: A precondition fails, a tag cannot be written or the
            registry does not confirm its digest and signature.
    """
    tag = f"{version}-build1"
    check_inventory(registry, version, digests)
    for service, digest in digests.items():
        verify_source(registry, service, version, digest, revision, public_key)

    # Signature checks take time. Check the whole inventory again before writing.
    check_inventory(registry, version, digests)
    print(f"No numbered tags exist for {version}.")
    if not apply:
        for service, digest in digests.items():
            print(f"Would tag {service}:{tag} at {digest}")
        return

    for service, digest in digests.items():
        print(f"Tagging {service}:{tag} at {digest}", flush=True)
        try:
            result = registry("tag", service, digest, tag, "--public-key", public_key)
            if result["digest"] != digest or result["action"] != "tagged":
                raise ValueError(
                    f"Expected a newly verified tag at {digest}, got {result}"
                )
        except (ValueError, KeyError, OSError) as error:
            raise ValueError(
                f"Stopped at {service}:{tag}. Some numbered tags may already exist. {error}"
            ) from error
        print(f"Verified {service}:{tag} at {digest}")

    verify_imported_build(registry, version, digests, public_key)


def main(argv: Sequence[str] | None = None) -> int:
    """Run a historical import from a checkout containing the release Git tag.

    Args:
        argv: Arguments after the script name, or None for the command line.

    Returns:
        Zero on success or one after reporting an import failure.

    Raises:
        SystemExit: The caller requests help or supplies invalid command options.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry-script", required=True, type=Path, help="registry CLI path"
    )
    parser.add_argument(
        "--public-key",
        required=True,
        type=Path,
        help="trusted Dioptra verification key",
    )
    parser.add_argument(
        "--owner", required=True, help="GitHub owner of the image repositories"
    )
    parser.add_argument("--version", required=True, help="exact package version")
    parser.add_argument(
        "--digests",
        required=True,
        help="JSON object of expected image index digests by service",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the tags after verification (default: preview)",
    )
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(VERSION, args.version):
            raise ValueError(
                "Expected an exact package version of the form X.Y.Z or X.Y.ZdevN"
            )
        digests = json.loads(args.digests, object_pairs_hook=read_digests)
        if not isinstance(digests, dict) or not digests:
            raise ValueError(
                "Expected a JSON object mapping service names to index digests"
            )
        tools = ["git", "uv", "cosign"]
        if args.apply:
            tools.append("crane")
        for tool in tools:
            if shutil.which(tool) is None:
                raise ValueError(f"Required executable missing from PATH: {tool}")
        for path in (args.registry_script, args.public_key):
            if not path.is_file() or not os.access(path, os.R_OK):
                raise ValueError(f"Expected a readable file at {path}")
        revision = release_revision(args.version)
        print(f"Git tag {args.version} identifies commit {revision}")
        registry = partial(run_registry, args.registry_script, args.owner)
        import_build(
            registry, args.version, digests, revision, str(args.public_key), args.apply
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Historical import failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
