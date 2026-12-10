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
"""Test release index generation with local registry and HTTP responses."""

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

ACTION = Path(__file__).resolve().parents[1]
SERVICES = {
    f"service-{number}": f"example.test/dioptra/service-{number}" for number in range(7)
}
REVISION = "a" * 40
OWNER = "example-owner"
REPOSITORY = "example-owner/example-fork"
SOURCE = f"https://github.com/{REPOSITORY}"
SITE = "https://example.test/dioptra"
HOSTS = {
    "site": f"{SITE}/release-indexes",
    "release": f"{SOURCE}/releases/download/release-indexes",
}


def record(version: str, number: int) -> dict[str, Any]:
    tag = f"{version}-build{number}"
    images = {}
    for service, repository in SERVICES.items():
        digest = hashlib.sha256(f"{tag}/{service}".encode()).hexdigest()
        images[service] = f"{repository}@sha256:{digest}"
    return {
        "tag": tag,
        "revision": REVISION,
        "created": "2026-11-02T03:04:05.123456789Z",
        "images": images,
    }


def package(
    version: str, builds: list[int], *, successor: str | None = None
) -> dict[str, Any]:
    return {
        "version": version,
        "maintained": "dev" not in version and successor is None,
        "superseded_by": successor,
        "latest_build": max(builds),
        "builds": {str(number): record(version, number) for number in builds},
    }


def document(channel: str, *versions: dict[str, Any]) -> dict[str, Any]:
    return {
        "format_version": 1,
        "channel": channel,
        "source": SOURCE,
        "versions": list(versions),
    }


@pytest.fixture
def action(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ACTION))
    spec = importlib.util.spec_from_file_location(
        "update_release_indexes", ACTION / "update.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class Scenario:
    """Local registry inventory and independently configurable HTTP files."""

    def __init__(
        self, action: ModuleType, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.action = action
        self.root = root
        self.directory = root / "indexes"
        self.registry_script = root / "alternate registry CLI.py"
        self.registry_script.touch()
        self.key = root / "trusted public key"
        self.key.write_text("test key")
        self.outputs = root / "outputs"
        self.requests: list[str] = []
        self.hosts: dict[str, tuple[int, Any]] = {}
        self.tags: dict[str, dict[str, Any]] = {}
        self.incomplete: dict[str, dict[str, Any]] = {}
        self.verified: list[str] = []
        self.reads: list[str] = []
        self.labels: dict[str, Any] = {}
        self.offline = False
        real_client = httpx.Client

        def client(**kwargs: Any) -> httpx.Client:
            return real_client(transport=httpx.MockTransport(self.request), **kwargs)

        monkeypatch.setenv("GITHUB_OUTPUT", str(self.outputs))
        monkeypatch.setattr(action.httpx, "Client", client)
        monkeypatch.setattr(action.shutil, "which", lambda name: f"/tools/{name}")
        monkeypatch.setattr(action.subprocess, "run", self.registry)

    def run(self, *options: str, site: bool = True) -> int:
        return int(
            self.action.main(
                [
                    "--registry-script",
                    str(self.registry_script),
                    "--output-dir",
                    str(self.directory),
                    "--owner",
                    OWNER,
                    "--repository",
                    REPOSITORY,
                    "--public-key",
                    str(self.key),
                    *(("--site-url", SITE + "/") if site else ()),
                    *options,
                ]
            )
        )

    def request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        status, payload = self.hosts.get(str(request.url), (404, None))
        if isinstance(payload, bytes):
            return httpx.Response(status, content=payload)
        return httpx.Response(status, json=payload)

    def publish(self, host: str, channel: str, payload: Any, status: int = 200) -> None:
        self.hosts[f"{HOSTS[host]}/{channel}.json"] = status, payload

    def add(self, version: str, number: int) -> str:
        build = record(version, number)
        tag = build["tag"]
        self.tags[tag] = build
        for service, reference in build["images"].items():
            platform = {
                "platform": {"architecture": "arm64", "os": "linux"},
                "labels": {
                    "org.opencontainers.image.revision": REVISION,
                    "org.opencontainers.image.version": version,
                    "org.opencontainers.image.created": "2026-11-02T04:04:05+01:00",
                },
            }
            platforms = [platform]
            if service == "service-3":
                platforms.append(
                    {
                        "platform": {"architecture": "amd64", "os": "linux"},
                        "labels": {
                            **platform["labels"],
                            "org.opencontainers.image.created": "2026-11-02T00:04:05.1234567890-03:00",
                        },
                    }
                )
            self.labels[reference] = {
                "digest": reference.split("@")[1],
                "platforms": platforms,
            }
        return str(tag)

    def registry(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        assert Path(argv[3]) == self.registry_script
        command, flag, owner, *args = argv[4:]
        assert (flag, owner) == ("--owner", OWNER)
        if self.offline:
            return subprocess.CompletedProcess(argv, 1, "", "registry unavailable")
        if command == "list-tags":
            report = {
                "repositories": SERVICES,
                "tags": dict.fromkeys(SERVICES, list(self.tags)),
                "exact_versions": ["1.0.0"],
            }
        elif command == "classify":
            version, _, number, flag, key_path = args
            assert flag == "--public-key" and Path(key_path) == self.key
            tag = f"{version}-build{number}"
            self.verified.append(tag)
            build = self.tags[tag]
            classification = {
                "tag": tag,
                "number": int(number),
                "complete": True,
                "missing": [],
                "signature_failures": {},
                "digests": {s: ref.split("@")[1] for s, ref in build["images"].items()},
            }
            classification.update(self.incomplete.get(tag, {}))
            report = {"version": version, "builds": [classification]}
        else:
            assert command == "labels"
            service, digest = args
            reference = f"{SERVICES[service]}@{digest}"
            self.reads.append(reference)
            report = self.labels[reference]
        return subprocess.CompletedProcess(argv, 0, json.dumps(report), "")


@pytest.fixture
def scenario(
    action: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Scenario:
    return Scenario(action, tmp_path, monkeypatch)


def test_missing_registry_script(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a missing caller-selected script before generating release indexes.

    A mistyped path should identify the missing dependency and leave both the
    output directory and the workflow outputs untouched.
    """
    scenario.registry_script = scenario.root / "missing registry CLI.py"
    assert scenario.run() == 1
    assert str(scenario.registry_script) in capsys.readouterr().err
    assert not scenario.directory.exists()
    assert not scenario.outputs.exists()


def test_incremental_union_and_host_gaps(scenario: Scenario) -> None:
    """Preserve builds held by either host while verifying only new builds.

    Each host has a different build of an older stable version. Adding a newer
    version and a snapshot must preserve history, mark the immediate successor
    and give each publisher only the tags missing from its own copy.
    """
    scenario.publish("site", "stable", document("stable", package("1.2.9", [2])))
    scenario.publish("release", "stable", document("stable", package("1.2.9", [10])))
    scenario.add("1.2.9", 2)
    stable_tag = scenario.add("1.2.10", 1)
    dev_tag = scenario.add("1.3.0dev0", 1)
    assert scenario.run() == 0
    stable = json.loads((scenario.directory / "stable.json").read_text())
    assert stable == document(
        "stable", package("1.2.10", [1]), package("1.2.9", [2, 10], successor="1.2.10")
    )
    assert set(scenario.verified) == {stable_tag, dev_tag}
    assert json.loads(
        (scenario.directory / "development.json").read_text()
    ) == document("development", package("1.3.0dev0", [1]))
    outputs = dict(
        line.split("=", 1) for line in scenario.outputs.read_text().splitlines()
    )
    assert Path(outputs["stable-file"]) == scenario.directory / "stable.json"
    assert Path(outputs["development-file"]) == scenario.directory / "development.json"
    for host, missing in (("site", "1.2.9-build10"), ("release", "1.2.9-build2")):
        status = json.loads(outputs[f"{host}-status"])
        assert set(status["stable"]["missing_builds"]) == {stable_tag, missing}
        assert status["development"] == {
            "status": "missing",
            "missing_builds": [dev_tag],
        }


def test_full_rebuild_reproduces_files(scenario: Scenario) -> None:
    """Recover identical files from the signed registry data alone.

    The second run sees a valid copy, an HTTP failure and a damaged file.
    It must freshly verify every build, preserve nanoseconds when comparing
    platform timestamps and distinguish unknown host contents from an empty file.
    """
    for number in (10, 2):
        scenario.add("1.1.0", number)
    scenario.add("1.2.0dev1", 1)
    scenario.publish("site", "stable", document("stable", package("1.1.0", [2])))
    assert scenario.run() == 0
    previous_files = {p.name: p.read_bytes() for p in scenario.directory.iterdir()}
    assert json.loads(previous_files["stable.json"]) == document(
        "stable", package("1.1.0", [2, 10])
    )
    scenario.publish("site", "stable", None, status=503)
    scenario.publish("release", "stable", json.loads(previous_files["stable.json"]))
    scenario.publish("release", "development", b"damaged")
    scenario.verified.clear()
    scenario.outputs.unlink()
    assert scenario.run("--full-rebuild") == 0
    assert set(scenario.verified) == set(scenario.tags)
    assert {
        p.name: p.read_bytes() for p in scenario.directory.iterdir()
    } == previous_files
    outputs = dict(
        line.split("=", 1) for line in scenario.outputs.read_text().splitlines()
    )
    assert json.loads(outputs["site-status"])["stable"] == {
        "status": "unavailable",
        "missing_builds": None,
    }
    assert json.loads(outputs["release-status"])["stable"] == {
        "status": "current",
        "missing_builds": [],
    }


@pytest.mark.parametrize(
    "failure",
    [{"missing": ["service-0"]}, {"signature_failures": {"service-6": "unsigned"}}],
)
def test_unverified_tag_is_excluded(
    scenario: Scenario, failure: dict[str, Any]
) -> None:
    """Only a tag verified on every service can appear in the index.

    A partial import and a complete-looking tag set with a failed signature
    must both produce an empty channel without reading any platform labels.
    """
    tag = scenario.add("1.2.3", 1)
    scenario.incomplete[tag] = {"complete": False, **failure}
    assert scenario.run() == 0
    assert json.loads((scenario.directory / "stable.json").read_text()) == document(
        "stable"
    )
    assert not scenario.reads


def assert_failed_without_changes(scenario: Scenario, *options: str) -> None:
    scenario.directory.mkdir()
    paths = [scenario.directory / name for name in ("stable.json", "development.json")]
    for path in paths:
        path.write_text("previous data")
    assert scenario.run(*options) == 1
    assert all(path.read_text() == "previous data" for path in paths)
    assert not scenario.outputs.exists()


def test_host_digest_conflict(scenario: Scenario) -> None:
    """Stop publication when hosts identify different images for the same tag.

    Either host might be wrong. Both prior output files must survive the
    failure so that a following workflow step cannot publish a chosen winner.
    """
    scenario.publish("site", "stable", document("stable", package("1.2.3", [1])))
    different = package("1.2.3", [1])
    different["builds"]["1"]["images"] = record("1.2.3", 8)["images"]
    scenario.publish("release", "stable", document("stable", different))
    assert_failed_without_changes(scenario)


def test_registry_outage(scenario: Scenario) -> None:
    """A published copy cannot substitute for an unavailable registry.

    Even with a valid NIST file, a failed inventory read must stop both local
    replacement and the publication instructions sent to GitHub Actions.
    """
    scenario.publish("site", "stable", document("stable", package("1.2.3", [1])))
    scenario.offline = True
    assert_failed_without_changes(scenario)


def test_full_rebuild_detects_lost_build(scenario: Scenario) -> None:
    """Detect a registry rebuild that would erase known published history.

    The registry has no numbered tag for a record in a readable host file.
    Publishing the reconstructed empty file would discard that record.
    """
    scenario.publish("release", "stable", document("stable", package("1.2.3", [1])))
    assert_failed_without_changes(scenario, "--full-rebuild")


@pytest.mark.parametrize(
    "status,payload",
    [
        (503, None),
        (200, b"not JSON"),
        (200, b'{"format_version":1,"format_version":1}'),
        (200, {**document("stable"), "format_version": 2}),
        (200, document("development")),
        (200, {**document("stable"), "source": "https://github.com/other/dioptra"}),
    ],
)
def test_invalid_host_file(scenario: Scenario, status: int, payload: Any) -> None:
    """Distinguish an unpublished file from a failed or invalid download.

    An HTTP failure, unreadable JSON, repeated members, an unsupported format
    or the wrong channel must stop an ordinary update before writing files.
    """
    scenario.publish("release", "stable", payload, status=status)
    assert_failed_without_changes(scenario)


@pytest.mark.parametrize("overrides", [{"tag": "1.2.3"}, {"images": {}}])
def test_invalid_published_build(scenario: Scenario, overrides: dict[str, Any]) -> None:
    """Check a reused build's tag and its full service set.

    A malformed build in a trusted host's file would otherwise enter future
    files through reuse without passing signature or label verification.
    """
    entry = package("1.2.3", [1])
    entry["builds"]["1"].update(overrides)
    scenario.publish("release", "stable", document("stable", entry))
    assert_failed_without_changes(scenario)


@pytest.mark.parametrize(
    "label,bad_value",
    [
        ("revision", "b" * 40),
        ("version", "1.0.0"),
        ("created", "2026-11-02T12:00:00"),
    ],
)
def test_inconsistent_platform_evidence(
    scenario: Scenario, label: str, bad_value: str
) -> None:
    """Reject a signed build whose platform labels cannot describe one build.

    A different revision, a different package version or an ambiguous creation
    time on a single platform must prevent a new file from being generated.
    """
    tag = scenario.add("1.2.3", 1)
    image = scenario.tags[tag]["images"]["service-3"]
    scenario.labels[image]["platforms"][1]["labels"][
        f"org.opencontainers.image.{label}"
    ] = bad_value
    assert scenario.run() == 1
    assert not scenario.directory.exists()


@pytest.mark.parametrize("prior_stable", [True, False])
def test_file_replacement_failure(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, prior_stable: bool
) -> None:
    """Recover the original local files after a partial replacement.

    An injected filesystem error prevents the second channel from being installed.
    The first path must regain its previous contents or return to being absent.
    """
    scenario.directory.mkdir()
    stable = scenario.directory / "stable.json"
    development = scenario.directory / "development.json"
    if prior_stable:
        stable.write_text("previous stable")
    development.write_text("previous development")
    original_replace = Path.replace

    def fail_second_file(source: Path, destination: Path) -> Path:
        if destination == development:
            raise OSError("injected replacement failure")
        return original_replace(source, destination)

    monkeypatch.setattr(Path, "replace", fail_second_file)
    assert scenario.run() == 1
    assert development.read_text() == "previous development"
    assert stable.exists() == prior_stable
    if prior_stable:
        assert stable.read_text() == "previous stable"
    assert not scenario.outputs.exists()


def test_omitted_site_only_compares_release(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    """Read only release assets and report an empty site status.

    Args:
        scenario: Local substitutes for the registry and release index hosts.
        capsys: Fixture for the CLI output.
    """
    scenario.publish("release", "stable", document("stable"))
    assert scenario.run(site=False) == 0
    assert scenario.requests == [
        f"{HOSTS['release']}/stable.json",
        f"{HOSTS['release']}/development.json",
    ]
    outputs = dict(
        line.split("=", 1) for line in scenario.outputs.read_text().splitlines()
    )
    assert outputs["site-status"] == ""
    assert json.loads(outputs["release-status"])["stable"]["status"] == "current"
    summary = json.loads(capsys.readouterr().out)
    assert summary["hosts"]["site"] == ""
    assert (
        json.loads((scenario.directory / "stable.json").read_text())["source"] == SOURCE
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "/docs",
        "https:///docs",
        "https://example.test:invalid/docs",
        "https://example.test/docs?",
    ],
)
def test_invalid_site_url(scenario: Scenario, url: str) -> None:
    """Reject an invalid HTTPS base URL before reading indexes.

    Args:
        scenario: Local substitutes for the registry and release index hosts.
        url: Invalid documentation site URL.
    """
    with pytest.raises(SystemExit) as result:
        scenario.run("--site-url", url, site=False)
    assert result.value.code == 2
    assert scenario.requests == []


def test_dry_run_and_empty_channel(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report an unpublished empty channel separately from an existing empty one.

    Dry runs should still tell publishers that an empty file needs uploading,
    and name historical versions awaiting import without creating local indexes.
    """
    scenario.publish("site", "stable", document("stable"))
    assert scenario.run("--dry-run", "true", "--full-rebuild", "false") == 0
    output = capsys.readouterr()
    summary = json.loads(output.out)
    assert summary["hosts"]["site"]["stable"] == {
        "status": "current",
        "missing_builds": [],
    }
    assert summary["hosts"]["release"]["stable"] == {
        "status": "missing",
        "missing_builds": [],
    }
    assert "1.0.0-build1" in output.err
    assert not scenario.directory.exists()
