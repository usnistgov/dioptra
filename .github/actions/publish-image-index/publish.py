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
"""Publish a Dioptra service index and preserve existing commit SHA tags."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA_TAG = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
SERVICE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
BUILDX = ("docker", "buildx", "imagetools", "create")


def run_command(command: Sequence[str], timeout: int) -> bytes:
    """Run an external tool and preserve its failure diagnostic.

    Args:
        command: Executable and individual arguments.
        timeout: Maximum elapsed seconds for the command.

    Returns:
        Standard output as bytes, so the preview can be hashed exactly.

    Raises:
        OSError: The executable cannot be started.
        ValueError: The command fails or exceeds its timeout.
    """
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{command[0]} timed out after {timeout} seconds") from error
    if result.returncode:
        diagnostic = result.stderr.decode(errors="replace").strip()
        raise ValueError(
            f"{command[0]} exited with status {result.returncode}: {diagnostic}"
        )
    return result.stdout


def retry(operation: Callable[[], str]) -> str:
    """Run a publication operation up to three times, with increasing waits.

    Args:
        operation: One complete attempt, including validation of its result.

    Returns:
        The digest or registry action from the successful attempt.

    Raises:
        OSError: The third attempt could not run or read its result.
        ValueError: The third attempt failed or returned invalid data.
    """
    for delay in (2, 4):
        try:
            return operation()
        except (OSError, ValueError) as error:
            print(f"{error}. Retrying in {delay} seconds.", file=sys.stderr)
            time.sleep(delay)
    return operation()


def platform_sources(image: str, directory: Path) -> list[str]:
    """Read exported platform digests in filename order.

    Args:
        image: Fully qualified service repository.
        directory: Directory containing one digest file per built platform.

    Returns:
        Image references qualified by platform digest.

    Raises:
        OSError: The directory or a digest file cannot be read.
        ValueError: A file contains an invalid digest or the directory is empty.
    """
    sources = []
    for file in sorted(directory.iterdir()):
        digest = file.read_text(encoding="ascii").removesuffix("\n")
        if DIGEST.fullmatch(digest) is None:
            raise ValueError(f"Expected a SHA-256 platform digest in {file}")
        sources.append(f"{image}@{digest}")
    if not sources:
        raise ValueError(f"No platform digests found in {directory}")
    return sources


def tag_destinations(image: str, text: str) -> list[str]:
    """Translate movable index tags into Buildx destination arguments.

    Args:
        image: Fully qualified service repository.
        text: Newline-separated tags, with empty lines ignored.

    Returns:
        A pair of arguments for each tag, in the caller's order.

    Raises:
        ValueError: A tag is invalid or must be passed via sha-tag.
    """
    arguments: list[str] = []
    for tag in filter(None, text.split("\n")):
        if TAG.fullmatch(tag) is None:
            raise ValueError(f"Invalid image tag: {tag!r}")
        if SHA_TAG.fullmatch(tag):
            raise ValueError(f"Pass commit SHA {tag} through sha-tag, rather than tags")
        arguments.extend(("--tag", f"{image}:{tag}"))
    return arguments


def push_index(arguments: Sequence[str], expected_digest: str | None) -> str:
    """Push with Buildx and read the digest it reports for this attempt.

    Args:
        arguments: Destination options and platform digest references.
        expected_digest: Required digest for an untagged push, or None for a tagged push.

    Returns:
        Digest of the published index.

    Raises:
        OSError: Buildx or its metadata file cannot be opened.
        ValueError: Buildx fails, its metadata is invalid, or an untagged digest differs
            from the preview.
    """
    with TemporaryDirectory() as directory:
        metadata = Path(directory) / "metadata.json"
        run_command(
            [*BUILDX, "--metadata-file", str(metadata), *arguments], timeout=180
        )
        report = json.loads(metadata.read_bytes())
    descriptor = (
        report.get("containerimage.descriptor") if isinstance(report, dict) else None
    )
    digest = descriptor.get("digest") if isinstance(descriptor, dict) else None
    if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
        raise ValueError("Buildx metadata did not contain a valid index digest")
    if expected_digest is not None and digest != expected_digest:
        raise ValueError(
            f"Buildx published {digest}, expected preview digest {expected_digest}"
        )
    return digest


def publish(
    owner: str,
    service: str,
    directory: Path,
    tags: str,
    digest_file: Path,
    dry_run: bool,
) -> dict[str, str]:
    """Publish or preview a service index, returning its digest and reference.

    Args:
        owner: GitHub owner of the GHCR service repository.
        service: Service image name.
        directory: Directory containing the platform digest files.
        tags: Newline-separated list of movable tags.
        digest_file: Path to write the service-to-digest mapping after a push.
        dry_run: Compute the preview and show the planned push without publishing.

    Returns:
        A mapping containing the digest and digest-qualified reference.

    Raises:
        OSError: A command or a local input or output file cannot be opened.
        ValueError: Docker is unavailable or the inputs or Buildx results are invalid.
    """
    if shutil.which("docker") is None:
        raise ValueError("Index publication requires docker on PATH")
    if OWNER.fullmatch(owner) is None:
        raise ValueError("Expected a GitHub login for --owner")
    if SERVICE.fullmatch(service) is None:
        raise ValueError("Expected a lowercase service name for --service")

    image = f"ghcr.io/{owner.lower()}/dioptra/{service}"
    sources = platform_sources(image, directory)
    destinations = tag_destinations(image, tags)
    # Buildx prints a newline after the manifest that is absent from the pushed bytes.
    preview = run_command([*BUILDX, "--dry-run", *sources], timeout=180).removesuffix(
        b"\n"
    )
    if not isinstance(json.loads(preview), dict):
        raise ValueError("Buildx preview did not contain an index object")
    preview_digest = f"sha256:{hashlib.sha256(preview).hexdigest()}"
    expected_digest = None if destinations else preview_digest
    arguments = [*(destinations or ["--tag", f"{image}@{preview_digest}"]), *sources]
    if dry_run:
        print(
            f"Would run: {shlex.join([*BUILDX, '--metadata-file', '<path>', *arguments])}"
        )
        digest = preview_digest
    else:
        digest = retry(partial(push_index, arguments, expected_digest))
        digest_file.parent.mkdir(parents=True, exist_ok=True)
        digest_file.write_text(json.dumps({service: digest}) + "\n", encoding="utf-8")
    return {"digest": digest, "ref": f"{image}@{digest}"}


def registry_action(command: Sequence[str]) -> str:
    """Apply or preview a tag through the registry CLI and read its action.

    Args:
        command: Complete invocation of the registry tag command.

    Returns:
        The action reported by the registry command.

    Raises:
        OSError: The registry command cannot be started.
        ValueError: The command fails or returns an invalid action.
    """
    result = json.loads(run_command(command, timeout=600))
    action = result.get("action") if isinstance(result, dict) else None
    if not isinstance(action, str) or action not in {
        "kept",
        "unchanged",
        "tagged",
        "would_tag",
    }:
        raise ValueError("The registry command did not report a valid tag action")
    return action


def tag_commit(
    registry_script: Path,
    owner: str,
    service: str,
    digest: str,
    sha_tag: str,
    public_key: Path,
    dry_run: bool,
) -> str:
    """Apply a commit SHA tag when the service does not already have it.

    Args:
        registry_script: Path to the shared registry CLI.
        owner: GitHub owner of the service image repository in GHCR.
        service: Dioptra service name.
        digest: Published and signed index digest.
        sha_tag: Full commit SHA in lowercase hexadecimal.
        public_key: File containing the trusted verification key.
        dry_run: Verify and preview the tag operation.

    Returns:
        The registry command's tag action.

    Raises:
        OSError: The registry command cannot be started.
        ValueError: uv is missing, inputs are invalid, or the registry operation fails.
    """
    if shutil.which("uv") is None:
        raise ValueError("Commit SHA tagging requires uv on PATH")
    if SHA_TAG.fullmatch(sha_tag) is None:
        raise ValueError(
            "--sha-tag must be a full 40- or 64-character lowercase commit SHA"
        )
    if DIGEST.fullmatch(digest) is None:
        raise ValueError("--digest must be a SHA-256 image index digest")
    for name, path in (
        ("registry script", registry_script),
        ("public key", public_key),
    ):
        if not path.is_file():
            raise ValueError(f"Expected a {name} file at {path}")
    command = [
        "uv",
        "run",
        "--script",
        str(registry_script),
        "tag",
        service,
        digest,
        sha_tag,
        "--keep-existing",
        "--owner",
        owner,
        "--public-key",
        str(public_key),
    ]
    if dry_run:
        command.append("--dry-run")
    return retry(partial(registry_action, command))


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the options for publishing or applying a commit tag.

    Args:
        argv: Arguments after the script name, or None for the process command line.

    Returns:
        Parsed option values for the selected subcommand.

    Raises:
        SystemExit: An argument is missing or invalid, or help was requested.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--owner", required=True, help="GitHub owner of the service repository"
    )
    shared.add_argument("--service", required=True, help="Dioptra service name")
    shared.add_argument(
        "--dry-run",
        choices=("true", "false"),
        nargs="?",
        const="true",
        default="false",
        help="verify and preview without publishing",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    push = commands.add_parser("push", parents=[shared], help="publish an image index")
    push.add_argument("--platform-digests", type=Path, required=True, metavar="DIR")
    push.add_argument("--tags", default="", help="newline-separated movable tags")
    push.add_argument("--digest-file", type=Path, required=True, metavar="PATH")
    tag = commands.add_parser(
        "tag-commit", parents=[shared], help="apply a SHA tag if absent"
    )
    tag.add_argument("--registry-script", type=Path, required=True, metavar="PATH")
    tag.add_argument("--digest", required=True)
    tag.add_argument("--sha-tag", required=True)
    tag.add_argument("--public-key", type=Path, required=True, metavar="PATH")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run publication or commit tagging and report the result.

    Args:
        argv: Arguments after the script name, or None for the process command line.

    Returns:
        Zero on success or one on an operational error.

    Raises:
        SystemExit: Argument parsing rejected the input or printed help.
    """
    args = arguments(argv)
    dry_run = args.dry_run == "true"
    try:
        if args.command == "tag-commit":
            action = tag_commit(
                args.registry_script,
                args.owner,
                args.service,
                args.digest,
                args.sha_tag,
                args.public_key,
                dry_run,
            )
            print(f"{args.service}:{args.sha_tag} {action}")
        else:
            result = publish(
                args.owner,
                args.service,
                args.platform_digests,
                args.tags,
                args.digest_file,
                dry_run,
            )
            if output := os.getenv("GITHUB_OUTPUT"):
                with Path(output).open("a", encoding="utf-8") as stream:
                    for name, value in result.items():
                        print(f"{name}={value}", file=stream)
            print(json.dumps(result))
    except (OSError, ValueError) as error:
        print(f"Image index {args.command} failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
