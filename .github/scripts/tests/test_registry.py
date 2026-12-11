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
"""Exercise the registry CLI with in-memory HTTP responses and local tool substitutes."""

import hashlib
import importlib.util
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

import httpx
import pytest

SERVICES = {
    "nginx",
    "mlflow-tracking",
    "restapi",
    "pytorch-cpu",
    "tensorflow2-cpu",
    "pytorch-gpu",
    "tensorflow2-gpu",
}
OWNER = "Example-Owner"
IMAGE = "ghcr.io/example-owner/dioptra/restapi"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
SCRIPTS = Path(__file__).resolve().parents[1]

Handler = Callable[[httpx.Request], httpx.Response]
Tool = Callable[[list[str]], tuple[int, str]]


def unexpected_command(args: list[str]) -> tuple[int, str]:
    pytest.fail(f"Unexpected invocation of {args[0]}")


class Invoke(Protocol):
    def __call__(
        self,
        args: list[str],
        handler: Handler,
        tool: Tool = unexpected_command,
    ) -> tuple[int, dict[str, Any]]: ...


@pytest.fixture
def registry_cli(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the CLI and its sibling modules from the checkout under test."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("registry", SCRIPTS / "registry.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def public_key(tmp_path: Path) -> Path:
    """Use a caller-chosen path so a hardcoded repository key will fail the tests."""
    key = tmp_path / "caller key.pub"
    key.write_text("test public key")
    return key


@pytest.fixture
def tool_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Limit executable discovery to the tools substituted by these tests."""
    directory = tmp_path / "bin"
    directory.mkdir()
    for name in ("cosign", "crane"):
        tool = directory / name
        tool.touch()
        tool.chmod(0o700)
    monkeypatch.setenv("PATH", str(directory))
    return directory


@pytest.fixture
def invoke(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    registry_cli: ModuleType,
    tool_directory: Path,
    public_key: Path,
) -> Invoke:
    """Call the real parser and JSON entry point with every network and tool call isolated."""
    original_client = httpx.Client

    def call(
        args: list[str], handler: Handler, tool: Tool = unexpected_command
    ) -> tuple[int, dict[str, Any]]:
        def respond(request: httpx.Request) -> httpx.Response:
            assert request.method == "GET"
            assert request.url.host == "ghcr.io"
            if request.url.path == "/token":
                assert "authorization" not in request.headers
                scope = request.url.params["scope"]
                assert scope.startswith(
                    "repository:example-owner/dioptra/"
                ) and scope.endswith(":pull")
                return httpx.Response(200, json={"token": scope})
            service = request.url.path.split("/")[4]
            assert (
                request.headers["authorization"]
                == f"Bearer repository:example-owner/dioptra/{service}:pull"
            )
            return handler(request)

        def client(**kwargs: Any) -> httpx.Client:
            return original_client(transport=httpx.MockTransport(respond), **kwargs)

        def command(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if argv[0] == "cosign":
                assert Path(argv[argv.index("--key") + 1]) == public_key
            code, output = tool(argv)
            return subprocess.CompletedProcess(
                argv, code, stdout=output, stderr="private tool diagnostic"
            )

        monkeypatch.setattr(httpx, "Client", client)
        monkeypatch.setattr(subprocess, "run", command)
        status = registry_cli.main([*args, "--owner", OWNER])
        streams = capsys.readouterr()
        if status == 0:
            assert not streams.err
            return status, json.loads(streams.out)
        assert not streams.out
        assert "private tool diagnostic" not in streams.err
        assert "repository:example-owner" not in streams.err
        return status, json.loads(streams.err)

    return call


def digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def index(identifier: str, manifests: list[dict[str, Any]] | None = None) -> bytes:
    return json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": INDEX_TYPE,
            "manifests": manifests or [],
            "annotations": {"org.opencontainers.image.title": identifier},
        },
        indent=2,
    ).encode()


def signature(signed_digest: str) -> str:
    return json.dumps(
        [{"critical": {"image": {"docker-manifest-digest": signed_digest}}}]
    )


@pytest.mark.parametrize("version", [None, "1.2.4", "1.3.0dev0"])
def test_paginated_tag_inventory(
    invoke: Invoke, version: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Collect repository names and version tags across every page.

    An optional version filter applies to both numbered tags and exact
    versions. Consumers need the repository name even for an empty tag list.
    """

    monkeypatch.setenv("PATH", "")

    def pages(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path
        assert endpoint.endswith("/tags/list")
        cursor = request.url.params.get("last")
        if cursor is None:
            return httpx.Response(
                200,
                json={"tags": ["weekly", "1.2.4-build10", "1.2.4", "1.3.0dev0"]},
                headers={"Link": f'<{endpoint}?last=first>; rel="next"'},
            )
        if cursor == "first":
            return httpx.Response(
                200,
                json={"tags": ["1.3.0dev0-build1", "1.2.4-build0"]},
                headers={"Link": '<?last=second>; rel="next"'},
            )
        assert cursor == "second"
        return httpx.Response(
            200, json={"tags": ["1.2.4-build2", "dev-build3", "1.2.4-build01"]}
        )

    args = ["list-tags"]
    if version is not None:
        args.extend(["--version", version])
    status, report = invoke(args, pages)
    expected = ["1.2.4-build2", "1.2.4-build10", "1.3.0dev0-build1"]
    if version:
        expected = [tag for tag in expected if tag.startswith(f"{version}-build")]
    assert status == 0
    assert report["tags"] == dict.fromkeys(SERVICES, expected)
    assert report["exact_versions"] == (
        [version] if version else ["1.2.4", "1.3.0dev0"]
    )
    assert report["repositories"] == {
        service: f"ghcr.io/example-owner/dioptra/{service}" for service in SERVICES
    }


@pytest.mark.parametrize(
    "failure", ["offline", "late_page", "foreign_link", "cycle", "invalid_pages"]
)
def test_unavailable_inventory_is_an_error(
    public_key: Path, invoke: Invoke, failure: str
) -> None:
    """A failed continuation must abort discovery, even after a valid first page."""

    def broken_listing(request: httpx.Request) -> httpx.Response:
        if failure == "offline":
            raise httpx.ConnectError("offline", request=request)
        if "last" in request.url.params:
            return httpx.Response(503)
        if failure == "invalid_pages":
            return httpx.Response(200, json={})
        links = {
            "late_page": "?last=more",
            "foreign_link": "https://example.org/other",
            "cycle": str(request.url),
        }
        return httpx.Response(
            200,
            json={"tags": ["1.2.4-build3"]},
            headers={"Link": f'<{links[failure]}>; rel="next"'},
        )

    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key)], broken_listing
    )
    assert status == 1
    assert report["error"]


def classifiable_images(request: httpx.Request) -> httpx.Response:
    service = request.url.path.split("/")[4]
    if request.url.path.endswith("/tags/list"):
        tags = ["1.2.4-build2", "1.2.4-dev", "1.3.0dev0-build20"]
        if service == "nginx":
            tags.append("1.2.4-build10")
        return httpx.Response(200, json={"tags": tags})
    assert request.url.path.endswith("/manifests/1.2.4-build2")
    return httpx.Response(200, content=index(service))


@pytest.mark.parametrize("failed_service", [None, "restapi"])
def test_classify_complete_and_partial_builds(
    public_key: Path, invoke: Invoke, failed_service: str | None
) -> None:
    """Reserve partial build numbers and require seven verified indexes for completion."""
    verified = set()

    def cosign(argv: list[str]) -> tuple[int, str]:
        assert argv[:2] == ["cosign", "verify"]
        image, tag = argv[-1].rsplit(":", 1)
        service = image.rsplit("/", 1)[1]
        assert tag == "1.2.4-build2"
        assert (
            argv[argv.index("--registry-token") + 1]
            == f"repository:example-owner/dioptra/{service}:pull"
        )
        verified.add(service)
        if service == failed_service:
            return 12, ""
        return 0, signature(digest(index(service)))

    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key)],
        classifiable_images,
        cosign,
    )
    assert status == 0
    assert report["highest_build"] == 10
    full, partial = report["builds"]
    assert full["number"] == 2 and partial["number"] == 10
    assert verified == SERVICES
    assert full["digests"] == {service: digest(index(service)) for service in SERVICES}
    assert full["complete"] is (failed_service is None)
    assert set(full["signature_failures"]) == (
        {failed_service} if failed_service else set()
    )
    assert not partial["complete"]
    assert set(partial["missing"]) == SERVICES - {"nginx"}


def test_classify_single_build(public_key: Path, invoke: Invoke) -> None:
    """A publisher can inspect one candidate without re-verifying previously published builds."""
    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key), "--build", "10"],
        classifiable_images,
    )
    assert status == 0
    assert report["highest_build"] == 10
    assert [item["number"] for item in report["builds"]] == [10]


def test_cosign_operational_error(public_key: Path, invoke: Invoke) -> None:
    """An unavailable verifier prevents a publication run from quietly omitting a build."""

    def unavailable(argv: list[str]) -> tuple[int, str]:
        return 1, ""

    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key)],
        classifiable_images,
        unavailable,
    )
    assert status == 1
    assert "cosign" in report["error"].lower()


@pytest.mark.parametrize(
    "media_type",
    [INDEX_TYPE, "application/vnd.docker.distribution.manifest.list.v2+json"],
)
def test_resolve_original_index(invoke: Invoke, media_type: str) -> None:
    """Resolution must hash the original bytes for both published index formats."""
    content = index("restapi").replace(INDEX_TYPE.encode(), media_type.encode())

    def manifest(request: httpx.Request) -> httpx.Response:
        assert media_type in request.headers["accept"]
        assert request.url.path.endswith("/manifests/release")
        return httpx.Response(200, content=content)

    status, report = invoke(["resolve", "restapi", "release"], manifest)
    assert status == 0
    assert report["digest"] == digest(content)


def test_labels_from_platform_configs(invoke: Invoke) -> None:
    """Keep each platform's creation time and skip its BuildKit attestation."""
    documents = {}
    descriptors = []
    expected = {}
    for arch, created in [
        ("amd64", "2026-11-25T12:11:00Z"),
        ("arm64", "2026-11-25T12:12:00Z"),
    ]:
        labels = {
            "org.opencontainers.image.revision": "e" * 40,
            "org.opencontainers.image.version": "1.2.4",
            "org.opencontainers.image.created": created,
        }
        expected[arch] = labels
        config = json.dumps(
            {
                "architecture": arch,
                "os": "linux",
                "config": {"Labels": {**labels, "extra": "ignored"}},
            }
        ).encode()
        manifest = json.dumps({"config": {"digest": digest(config)}}).encode()
        documents["blobs/" + digest(config)] = config
        documents["manifests/" + digest(manifest)] = manifest
        descriptors.append(
            {
                "platform": {"architecture": arch, "os": "linux"},
                "mediaType": MANIFEST_TYPE,
                "digest": digest(manifest),
            }
        )
    del descriptors[0]["platform"]
    descriptors.append(
        {"annotations": {"vnd.docker.reference.type": "attestation-manifest"}}
    )
    content = index("multi", descriptors)
    documents["manifests/" + digest(content)] = content

    def document(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2/example-owner/dioptra/restapi/")
        return httpx.Response(200, content=documents[path])

    status, report = invoke(["labels", "restapi", digest(content)], document)
    assert status == 0
    assert report["digest"] == digest(content)
    assert {
        entry["platform"]["architecture"]: entry["labels"]
        for entry in report["platforms"]
    } == expected


@pytest.mark.parametrize("case", ["manifest", "header", "pinned"])
def test_invalid_index_identity(invoke: Invoke, case: str) -> None:
    """Resolution must reject a platform manifest or inconsistent index identity."""
    content = index("different")
    reference = digest(index("expected")) if case == "pinned" else "release"

    def wrong_image(request: httpx.Request) -> httpx.Response:
        if case == "manifest":
            return httpx.Response(200, json={"mediaType": MANIFEST_TYPE})
        headers = (
            {"Docker-Content-Digest": digest(index("incorrect"))}
            if case == "header"
            else {}
        )
        return httpx.Response(200, content=content, headers=headers)

    status, report = invoke(["resolve", "restapi", reference], wrong_image)
    assert status == 1
    assert report["error"]


def test_verify_tag_moved(public_key: Path, invoke: Invoke) -> None:
    """A moved tag's signature must match the digest observed during resolution."""

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=index("before"))

    def signature_on_new_digest(argv: list[str]) -> tuple[int, str]:
        assert argv[-1] == IMAGE + ":weekly"
        return 0, signature(digest(index("after")))

    status, report = invoke(
        ["verify", "restapi", "weekly", "--public-key", str(public_key)],
        response,
        signature_on_new_digest,
    )
    assert status == 1
    assert digest(index("before")) in report["error"]


class TagDestination:
    """Model one GHCR tag and the signed source index in its repository."""

    def __init__(self, public_key: Path, tag: str = "1.2.4-build1") -> None:
        self.public_key = public_key
        self.tag = tag
        self.source = index("release")
        self.digest = digest(self.source)
        self.content: bytes | None = None
        self.writes = 0
        self.verified: list[str] = []

    def response(self, request: httpx.Request) -> httpx.Response:
        reference = request.url.path.split("/manifests/")[1]
        if reference == self.digest:
            return httpx.Response(200, content=self.source)
        assert reference == self.tag
        if self.content is None:
            return httpx.Response(404, json={"errors": [{"code": "MANIFEST_UNKNOWN"}]})
        return httpx.Response(200, content=self.content)

    def command(self, args: list[str]) -> tuple[int, str]:
        if args[0] == "cosign":
            self.verified.append(args[-1])
            return 0, signature(self.digest)
        assert args == ["crane", "tag", f"{IMAGE}@{self.digest}", self.tag]
        self.writes += 1
        self.content = self.source
        return 0, ""

    @property
    def args(self) -> list[str]:
        return [
            "tag",
            "restapi",
            self.digest,
            self.tag,
            "--public-key",
            str(self.public_key),
        ]


class ReadbackClock:
    """Simulate elapsed time for tag polling and registry requests.

    Attributes:
        elapsed: Simulated time in seconds since the test started.
        waits: Requested polling delays in seconds, in order.
    """

    def __init__(self) -> None:
        """Initialize the simulated clock at zero."""
        self.elapsed = 0.0
        self.waits: list[float] = []

    def monotonic(self) -> float:
        """Read the simulated monotonic clock.

        Returns:
            The simulated time in seconds since the test started.
        """
        return self.elapsed

    def sleep(self, seconds: float) -> None:
        """Record a polling delay and advance the clock.

        Args:
            seconds: Delay requested by the polling loop.
        """
        self.waits.append(seconds)
        self.elapsed += seconds


@pytest.fixture
def readback_clock(
    registry_cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> ReadbackClock:
    """Give polling and request timeouts a common test clock.

    Args:
        registry_cli: Loaded registry CLI sharing the repository module under test.
        monkeypatch: Fixture that restores the real clock and sleep after the test.

    Returns:
        The clock used by the CLI and the repository's timeout calculation.
    """
    clock = ReadbackClock()
    ghcr = importlib.import_module(registry_cli.Repository.__module__)
    monkeypatch.setattr(registry_cli, "monotonic", clock.monotonic)
    monkeypatch.setattr(registry_cli, "sleep", clock.sleep)
    monkeypatch.setattr(ghcr, "monotonic", clock.monotonic)
    return clock


def test_tag_dry_run(
    public_key: Path,
    invoke: Invoke,
    monkeypatch: pytest.MonkeyPatch,
    tool_directory: Path,
    readback_clock: ReadbackClock,
) -> None:
    """Preview a tag write without requesting write credentials or readback.

    A missing destination needs a proposed change. The preview verifies the
    source and reports that change without writing or waiting for visibility.

    Args:
        public_key: Trusted key used to check the source image.
        invoke: Registry CLI with substituted registry and tool calls.
        monkeypatch: Fixture for removing the Docker configuration from the environment.
        tool_directory: Test executables, with Crane removed for this preview.
        readback_clock: Clock used to detect attempts to wait for readback.
    """
    (tool_directory / "crane").unlink()
    monkeypatch.delenv("DOCKER_CONFIG", raising=False)
    destination = TagDestination(public_key)
    status, report = invoke(
        [*destination.args, "--dry-run"], destination.response, destination.command
    )
    assert status == 0
    assert report["action"] == "would_tag"
    assert destination.writes == 0 and destination.content is None
    assert destination.verified == [f"{IMAGE}@{destination.digest}"]
    assert "readback" not in report and not readback_clock.waits


def test_tag_and_retry(
    public_key: Path, invoke: Invoke, readback_clock: ReadbackClock
) -> None:
    """Verify a matching existing tag without rewriting it on retry.

    The first attempt sees the new digest immediately and reports one read.
    The retry verifies the existing tag and completes without a write or wait.

    Args:
        public_key: Trusted key used to verify the signed index.
        invoke: Registry CLI with substituted registry and tool calls.
        readback_clock: Clock used to detect attempts to wait for readback.
    """
    destination = TagDestination(public_key)
    for action in ["tagged", "unchanged"]:
        destination.verified.clear()
        status, report = invoke(
            destination.args, destination.response, destination.command
        )
        assert status == 0
        assert report["action"] == action
        assert report["digest"] == destination.digest
        assert destination.verified == [
            f"{IMAGE}@{destination.digest}",
            f"{IMAGE}:{destination.tag}",
        ]
        assert destination.writes == 1
        if action == "tagged":
            assert report["readback"] == {"elapsed_seconds": 0, "reads": 1}
        else:
            assert "readback" not in report
    assert not readback_clock.waits


@pytest.mark.parametrize("already_present", [True, False])
def test_tag_becomes_visible_after_write(
    public_key: Path,
    invoke: Invoke,
    readback_clock: ReadbackClock,
    already_present: bool,
) -> None:
    """Accept a signed tag whose readback is delayed after one write.

    Simulated registry reads report either the old digest or a missing
    manifest before the expected digest appears. Completion waits for that
    digest, verifies its signature and reports how long it took to appear.

    Args:
        public_key: Trusted key used to verify the signed index.
        invoke: Registry CLI with substituted registry and tool calls.
        readback_clock: Clock used to advance and measure the polling delays.
        already_present: Whether the destination had a digest before the write.
    """
    destination = TagDestination(public_key, "1.2.4")
    previous = index("old") if already_present else None
    destination.content = previous
    readbacks = iter((previous, previous, destination.source))

    def read(request: httpx.Request) -> httpx.Response:
        if destination.writes and request.url.path.endswith("/1.2.4"):
            destination.content = next(readbacks)
        return destination.response(request)

    status, report = invoke(destination.args, read, destination.command)
    assert status == 0 and report["action"] == "tagged"
    assert destination.writes == 1
    assert report["readback"] == {"elapsed_seconds": 10, "reads": 3}
    assert readback_clock.waits == [5, 5]
    assert destination.verified == [f"{IMAGE}@{destination.digest}", f"{IMAGE}:1.2.4"]


def test_tag_readback_deadline_includes_request_time(
    public_key: Path, invoke: Invoke, readback_clock: ReadbackClock
) -> None:
    """Include registry request time in the tag readback deadline.

    The simulated registry keeps serving the previous digest, and each
    request consumes part of the polling budget. Completion shortens the
    final wait, reports the stale digest and fails without writing again.

    Args:
        public_key: Trusted key used to verify the signed index.
        invoke: Registry CLI with substituted registry and tool calls.
        readback_clock: Clock used to simulate request time and polling delays.
    """
    destination = TagDestination(public_key, "1.2.4")
    previous = index("old")
    destination.content = previous
    timeouts = []

    def read(request: httpx.Request) -> httpx.Response:
        if destination.writes and request.url.path.endswith("/1.2.4"):
            remaining = 300 - readback_clock.elapsed
            timeout = request.extensions["timeout"]["read"]
            assert timeout == min(30, remaining)
            timeouts.append(timeout)
            readback_clock.elapsed += 2
            destination.content = previous
        return destination.response(request)

    status, report = invoke(destination.args, read, destination.command)
    assert status == 1
    assert (
        f"Timed out waiting for {IMAGE}:1.2.4 to resolve to {destination.digest}"
        in report["error"]
    )
    assert f"after 300.000s and {len(timeouts)} reads" in report["error"]
    assert f"Last observation: {digest(previous)}" in report["error"]
    assert len(timeouts) > 1 and timeouts[-1] == 6
    assert readback_clock.waits[-1] == 4 and readback_clock.elapsed == 300
    assert destination.writes == 1
    assert destination.verified == [f"{IMAGE}@{destination.digest}"]


@pytest.mark.parametrize("tag,expected_status", [("1.2.4-build1", 1), ("1.2.4", 0)])
def test_existing_tag_on_other_digest(
    public_key: Path, invoke: Invoke, tag: str, expected_status: int
) -> None:
    """Numbered tags are immutable, while a version alias can move to the signed index."""
    destination = TagDestination(public_key, tag)
    previous = index("old")
    destination.content = previous
    status, report = invoke(destination.args, destination.response, destination.command)
    assert status == expected_status
    if status == 0:
        assert report["action"] == "tagged"
        assert destination.content == destination.source
    else:
        assert destination.writes == 0
        assert destination.content == previous


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    ("tag", "existing", "expected"),
    [
        ("e" * 40, "other", "kept"),
        ("e" * 40, "same", "unchanged"),
        ("1.2.4-build1", "other", "error"),
    ],
)
def test_keep_existing_tag(
    public_key: Path,
    invoke: Invoke,
    dry_run: bool,
    tag: str,
    existing: str,
    expected: str,
) -> None:
    """Verify an existing destination's disposition without writing it.

    Args:
        public_key: Caller-selected verification key.
        invoke: Registry CLI with isolated network and subprocess calls.
        dry_run: Whether this operation is a preview.
        tag: Existing commit SHA or immutable numbered build tag.
        existing: Whether the existing destination matches the source digest.
        expected: Tag action or a numbered-tag conflict error.
    """
    destination = TagDestination(public_key, tag)
    previous = destination.source if existing == "same" else index("old")
    destination.content = previous
    options = ["--keep-existing"]
    if dry_run:
        options.append("--dry-run")

    status, report = invoke(
        [*destination.args, *options], destination.response, destination.command
    )
    assert destination.writes == 0
    assert destination.content == previous
    assert destination.verified[0] == f"{IMAGE}@{destination.digest}"
    if expected == "error":
        assert status == 1
        assert "Numbered tag" in report["error"] and digest(previous) in report["error"]
    else:
        assert status == 0 and report["action"] == expected
        assert report["digest"] == destination.digest
        if expected == "kept":
            assert report["existing_digest"] == digest(previous)
        else:
            assert destination.verified[-1] == f"{IMAGE}:{tag}"


@pytest.mark.parametrize("problem", ["changed", "unverifiable", "disappeared"])
def test_tag_requires_verified_destination(
    public_key: Path, invoke: Invoke, readback_clock: ReadbackClock, problem: str
) -> None:
    """Require matching, signed evidence after reporting a successful write.

    Inject a different digest, a missing manifest or an unverifiable tag.
    Only the missing manifest waits for the deadline. Each scenario fails
    after one write because the destination cannot be verified.

    Args:
        public_key: Trusted key used to verify the signed index.
        invoke: Registry CLI with substituted registry and tool calls.
        readback_clock: Clock used to observe whether readback waits.
        problem: Registry or signature failure injected after the write.
    """
    destination = TagDestination(public_key)

    def inconsistent_registry(args: list[str]) -> tuple[int, str]:
        result = destination.command(args)
        if args[0] == "crane" and problem == "changed":
            destination.content = index("different")
        if args[0] == "crane" and problem == "disappeared":
            destination.content = None
        if args[-1] == f"{IMAGE}:{destination.tag}" and problem == "unverifiable":
            return 10, ""
        return result

    status, report = invoke(
        destination.args, destination.response, inconsistent_registry
    )
    assert status == 1 and report["error"]
    assert destination.writes == 1
    if problem == "disappeared":
        assert "Last observation: manifest missing" in report["error"]
        assert readback_clock.elapsed == 300
    else:
        assert not readback_clock.waits


def test_refuse_unsigned_source(public_key: Path, invoke: Invoke) -> None:
    """An unsigned source fails preflight before a destination tag can be created."""
    destination = TagDestination(public_key)

    def unsigned(args: list[str]) -> tuple[int, str]:
        assert args[0] == "cosign"
        return 12, ""

    status, report = invoke(destination.args, destination.response, unsigned)
    assert status == 1 and report["error"]


def test_missing_one_service(public_key: Path, invoke: Invoke) -> None:
    """Six matching tags and one different tag leave both builds incomplete."""

    def inventory(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/tags/list")
        number = 2 if "/nginx/" in request.url.path else 1
        return httpx.Response(200, json={"tags": [f"1.2.4-build{number}"]})

    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key)], inventory
    )
    first, second = report["builds"]
    assert status == 0 and report["highest_build"] == 2
    assert first["missing"] == ["nginx"] and not first["complete"]
    assert not second["complete"]


@pytest.mark.parametrize(
    "problem", ["invalid_descriptor", "missing_label", "changed_config"]
)
def test_labels_reject_invalid_evidence(invoke: Invoke, problem: str) -> None:
    """An incomplete or corrupt platform config cannot supply release metadata."""
    config = json.dumps(
        {"config": {"Labels": {"org.opencontainers.image.version": "1.2.4"}}}
    ).encode()
    manifest = json.dumps({"config": {"digest": digest(config)}}).encode()
    descriptor = {"mediaType": MANIFEST_TYPE, "digest": digest(manifest)}
    entries = [None] if problem == "invalid_descriptor" else [descriptor]
    image_index = json.dumps({"mediaType": INDEX_TYPE, "manifests": entries}).encode()
    documents = {
        "manifests/release": image_index,
        "manifests/" + digest(manifest): manifest,
        "blobs/" + digest(config): b"{}" if problem == "changed_config" else config,
    }

    def document(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2/example-owner/dioptra/restapi/")
        return httpx.Response(200, content=documents[path])

    status, report = invoke(["labels", "restapi", "release"], document)
    assert status == 1
    assert report["error"]


def test_ambiguous_destination_404(public_key: Path, invoke: Invoke) -> None:
    """A generic 404 cannot establish that an immutable destination is free to write."""
    destination = TagDestination(public_key)

    def missing_repository(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/" + destination.tag):
            return httpx.Response(404, json={"errors": [{"code": "NAME_UNKNOWN"}]})
        return destination.response(request)

    status, report = invoke(destination.args, missing_repository, destination.command)
    assert status == 1
    assert report["error"]
    assert destination.writes == 0


def test_failed_writer_keeps_credentials_out_of_errors(
    public_key: Path, invoke: Invoke
) -> None:
    """A failed credentialed write must fail the command without exposing tool output."""
    destination = TagDestination(public_key)

    def denied(args: list[str]) -> tuple[int, str]:
        if args[0] == "crane":
            return 1, "credential-helper-output"
        return destination.command(args)

    status, report = invoke(destination.args, destination.response, denied)
    assert status == 1
    assert "crane" in report["error"]
    assert "credential-helper-output" not in report["error"]


@pytest.mark.parametrize(
    "command, missing",
    [
        (["verify", "restapi", "1.2.4"], "cosign"),
        (["classify", "1.2.4"], "cosign"),
        (
            ["tag", "restapi", digest(index("release")), "1.2.4-build1", "--dry-run"],
            "cosign",
        ),
        (["tag", "restapi", digest(index("release")), "1.2.4-build1"], "crane"),
    ],
)
def test_missing_tool_fails_before_registry_access(
    command: list[str],
    missing: str,
    registry_cli: ModuleType,
    tool_directory: Path,
    public_key: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report the missing executable even when contacting the registry is impossible."""
    (tool_directory / missing).unlink()

    def unexpected_client(**kwargs: Any) -> None:
        pytest.fail("Registry access began before checking the executable requirements")

    monkeypatch.setattr(httpx, "Client", unexpected_client)
    assert (
        registry_cli.main([*command, "--owner", OWNER, "--public-key", str(public_key)])
        == 1
    )
    output = capsys.readouterr()
    assert not output.out
    diagnostic = json.loads(output.err)["error"]
    assert missing in diagnostic and "PATH" in diagnostic


@pytest.mark.parametrize(
    "command",
    [
        ["classify", "1.2.4"],
        ["verify", "restapi", "1.2.4"],
        ["tag", "restapi", digest(index("release")), "1.2.4-build1", "--dry-run"],
    ],
)
def test_signing_commands_require_a_public_key(
    command: list[str],
    registry_cli: ModuleType,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Signature verification requires the caller to choose a trusted key explicitly."""
    with pytest.raises(SystemExit) as result:
        registry_cli.main([*command, "--owner", OWNER])
    assert result.value.code == 2
    assert "--public-key" in capsys.readouterr().err


@pytest.mark.parametrize("owner", [None, "", "-owner", "fork_owner", "ñ", "x" * 40])
def test_required_owner_validation(
    owner: str | None, registry_cli: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject a missing or invalid owner before attempting to read any tags.

    Args:
        owner: Invalid login or None to omit the option.
        registry_cli: Loaded registry command.
        capsys: Fixture for argparse diagnostics.
    """
    args = ["list-tags"]
    if owner is not None:
        args.append(f"--owner={owner}")
    with pytest.raises(SystemExit) as result:
        registry_cli.main(args)
    assert result.value.code == 2
    error = capsys.readouterr().err
    assert "--owner" in error
    assert ("required" if owner is None else "expected a GitHub login") in error


def test_key_path_must_identify_a_file(
    invoke: Invoke,
    tmp_path: Path,
) -> None:
    """A missing verification key fails before the requested tag is read."""

    def unexpected_request(request: httpx.Request) -> httpx.Response:
        pytest.fail("The command must check the supplied key before reading the index")

    missing_key = tmp_path / "missing.pub"
    status, report = invoke(
        ["verify", "restapi", "1.2.4", "--public-key", str(missing_key)],
        unexpected_request,
    )
    assert status == 1
    assert str(missing_key) in report["error"]


@pytest.mark.parametrize("output", ["invalid JSON", "{}", "[{}]"])
def test_unreadable_cosign_output_fails_classification(
    invoke: Invoke,
    public_key: Path,
    output: str,
) -> None:
    """Invalid verifier output prevents classification of a fully tagged build."""

    def unreadable_output(argv: list[str]) -> tuple[int, str]:
        return 0, output

    status, report = invoke(
        ["classify", "1.2.4", "--public-key", str(public_key)],
        classifiable_images,
        unreadable_output,
    )
    assert status == 1
    assert (
        "cosign" in report["error"].lower() or "verified signatures" in report["error"]
    )
