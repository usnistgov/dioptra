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
"""Exercise release asset replacement and the publishing workflow with local substitutes."""

import hashlib
import importlib.util
import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
WORKFLOW = SCRIPTS.parent / "workflows" / "publish-release-indexes.yml"
RELEASES_API = "repos/example/dioptra/releases"
UPLOAD_URL = "https://uploads.github.com/repos/example/dioptra/releases/8/assets"
GENERATED = b'{"versions": []}\n'


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pending_name(data: bytes) -> str:
    return f"stable.json.{checksum(data)}.pending"


@dataclass
class Release:
    """Track the remote assets that survive from one simulated invocation to the next."""

    assets: dict[int, dict[str, Any]] = field(default_factory=dict)
    writes: list[str] = field(default_factory=list)
    interrupt_after: str = ""
    immutable: bool = False
    draft: bool = False
    upload_state: str = "uploaded"
    upload_corrupt: bool = False
    next_id: int = 1

    def add(self, name: str, content: bytes, state: str = "uploaded") -> dict[str, Any]:
        asset = {
            "id": self.next_id,
            "url": f"https://api.github.com/{RELEASES_API}/assets/{self.next_id}",
            "name": name,
            "state": state,
            "digest": f"sha256:{checksum(content)}",
        }
        self.assets[self.next_id] = asset
        self.next_id += 1
        return asset

    def get(self, endpoint: str, options: list[str]) -> Any:
        if endpoint == f"{RELEASES_API}/tags/release-indexes":
            return {
                "assets_url": f"https://api.github.com/{RELEASES_API}/8/assets",
                "draft": self.draft,
                "immutable": self.immutable,
                "upload_url": UPLOAD_URL + "{?name,label}",
            }
        assert endpoint == f"https://api.github.com/{RELEASES_API}/8/assets"
        assert "--paginate" in options and "--slurp" in options
        return [[asset] for asset in self.assets.values()]

    def upload(self, endpoint: str, options: list[str]) -> dict[str, Any]:
        url = urlsplit(endpoint)
        assert endpoint.split("?")[0] == UPLOAD_URL
        (name,) = parse_qs(url.query)["name"]
        assert name not in {asset["name"] for asset in self.assets.values()}
        content = Path(options[options.index("--input") + 1]).read_bytes()
        assert f"Content-Length: {len(content)}" in options
        assert "Content-Type: application/json" in options
        if self.upload_corrupt:
            content += b"corrupt"
        return self.add(name, content, self.upload_state)

    def mutate(self, method: str, endpoint: str, options: list[str]) -> Any:
        self.writes.append(method)
        if method == "POST":
            return self.upload(endpoint, options)
        prefix, asset_id = endpoint.rsplit("/", 1)
        assert prefix == f"https://api.github.com/{RELEASES_API}/assets"
        if method == "DELETE":
            del self.assets[int(asset_id)]
            return None
        assert method == "PATCH"
        name = options[options.index("--raw-field") + 1].removeprefix("name=")
        assert name not in {asset["name"] for asset in self.assets.values()}
        asset = self.assets[int(asset_id)]
        asset["name"] = name
        return asset


@pytest.fixture
def publisher() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "publish_release_asset", SCRIPTS / "publish_release_asset.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch, publisher: ModuleType) -> Release:
    """Route gh reads and writes to a release shared by the original run and retry."""
    remote = Release()

    def run(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert arguments[:4] == ["gh", "api", "--hostname", "github.com"]
        assert kwargs["check"]
        endpoint, *options = arguments[4:]
        if "--method" not in options:
            body = remote.get(endpoint, options)
        else:
            method = options[options.index("--method") + 1]
            body = remote.mutate(method, endpoint, options)
            if method == remote.interrupt_after:
                raise subprocess.CalledProcessError(1, arguments)
        return subprocess.CompletedProcess(
            arguments, 0, stdout=json.dumps(body) if body is not None else ""
        )

    monkeypatch.setattr(
        publisher.shutil, "which", lambda name: "/bin/gh" if name == "gh" else None
    )
    monkeypatch.setattr(publisher.subprocess, "run", run)
    return remote


@pytest.fixture
def index(tmp_path: Path) -> Path:
    file = tmp_path / "stable.json"
    file.write_bytes(GENERATED)
    return file


def publish(publisher: ModuleType, file: Path, status: str, *options: str) -> int:
    return int(
        publisher.main(
            [
                str(file),
                "--status",
                status,
                "--release-tag",
                "release-indexes",
                "--repository",
                "example/dioptra",
                *options,
            ]
        )
    )


@pytest.mark.parametrize(
    ("interruption", "surviving_names", "retry_writes"),
    [
        ("POST", {"stable.json", pending_name(GENERATED)}, ["DELETE", "PATCH"]),
        ("DELETE", {pending_name(GENERATED)}, ["PATCH"]),
        ("PATCH", {"stable.json"}, []),
    ],
)
def test_interrupted_replacement(
    publisher: ModuleType,
    release: Release,
    index: Path,
    interruption: str,
    surviving_names: set[str],
    retry_writes: list[str],
) -> None:
    """A lost response after upload, deletion or rename leaves enough state to finish without uploading the same bytes twice."""
    release.add("stable.json", b"old")
    release.interrupt_after = interruption
    assert publish(publisher, index, "outdated") == 1
    assert {asset["name"] for asset in release.assets.values()} == surviving_names

    release.interrupt_after = ""
    release.writes.clear()
    assert publish(publisher, index, "outdated") == 0
    assert release.writes == retry_writes
    (published,) = release.assets.values()
    assert published["name"] == "stable.json"
    assert published["digest"] == f"sha256:{checksum(GENERATED)}"


@pytest.mark.parametrize("bad_upload", ["starter", "wrong digest"])
def test_unverified_upload_preserves_public_copy(
    publisher: ModuleType,
    release: Release,
    index: Path,
    bad_upload: str,
) -> None:
    """A partial or corrupt upload preserves the public asset until a subsequent upload verifies."""
    old = release.add("stable.json", b"old")
    release.upload_state = "starter" if bad_upload == "starter" else "uploaded"
    release.upload_corrupt = bad_upload == "wrong digest"
    assert publish(publisher, index, "outdated") == 1
    assert release.writes == ["POST"]
    assert release.assets[old["id"]] == old
    release.upload_state = "uploaded"
    release.upload_corrupt = False
    assert publish(publisher, index, "outdated") == 0
    (published,) = release.assets.values()
    assert published["digest"] == f"sha256:{checksum(GENERATED)}"


def test_new_generation_after_interruption(
    publisher: ModuleType, release: Release, index: Path
) -> None:
    """When the public file is missing and new builds arrive, retain the older upload until its successor is public."""
    obsolete = release.add(pending_name(b"previous"), b"previous")
    other = release.add("development.json", b"development")
    unrelated = release.add("stable.json.operator.pending", b"keep")
    release.interrupt_after = "POST"
    assert publish(publisher, index, "missing") == 1
    assert obsolete["id"] in release.assets
    release.writes.clear()
    release.interrupt_after = ""
    assert publish(publisher, index, "missing") == 0
    assert release.writes == ["PATCH", "DELETE"]
    assert obsolete["id"] not in release.assets
    assert other["id"] in release.assets and unrelated["id"] in release.assets


def test_cached_public_status_after_deletion(
    publisher: ModuleType, release: Release, index: Path
) -> None:
    """A cached current comparison cannot hide a missing public name after an interrupted deletion."""
    pending = release.add(pending_name(GENERATED), GENERATED)
    assert publish(publisher, index, "current") == 0
    assert release.writes == ["PATCH"]
    assert release.assets[pending["id"]]["name"] == "stable.json"


def test_current_public_asset(
    publisher: ModuleType, release: Release, index: Path
) -> None:
    """A current file can have equivalent JSON with different formatting and should retain its download URL and asset ID."""
    old = release.add("stable.json", b'{"versions":[]}\n')
    assert publish(publisher, index, "current") == 0
    assert release.writes == []
    assert release.assets[old["id"]] == old


@pytest.mark.parametrize("setting", ["immutable", "draft"])
def test_unpublishable_release(
    publisher: ModuleType, release: Release, index: Path, setting: str
) -> None:
    """A draft or immutable release fails before an asset write."""
    setattr(release, setting, True)
    assert publish(publisher, index, "missing") == 1
    assert release.writes == []


@pytest.mark.parametrize("status", ["missing", "outdated", "current"])
def test_preview_without_files_or_github(
    publisher: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """A manual preview can use the generator's intended filename before the release or local files exist."""
    monkeypatch.setenv("PATH", "")
    assert publish(publisher, tmp_path / "development.json", status, "--dry-run") == 0


def workflow_step(name: str) -> str:
    """Read the Bash script the workflow runs for this host."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps: Sequence[dict[str, Any]] = workflow["jobs"]["publish"]["steps"]
    return next(str(step["run"]) for step in steps if step.get("name") == name)


def test_release_step_after_one_channel_fails(tmp_path: Path) -> None:
    """Failure of the first upload must appear in the job summary while the second
    channel still runs and the workflow step returns a failure.
    """
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "from pathlib import Path\n"
        "name = Path(sys.argv[-1]).name\n"
        'if name == "stable.json":\n'
        "    sys.exit(1)\n"
        'print(f"- Published {name}.")\n'
    )
    uv.chmod(0o755)
    summary = tmp_path / "summary"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_REPOSITORY": "example/dioptra",
        "DRY_RUN": "false",
        "STABLE_STATUS": "missing",
        "DEVELOPMENT_STATUS": "outdated",
        "STABLE_FILE": str(tmp_path / "stable.json"),
        "DEVELOPMENT_FILE": str(tmp_path / "development.json"),
    }
    step = workflow_step("Publish GitHub Release assets")
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", step], env=env)
    assert result.returncode != 0
    assert "Could not finish publishing stable.json" in summary.read_text()
    assert "Published development.json" in summary.read_text()


@pytest.mark.parametrize(
    (
        "stable",
        "development",
        "dry_run",
        "gh_exit",
        "dispatch",
        "result",
        "summary_text",
    ),
    [
        ("missing", "missing", False, 0, True, 0, "Dispatched"),
        ("current", "outdated", False, 0, True, 0, "Dispatched"),
        ("outdated", "current", True, 0, False, 0, "Would dispatch"),
        (
            "current",
            "current",
            False,
            0,
            False,
            0,
            "Stable is current. Development is current.",
        ),
        ("current", "unavailable", False, 0, False, 1, "Cannot determine"),
        ("missing", "current", False, 1, True, 1, "failed"),
    ],
)
def test_documentation_dispatch(
    tmp_path: Path,
    stable: str,
    development: str,
    dry_run: bool,
    gh_exit: int,
    dispatch: bool,
    result: int,
    summary_text: str,
) -> None:
    """Run the workflow's NIST step to verify one dispatch per stale site, preview behavior, and failure reporting."""
    step = workflow_step("Request NIST documentation deployment")
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$DISPATCH_LOG"\nexit "$GH_EXIT"\n'
    )
    gh.chmod(0o755)
    log = tmp_path / "dispatch"
    summary = tmp_path / "summary"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_STEP_SUMMARY": str(summary),
        "DISPATCH_LOG": str(log),
        "GITHUB_REPOSITORY": "example/dioptra",
        "GH_EXIT": str(gh_exit),
        "STABLE_STATUS": stable,
        "DEVELOPMENT_STATUS": development,
        "DRY_RUN": str(dry_run).lower(),
    }
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", step], env=env)
    assert run.returncode == result
    assert summary_text in summary.read_text()
    if dispatch:
        assert log.read_text().splitlines() == [
            "workflow",
            "run",
            "sphinx-docs.yml",
            "--repo",
            "example/dioptra",
            "--ref",
            "main",
        ]
    else:
        assert not log.exists()
