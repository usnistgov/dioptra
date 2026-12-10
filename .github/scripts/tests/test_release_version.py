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
"""Exercise release and maintenance decisions against temporary Git repositories."""

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
STABLE_PROJECT = b'[project]\nversion = "1.2.4"\n'


def run_git(repo: Path, *arguments: str) -> None:
    """Run a Git command with isolated commit and tag settings in a test repository.

    Args:
        repo: Directory in which to run Git.
        *arguments: Git subcommand and its arguments.

    Raises:
        subprocess.CalledProcessError: Git returned an unsuccessful status.
    """
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Release Test",
            "-c",
            "user.email=release-test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *arguments,
        ],
        cwd=repo,
        capture_output=True,
        check=True,
    )


@pytest.fixture
def release_script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the script from its file path.

    Args:
        monkeypatch: Fixture that scopes the script import path to the test.

    Returns:
        Loaded release version module.
    """
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "release_version", SCRIPTS / "release_version.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create a repository with a committed project file and no tags.

    Args:
        tmp_path: Temporary directory allocated to the test.

    Returns:
        The repository root.

    Raises:
        subprocess.CalledProcessError: Git could not initialize or commit the fixture.
    """
    run_git(tmp_path, "init", "--quiet", "--template=")
    (tmp_path / "pyproject.toml").write_bytes(STABLE_PROJECT)
    run_git(tmp_path, "add", "pyproject.toml")
    run_git(tmp_path, "commit", "--quiet", "-m", "Add project version")
    return tmp_path


@pytest.mark.parametrize(
    ("branch", "version", "decision", "channel"),
    [
        ("main", "1.2.5", "release", "stable"),
        ("main", "1.2.4", "none", "stable"),
        ("main", "1.2.3", "fail", "stable"),
        ("main", "1.3.0dev2", "fail", "development"),
        ("main", "1.2.4.post1", "fail", "stable"),
        ("dev", "1.3.0dev2", "release", "development"),
        ("dev", "1.3.0dev1", "none", "development"),
        ("dev", "1.3.0dev0", "fail", "development"),
        ("dev", "1.3.0", "fail", "stable"),
        ("dev", "1.3.0rc1", "fail", "development"),
        ("feature", "1.4.0dev0", "fail", "development"),
    ],
)
def test_release_branch_rules(
    release_script: ModuleType,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    branch: str,
    version: str,
    decision: str,
    channel: str,
) -> None:
    """Apply branch rules using the relevant tag and keep raw spellings in JSON.

    A later development tag cannot prevent a stable patch release on main. The
    same tags provide the all-version comparison for dev, and the GitHub Release
    asset tag must be ignored by both branches.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository to use for the comparison.
        capsys: Fixture for the command's JSON and diagnostics.
        branch: Branch whose rules are exercised.
        version: Project version to compare with local tags.
        decision: Expected outcome for the branch and version.
        channel: Expected channel for the project version.
    """
    for tag in ("1.2.4", "1.3.0dev1", "release-indexes"):
        run_git(repo, "tag", tag)
    (repo / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')

    exit_status = release_script.main(
        ["--repo", str(repo), "release", "--branch", branch]
    )

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert exit_status == int(decision == "fail")
    assert captured.err == ""
    assert report.pop("reason")
    assert report == {
        "decision": decision,
        "version": version,
        "channel": channel,
        "highest_stable_tag": "1.2.4",
        "highest_tag": "1.3.0dev1",
    }


def test_release_orders_development_counters(
    release_script: ModuleType, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Use numeric version ordering while returning the exact tag spelling.

    A two-digit development counter takes precedence over a one-digit counter.
    Keeping the raw name lets callers use it as the Git or registry reference.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository to tag and assess.
        capsys: Fixture for the command's JSON.
    """
    for tag in ("1.3.0dev9", "1.3.0dev10"):
        run_git(repo, "tag", tag)
    (repo / "pyproject.toml").write_text('[project]\nversion = "1.3.0dev10"\n')

    assert release_script.main(["--repo", str(repo), "release", "--branch", "dev"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["decision"] == "none"
    assert report["highest_tag"] == "1.3.0dev10"
    assert report["highest_stable_tag"] is None


@pytest.mark.parametrize(
    ("branch", "version"), [("main", "1.2.4"), ("dev", "1.3.0dev0")]
)
def test_release_without_version_tags(
    release_script: ModuleType,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    branch: str,
    version: str,
) -> None:
    """Allow an initial version publication when no applicable tag exists.

    A non-version tag leaves both comparison fields null. Each branch can
    publish its first version without a prior release to compare against.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository with no version tags.
        capsys: Fixture for the command's JSON.
        branch: Branch whose rules are exercised.
        version: Valid first version for the branch.
    """
    run_git(repo, "tag", "release-indexes")
    (repo / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')

    assert (
        release_script.main(["--repo", str(repo), "release", "--branch", branch]) == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["decision"] == "release"
    assert report["highest_stable_tag"] is None
    assert report["highest_tag"] is None


@pytest.mark.parametrize(
    ("contents", "version", "stable_tag", "decision"),
    [
        (STABLE_PROJECT, "1.2.4", "1.2.4", "build"),
        (b'[project]\nversion = "1.2.5"\n', "1.2.5", "1.2.4", "skip"),
        (STABLE_PROJECT.replace(b"\n", b"\r\n"), "1.2.4", "1.2.4", "fail"),
        (b'[project]\nversion = "1.2.3"\n', "1.2.3", "1.2.4", "fail"),
        (STABLE_PROJECT, "1.2.4", None, "fail"),
    ],
)
def test_maintenance_rules(
    release_script: ModuleType,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    contents: bytes,
    version: str,
    stable_tag: str | None,
    decision: str,
) -> None:
    """Build only when main's project file matches its stable release tag.

    A newer version is pending publication. Older or missing stable releases
    cannot be used, and even a line-ending change invalidates the file match.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository with the baseline project file committed.
        capsys: Fixture for the command's JSON and diagnostics.
        contents: Complete project file to use as main's working copy.
        version: Expected project version in the report.
        stable_tag: Stable tag to create, if the scenario uses one.
        decision: Expected maintenance decision.
    """
    if stable_tag is not None:
        run_git(repo, "tag", "-a", stable_tag, "-m", "Stable release")
    run_git(repo, "tag", "1.3.0dev1")
    (repo / "pyproject.toml").write_bytes(contents)

    exit_status = release_script.main(["--repo", str(repo), "maintenance"])

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert exit_status == int(decision == "fail")
    assert captured.err == ""
    assert report.pop("reason")
    assert report == {
        "decision": decision,
        "version": version,
        "tag": stable_tag,
    }


@pytest.mark.parametrize(
    ("contents", "diagnostic"),
    [
        (None, "pyproject.toml"),
        (b"[project", "Invalid pyproject.toml"),
        (b"[project]\nversion = 1\n", "version must be a string"),
        (b'[project]\nversion = "unknown"\n', "unknown"),
    ],
)
def test_invalid_project_has_no_decision(
    release_script: ModuleType,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    contents: bytes | None,
    diagnostic: str,
) -> None:
    """Report missing or invalid project data without emitting a decision.

    A caller must be able to distinguish an unreadable candidate version from
    a decision to reject a known version.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository supplying the project file path.
        capsys: Fixture for the command's JSON and diagnostics.
        contents: File bytes, or None to remove the file.
        diagnostic: Text that identifies the unusable input.
    """
    pyproject = repo / "pyproject.toml"
    if contents is None:
        pyproject.unlink()
    else:
        pyproject.write_bytes(contents)

    assert (
        release_script.main(["--repo", str(repo), "release", "--branch", "main"]) == 2
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert diagnostic in captured.err


def test_shallow_checkout_has_no_decision(
    release_script: ModuleType, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject a shallow clone before trusting its local tag inventory.

    Missing history could hide a tag that changes the release decision.

    Args:
        release_script: Loaded release version script.
        repo: Temporary source repository for a shallow clone.
        capsys: Fixture for the command's JSON and diagnostics.
    """
    shallow = repo / "shallow"
    run_git(repo, "clone", "--quiet", "--depth=1", repo.as_uri(), str(shallow))

    assert (
        release_script.main(["--repo", str(shallow), "release", "--branch", "main"])
        == 2
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "shallow" in captured.err


@pytest.mark.parametrize(
    "arguments", [("release", "--branch", "main"), ("maintenance",)]
)
def test_missing_git_has_no_decision(
    release_script: ModuleType,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: tuple[str, ...],
) -> None:
    """Identify unavailable Git without giving the caller a fictitious decision.

    An unavailable executable prevents checking the local tags and must be
    distinguishable from an evaluated fail decision.

    Args:
        release_script: Loaded release version script.
        repo: Temporary repository with a valid project file.
        capsys: Fixture for the command's JSON and diagnostics.
        monkeypatch: Fixture that excludes Git from PATH for this command.
        arguments: Subcommand and its required options.
    """
    monkeypatch.setenv("PATH", str(repo / "no-executables"))

    assert release_script.main(["--repo", str(repo), *arguments]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "release_version.py: Required executable missing from PATH: git\n"
    )
