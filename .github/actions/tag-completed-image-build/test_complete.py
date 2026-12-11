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
"""Verify completion behavior with a local substitute for the registry CLI."""

import importlib.util
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SERVICES = (
    "nginx",
    "mlflow-tracking",
    "restapi",
    "pytorch-cpu",
    "tensorflow2-cpu",
    "pytorch-gpu",
    "tensorflow2-gpu",
)
DIGESTS = {service: f"sha256:{number:064x}" for number, service in enumerate(SERVICES)}
OTHER_DIGESTS = {
    service: f"sha256:{number:064x}" for number, service in enumerate(SERVICES, 10)
}
STARTED = "2026-12-09T13:00:00Z"
EARLIER = "2026-12-09T12:00:00Z"
KEY = Path("release key.pub")
VERSION = "1.2.4"


@dataclass
class Registry:
    """Represent tagged indexes, platform times, and CLI operations in one test.

    Attributes:
        images: Digests keyed by service and tag.
        times: Creation times of platforms on services with overriding timestamps.
        operations: Captured registry subcommands and their arguments.
        key: Expected public key file path.
    """

    images: dict[tuple[str, str], str] = field(default_factory=dict)
    times: dict[str, list[str]] = field(default_factory=dict)
    operations: list[tuple[str, ...]] = field(default_factory=list)
    key: Path = KEY

    def seed(self, tag: str, digests: dict[str, str]) -> None:
        """Supply an existing numbered tag on the given services.

        Args:
            tag: Registry tag to add to the test inventory.
            digests: Existing digest on each selected service.
        """
        self.images.update(
            {(service, tag): digest for service, digest in digests.items()}
        )

    def command(self, *args: str) -> dict[str, Any]:
        """Return registry evidence and simulate tag changes only outside a dry run.

        Args:
            *args: Registry command followed by its arguments.

        Returns:
            A JSON-compatible response for the command.
        """
        self.operations.append(args)
        if args[0] == "list-tags":
            return {
                "repositories": {
                    service: f"registry.test/{service}" for service in SERVICES
                },
                "tags": {
                    service: [
                        tag
                        for name, tag in self.images
                        if name == service and "-build" in tag
                    ]
                    for service in SERVICES
                },
            }
        if args[0] == "resolve":
            service, tag = args[1:]
            return {"digest": self.images[service, tag]}
        if args[0] == "labels":
            service, tag = args[1:]
            return {
                "digest": self.images[service, tag],
                "platforms": [
                    {"labels": {"org.opencontainers.image.created": created}}
                    for created in self.times.get(service, [EARLIER])
                ],
            }
        command, service, digest, tag, *options = args
        assert command == "tag"
        assert options[:2] == ["--public-key", str(self.key)]
        if "--dry-run" in options:
            return {"action": "would_tag"}
        self.images[service, tag] = digest
        return {"action": "tagged"}

    def applied(self) -> list[tuple[str, ...]]:
        """Select tag operations from the captured CLI calls.

        Returns:
            Ordered tag calls, including previews.
        """
        return [args for args in self.operations if args[0] == "tag"]


@pytest.fixture
def completion() -> ModuleType:
    """Load the action's CLI script by path.

    Returns:
        The loaded script module.
    """
    spec = importlib.util.spec_from_file_location(
        "complete", Path(__file__).with_name("complete.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("present_count", [1, len(SERVICES)])
def test_retry_reuses_number(completion: ModuleType, present_count: int) -> None:
    """Keep the same number both mid-write and after a completed tagging attempt.

    Even one matching tag identifies a retry. The action must bring every service
    to that number before attempting any alias.

    Args:
        completion: Loaded completion action script.
        present_count: Number of services already carrying the same build tag.
    """
    registry = Registry()
    registry.seed(
        "1.2.4-build1",
        {service: DIGESTS[service] for service in SERVICES[:present_count]},
    )

    outcome = completion.complete(
        registry.command, VERSION, DIGESTS, completion.timestamp(STARTED), KEY, False
    )

    assert (outcome.result, outcome.build_number) == ("reused", 1)
    actions = registry.applied()
    assert {action[3] for action in actions[: len(SERVICES)]} == {"1.2.4-build1"}
    assert {action[1] for action in actions[: len(SERVICES)]} == set(SERVICES)
    assert {action[3] for action in actions[len(SERVICES) :]} == {
        VERSION,
        "1.2",
        "1",
        "latest",
    }
    assert all(
        registry.images[service, "1.2.4-build1"] == DIGESTS[service]
        for service in SERVICES
    )


def test_older_retry_preserves_aliases(completion: ModuleType) -> None:
    """Repair an earlier build without moving aliases away from a later build.

    Retries reuse their original immutable number even after a higher numbered
    build completes and owns the version's moving aliases.

    Args:
        completion: Loaded completion action script.
    """
    registry = Registry()
    registry.seed("1.2.4-build1", {"nginx": DIGESTS["nginx"]})
    registry.seed("1.2.4-build2", OTHER_DIGESTS)
    registry.seed(VERSION, OTHER_DIGESTS)

    outcome = completion.complete(
        registry.command, VERSION, DIGESTS, completion.timestamp(STARTED), KEY, False
    )

    assert (outcome.result, outcome.build_number) == ("reused", 1)
    assert {args[3] for args in registry.applied()} == {"1.2.4-build1"}
    assert registry.images["nginx", VERSION] == OTHER_DIGESTS["nginx"]


def test_conflicting_partial_build_stops_before_writes(completion: ModuleType) -> None:
    """Reject a retry whose number already identifies a different service digest.

    When one service matches and another conflicts, validate the whole numbered
    tag before attempting to fill any of its missing services.

    Args:
        completion: Loaded completion action script.
    """
    registry = Registry()
    registry.seed(
        "1.2.4-build1", {"nginx": DIGESTS["nginx"], "restapi": OTHER_DIGESTS["restapi"]}
    )

    with pytest.raises(ValueError, match="conflicting service digest"):
        completion.complete(
            registry.command,
            VERSION,
            DIGESTS,
            completion.timestamp(STARTED),
            KEY,
            False,
        )

    assert registry.applied() == []


def test_started_before_latest_platform_refuses(completion: ModuleType) -> None:
    """Use the latest platform time across the complete build when checking order.

    One platform is fractionally newer than the candidate run after converting
    its UTC offset. No numbered tag or alias can move for the refused run.

    Args:
        completion: Loaded completion action script.
    """
    registry = Registry()
    registry.seed("1.2.4-build1", OTHER_DIGESTS)
    registry.times["restapi"] = [EARLIER, "2026-12-09T08:00:00.000000001-05:00"]

    outcome = completion.complete(
        registry.command, VERSION, DIGESTS, completion.timestamp(STARTED), KEY, False
    )

    assert (outcome.result, outcome.build_number) == ("refused", None)
    assert registry.applied() == []


@pytest.mark.parametrize(("partial_number", "expected"), [(None, 2), (3, 4)])
def test_number_after_inventory(
    completion: ModuleType, partial_number: int | None, expected: int
) -> None:
    """Assign the next number after all previously applied build tags.

    An imported build supplies the initial number. A later tag on even one
    service consumes that number, so an unrelated run must advance past it.

    Args:
        completion: Loaded completion action script.
        partial_number: Number on a partially tagged unrelated build, if any.
        expected: Number the candidate should receive.
    """
    registry = Registry()
    registry.seed("1.2.4-build1", OTHER_DIGESTS)
    if partial_number is not None:
        registry.seed(
            f"1.2.4-build{partial_number}", {"restapi": OTHER_DIGESTS["restapi"]}
        )

    outcome = completion.complete(
        registry.command, VERSION, DIGESTS, completion.timestamp(STARTED), KEY, False
    )

    assert (outcome.result, outcome.build_number) == ("new", expected)
    assert all(
        registry.images[service, f"1.2.4-build{expected}"] == DIGESTS[service]
        for service in SERVICES
    )


@pytest.mark.parametrize(
    ("version", "other_version", "other_complete", "aliases"),
    [
        (VERSION, "1.2.3", True, {VERSION, "1.2", "1", "latest"}),
        (VERSION, "1.2.5", True, {VERSION}),
        (VERSION, "1.10.0", True, {VERSION, "1.2"}),
        (VERSION, "2.0.0", True, {VERSION, "1.2", "1"}),
        (VERSION, "2.0.0", False, {VERSION, "1.2", "1", "latest"}),
        (VERSION, "2.0.0dev1", True, {VERSION, "1.2", "1", "latest"}),
        ("1.3.0dev1", VERSION, True, {"1.3.0dev1"}),
    ],
)
def test_alias_eligibility(
    completion: ModuleType,
    version: str,
    other_version: str,
    other_complete: bool,
    aliases: set[str],
) -> None:
    """Move each stable alias only for the highest complete version in its series.

    Major, minor and latest aliases each compare their own series numerically.
    Partial and development builds cannot displace stable aliases.

    Args:
        completion: Loaded completion action script.
        version: Version the candidate would complete.
        other_version: Version already present in the registry.
        other_complete: Whether the registry has every service for the other version.
        aliases: Expected moving tags for the candidate.
    """
    registry = Registry()
    digests = OTHER_DIGESTS if other_complete else {"restapi": OTHER_DIGESTS["restapi"]}
    registry.seed(f"{other_version}-build1", digests)

    outcome = completion.complete(
        registry.command, version, DIGESTS, completion.timestamp(STARTED), KEY, False
    )

    assert (outcome.result, outcome.build_number) == ("new", 1)
    assert {args[3] for args in registry.applied()} == aliases | {f"{version}-build1"}


@pytest.mark.parametrize(
    "invalid",
    [{"restapi": DIGESTS["restapi"]}, DIGESTS | {"extra": DIGESTS["restapi"]}],
)
def test_service_set_must_match_registry(
    completion: ModuleType, invalid: dict[str, str]
) -> None:
    """Reject missing or extra service names before a tag can change.

    The inventory is the authority for the service names the submitted set must
    contain, even if every supplied value is a syntactically valid digest.

    Args:
        completion: Loaded completion action script.
        invalid: Digests object with services missing or added.
    """
    registry = Registry()

    with pytest.raises(ValueError, match="Expected exactly the registered services"):
        completion.complete(
            registry.command,
            VERSION,
            invalid,
            completion.timestamp(STARTED),
            KEY,
            False,
        )

    assert registry.applied() == []


def test_dry_run_only_previews(completion: ModuleType) -> None:
    """Check proposed writes through the shared CLI's dry-run mode.

    Every numbered and moving tag receives a preview request. The registry's
    initial tag state remains identical after the action reports the new number.

    Args:
        completion: Loaded completion action script.
    """
    registry = Registry()
    registry.seed("1.2.4-build1", OTHER_DIGESTS)
    before = registry.images.copy()

    outcome = completion.complete(
        registry.command, VERSION, DIGESTS, completion.timestamp(STARTED), KEY, True
    )

    assert (outcome.result, outcome.build_number) == ("new", 2)
    assert registry.images == before
    assert {args[3] for args in registry.applied()} == {
        "1.2.4-build2",
        VERSION,
        "1.2",
        "1",
        "latest",
    }
    assert all(args[-1] == "--dry-run" for args in registry.applied())


@pytest.mark.parametrize(
    ("result", "number", "expected_number", "new_build"),
    [
        ("new", 2, "2", "true"),
        ("reused", 1, "1", "false"),
        ("refused", None, "", "false"),
    ],
)
def test_step_outputs(
    completion: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    result: str,
    number: int | None,
    expected_number: str,
    new_build: str,
) -> None:
    """Expose an empty refused number and a true flag only for new allocations.

    Composite callers read the same three output values that the local CLI
    reports. A refused result uses an empty build number on the output file.

    Args:
        completion: Loaded completion action script.
        tmp_path: Directory for the simulated GitHub step output file.
        monkeypatch: Fixture for the GitHub output path.
        capsys: Fixture for the CLI output.
        result: Outcome to publish.
        number: Number allocated by completion, if any.
        expected_number: Expected build number as a step output string.
        new_build: Expected boolean step output string.
    """
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    completion.report_outcome(completion.Outcome(result, number))

    expected = {
        "result": result,
        "build-number": expected_number,
        "new-build": new_build,
    }
    assert (
        dict(line.split("=", 1) for line in output.read_text().splitlines()) == expected
    )
    assert json.loads(capsys.readouterr().out) == expected


def test_applied_tag_reports_readback_timing(
    completion: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    """Expose successful readback timing in the completion job log.

    The substituted registry reports a write that needed three reads. The
    completion output includes the tag, digest, elapsed time and read count
    so maintainers can measure visibility delays in successful runs.

    Args:
        completion: Loaded completion action script.
        capsys: Fixture for the completion output.
    """
    digest = DIGESTS["nginx"]

    def registry(*args: str) -> dict[str, Any]:
        assert args[:4] == ("tag", "nginx", digest, VERSION)
        return {"action": "tagged", "readback": {"elapsed_seconds": 10.2, "reads": 3}}

    completion.apply_tags(registry, {"nginx": digest}, [VERSION], KEY, False)

    assert capsys.readouterr().err == (
        f"nginx:{VERSION} tagged {digest} (readback in 10.200s after 3 reads)\n"
    )


def test_cli_forwards_owner(
    completion: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass the supplied owner on inventory, label, digest and tag commands.

    Args:
        completion: Loaded completion action script.
        tmp_path: Directory for the simulated registry script and verification key.
        monkeypatch: Fixture for local tool and subprocess substitutes.
    """
    registry_script = tmp_path / "registry.py"
    registry_script.touch()
    key = tmp_path / "key.pub"
    key.touch()
    registry = Registry(key=key)
    registry.seed(f"{VERSION}-build1", OTHER_DIGESTS)
    owner = "example-owner"

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Check the owner and return the simulated result for the subcommand.

        Args:
            argv: Command line used to invoke the registry script.
            **kwargs: Subprocess options supplied by the action.

        Returns:
            Successful subprocess result with registry JSON on standard output.
        """
        command, flag, supplied_owner, *args = argv[5:]
        assert (flag, supplied_owner) == ("--owner", owner)
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(registry.command(command, *args)), ""
        )

    monkeypatch.setattr(completion.shutil, "which", lambda name: f"/tools/{name}")
    monkeypatch.setattr(completion.subprocess, "run", run)
    assert (
        completion.main(
            [
                "--registry-script",
                str(registry_script),
                "--owner",
                owner,
                "--version",
                VERSION,
                "--digests",
                json.dumps(DIGESTS),
                "--started-at",
                STARTED,
                "--public-key",
                str(key),
                "--dry-run",
            ]
        )
        == 0
    )
    assert {args[0] for args in registry.operations} == {
        "list-tags",
        "labels",
        "resolve",
        "tag",
    }


@pytest.mark.parametrize(
    ("missing", "dry_run"), [("uv", True), ("cosign", True), ("crane", False)]
)
def test_missing_tool_has_actionable_error(
    completion: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: str,
    dry_run: bool,
) -> None:
    """Report a missing executable before starting the shared registry CLI.

    Each tool used by the selected mode has a dedicated availability check,
    even though the action reaches Cosign and crane through the registry script.

    Args:
        completion: Loaded completion action script.
        monkeypatch: Fixture that substitutes the executable lookup.
        capsys: Fixture for the command's diagnostics.
        missing: Name of the unavailable executable.
        dry_run: Mode to use when checking required executables.
    """

    def which(tool: str) -> str | None:
        """Simulate executable lookup for this case.

        Args:
            tool: Executable whose availability is checked.

        Returns:
            A placeholder path for available tools or None for the missing tool.
        """
        return None if tool == missing else f"/test/bin/{tool}"

    monkeypatch.setattr(completion.shutil, "which", which)

    status = completion.main(
        [
            "--registry-script",
            "registry.py",
            "--owner",
            "example-owner",
            "--version",
            VERSION,
            "--digests",
            json.dumps(DIGESTS),
            "--started-at",
            STARTED,
            "--public-key",
            str(KEY),
            "--dry-run",
            str(dry_run).lower(),
        ]
    )

    assert status == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == f"Image build completion failed: Required executable missing from PATH: {missing}\n"
    )
