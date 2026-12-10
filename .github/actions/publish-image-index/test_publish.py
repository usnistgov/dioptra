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
"""Exercise image publication with local substitutes for Buildx and registry.py."""

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

IMAGE = "ghcr.io/example-owner/dioptra/restapi"
AMD64 = "sha256:" + "a" * 64
ARM64 = "sha256:" + "b" * 64
PREVIEW = b'{\n  "schemaVersion": 2,\n  "manifests": []\n}'
PREVIEW_DIGEST = f"sha256:{hashlib.sha256(PREVIEW).hexdigest()}"
TAGGED_DIGEST = "sha256:" + "c" * 64


@pytest.fixture
def publisher() -> ModuleType:
    """Load the action script by path.

    Returns:
        Module containing the publication CLI.
    """
    spec = importlib.util.spec_from_file_location(
        "publish_image_index", Path(__file__).with_name("publish.py")
    )
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


class Buildx:
    """Substitute for Buildx that records previews and writes supplied metadata.

    Attributes:
        calls: Commands in invocation order.
        push_results: Digests to report for successive pushes, with None for failure.
        push_count: Number of push attempts.
        waits: Retry delays requested by the publisher.
    """

    def __init__(self) -> None:
        """Initialize the substitute with a successful publication result."""
        self.calls: list[list[str]] = []
        self.push_results: list[str | None] = [PREVIEW_DIGEST]
        self.push_count = 0
        self.waits: list[int] = []

    def run(
        self, argv: list[str], *, capture_output: bool, timeout: int
    ) -> subprocess.CompletedProcess[bytes]:
        """Simulate the preview or a publication reported by Buildx.

        Args:
            argv: Buildx command and arguments.
            capture_output: Whether the caller captures the result.
            timeout: Maximum seconds the caller waits.

        Returns:
            Preview bytes with the CLI newline, or the push command status.
        """
        assert argv[:4] == ["docker", "buildx", "imagetools", "create"]
        self.calls.append(argv)
        if "--dry-run" in argv:
            return subprocess.CompletedProcess(argv, 0, PREVIEW + b"\n", b"")
        digest = self.push_results[self.push_count]
        self.push_count += 1
        if digest is None:
            return subprocess.CompletedProcess(
                argv, 1, b"", b"temporary registry failure"
            )
        metadata = Path(argv[argv.index("--metadata-file") + 1])
        metadata.write_text(
            json.dumps({"containerimage.descriptor": {"digest": digest}})
        )
        return subprocess.CompletedProcess(argv, 0, b"", b"")


@pytest.fixture
def buildx(publisher: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Buildx:
    """Replace Buildx and the retry waits for a publication test.

    Args:
        publisher: Script under test.
        monkeypatch: Fixture for temporary tool substitutions.

    Returns:
        The Buildx substitute.
    """
    tool = Buildx()
    monkeypatch.setattr(publisher.shutil, "which", lambda name: f"/tools/{name}")
    monkeypatch.setattr(publisher.subprocess, "run", tool.run)
    monkeypatch.setattr(publisher.time, "sleep", tool.waits.append)
    return tool


@pytest.fixture
def platform_digests(tmp_path: Path) -> Path:
    """Create one exported digest for each of two platforms.

    Args:
        tmp_path: Test directory for exported digests and CLI outputs.

    Returns:
        Directory of platform digest files.
    """
    directory = tmp_path / "platform digests"
    directory.mkdir()
    (directory / "linux-arm64").write_text(ARM64 + "\n")
    (directory / "linux-amd64").write_text(AMD64 + "\n")
    return directory


def push_args(directory: Path, *options: str) -> list[str]:
    """Create CLI arguments using a mixed-case GitHub owner.

    Args:
        directory: Directory of platform digest files.
        *options: Additional CLI options for the scenario.

    Returns:
        Arguments to pass to the publication CLI after the script name.
    """
    return [
        "push",
        "--owner",
        "Example-Owner",
        "--service",
        "restapi",
        "--platform-digests",
        str(directory),
        "--digest-file",
        str(directory.parent / "index.json"),
        *options,
    ]


def test_untagged_push(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the preview hash as the destination and report the published digest.

    Args:
        publisher: Script under test.
        buildx: Substitute recording Buildx invocations.
        platform_digests: Platform digest files created in reverse filename order.
        monkeypatch: Fixture for the workflow output path.
    """
    output = platform_digests.parent / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert publisher.main(push_args(platform_digests)) == 0

    preview, push = buildx.calls
    assert preview[4:] == ["--dry-run", f"{IMAGE}@{AMD64}", f"{IMAGE}@{ARM64}"]
    assert push[push.index("--tag") + 1] == f"{IMAGE}@{PREVIEW_DIGEST}"
    assert push[-2:] == preview[-2:]
    assert output.read_text().splitlines() == [
        f"digest={PREVIEW_DIGEST}",
        f"ref={IMAGE}@{PREVIEW_DIGEST}",
    ]
    assert json.loads((output.parent / "index.json").read_text()) == {
        "restapi": PREVIEW_DIGEST
    }


def test_untagged_digest_mismatch(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fail an untagged publication if Buildx reports a digest other than the preview.

    Args:
        publisher: Script under test.
        buildx: Substitute returning the same wrong digest on all three attempts.
        platform_digests: Source digests for the index.
        capsys: Fixture for the final diagnostic.
    """
    buildx.push_results = [TAGGED_DIGEST] * 3

    assert publisher.main(push_args(platform_digests)) == 1
    assert buildx.push_count == 3
    assert "expected preview digest" in capsys.readouterr().err
    assert not (platform_digests.parent / "index.json").exists()


def test_tagged_push(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Apply each tag and report the digest Buildx returns for the tagged index.

    Args:
        publisher: Script under test.
        buildx: Substitute reporting a published digest distinct from the preview.
        platform_digests: Source digests for the index.
        capsys: Fixture for the reported publication.
    """
    buildx.push_results = [TAGGED_DIGEST]
    assert publisher.main(push_args(platform_digests, "--tags", "main\n\npr-37\n")) == 0

    push = buildx.calls[1]
    assert [push[i + 1] for i, arg in enumerate(push) if arg == "--tag"] == [
        f"{IMAGE}:main",
        f"{IMAGE}:pr-37",
    ]
    assert json.loads(capsys.readouterr().out) == {
        "digest": TAGGED_DIGEST,
        "ref": f"{IMAGE}@{TAGGED_DIGEST}",
    }


@pytest.mark.parametrize(
    ("tags", "error"),
    [("bad/tag", "Invalid image tag"), ("f" * 40, "sha-tag"), ("a" * 64, "sha-tag")],
)
def test_invalid_tags(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
    tags: str,
    error: str,
) -> None:
    """Reject invalid tags and prevent commit SHAs from using the movable tag path.

    Args:
        publisher: Script under test.
        buildx: Substitute that should see no registry operation.
        platform_digests: Valid source digests.
        capsys: Fixture for the validation diagnostic.
        tags: Disallowed tag value.
        error: Expected diagnostic fragment.
    """
    assert publisher.main(push_args(platform_digests, "--tags", tags)) == 1
    assert error in capsys.readouterr().err
    assert not buildx.calls


@pytest.mark.parametrize("empty", [True, False])
def test_invalid_platform_files(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
    empty: bool,
) -> None:
    """Reject missing platform evidence or a file that lacks a valid digest.

    Args:
        publisher: Script under test.
        buildx: Substitute that should see no registry operation.
        platform_digests: Directory to replace with invalid input.
        capsys: Fixture for the validation diagnostic.
        empty: Whether to remove the files or replace one digest with invalid content.
    """
    if empty:
        for file in platform_digests.iterdir():
            file.unlink()
    else:
        (platform_digests / "linux-arm64").write_text("invalid")
    assert publisher.main(push_args(platform_digests)) == 1
    assert (
        "No platform digests" if empty else "SHA-256 platform digest"
    ) in capsys.readouterr().err
    assert not buildx.calls


@pytest.mark.parametrize("last_result", [PREVIEW_DIGEST, None])
def test_publication_retries(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
    last_result: str | None,
) -> None:
    """Retry a temporary publication failure and report the third attempt's result.

    Args:
        publisher: Script under test.
        buildx: Substitute failing the first two pushes.
        platform_digests: Source digests for the index.
        capsys: Fixture for the publication diagnostic.
        last_result: Digest from the third push, or None for another failure.
    """
    buildx.push_results = [None, None, last_result]
    assert publisher.main(push_args(platform_digests)) == (0 if last_result else 1)
    assert buildx.push_count == 3
    assert buildx.waits == [2, 4]
    if last_result is None:
        assert "temporary registry failure" in capsys.readouterr().err
        assert not (platform_digests.parent / "index.json").exists()


def test_dry_run(
    publisher: ModuleType,
    buildx: Buildx,
    platform_digests: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report the planned operation and preview digest without publishing an index.

    Args:
        publisher: Script under test.
        buildx: Substitute recording the preview and any unexpected push.
        platform_digests: Source digests for the index.
        capsys: Fixture for the preview report.
    """
    assert publisher.main(push_args(platform_digests, "--dry-run")) == 0
    assert buildx.push_count == 0
    assert "--dry-run" in buildx.calls[0]
    report = capsys.readouterr().out
    assert f"--tag {IMAGE}@{PREVIEW_DIGEST}" in report
    assert json.loads(report.splitlines()[-1])["digest"] == PREVIEW_DIGEST
    assert not (platform_digests.parent / "index.json").exists()


@pytest.mark.parametrize("sha_length", [40, 64])
def test_tag_commit_retries(
    publisher: ModuleType,
    buildx: Buildx,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sha_length: int,
) -> None:
    """Use the registry CLI's keep-existing path for full SHA tags after a retry.

    Args:
        publisher: Script under test.
        buildx: Substitute supplying tool lookup and retry waits.
        tmp_path: Directory for the CLI and key paths.
        monkeypatch: Fixture for substituting the registry result.
        capsys: Fixture for the tag action reported by the CLI.
        sha_length: Length of the full commit identifier.
    """
    registry_script = tmp_path / "registry.py"
    public_key = tmp_path / "trusted key.pem"
    registry_script.touch()
    public_key.touch()
    sha_tag = "7" * sha_length
    calls = []

    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        """Return a temporary failure and then a successful keep-existing result.

        Args:
            argv: Registry invocation whose arguments are captured.
            **options: Subprocess execution options.

        Returns:
            Result of the simulated attempt.
        """
        calls.append(argv)
        if len(calls) == 1:
            return subprocess.CompletedProcess(argv, 1, b"", b"timed out")
        return subprocess.CompletedProcess(argv, 0, b'{"action":"kept"}', b"")

    monkeypatch.setattr(publisher.subprocess, "run", run)
    assert (
        publisher.main(
            [
                "tag-commit",
                "--owner",
                "example-owner",
                "--service",
                "restapi",
                "--registry-script",
                str(registry_script),
                "--public-key",
                str(public_key),
                "--sha-tag",
                sha_tag,
                "--digest",
                PREVIEW_DIGEST,
                "--dry-run",
            ]
        )
        == 0
    )
    command = [
        "uv",
        "run",
        "--script",
        str(registry_script),
        "tag",
        "restapi",
        PREVIEW_DIGEST,
        sha_tag,
        "--keep-existing",
        "--owner",
        "example-owner",
        "--public-key",
        str(public_key),
        "--dry-run",
    ]
    assert calls == [command, command]
    assert buildx.waits == [2]
    assert capsys.readouterr().out.strip().endswith("kept")
