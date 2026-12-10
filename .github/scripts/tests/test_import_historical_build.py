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
"""Exercise the historical import with original release evidence and a local registry substitute."""

import hashlib
import importlib.util
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
WORKFLOW = SCRIPTS.parent / "workflows" / "import-historical-build.yml"
VERSION = "1.3.0dev1"
TAG = f"{VERSION}-build1"
REVISION = "a" * 40
OTHER_DIGEST = "sha256:" + "b" * 64


@dataclass
class Registry:
    """Keep service state across invocations of the import command under test."""

    digests: dict[str, str]
    key: Path
    calls: list[tuple[str, ...]] = field(default_factory=list)
    numbered: dict[str, str] = field(default_factory=dict)

    def command(self, *args: str) -> dict[str, Any]:
        self.calls.append(args)
        if args[0] == "list-tags":
            assert args[1:] == ("--version", VERSION)
            tags: dict[str, list[str]] = {service: [] for service in self.digests}
            for service in self.numbered:
                tags[service].append(TAG)
            return {"tags": tags}

        if args[0] == "classify":
            assert args[1:] == (VERSION, "--build", "1", "--public-key", str(self.key))
            return {
                "builds": [
                    {
                        "tag": TAG,
                        "complete": self.numbered.keys() == self.digests.keys(),
                        "digests": self.numbered.copy(),
                        "missing": [],
                        "signature_failures": {},
                    }
                ]
            }

        command, service, reference, *options = args
        digest = self.digests[service]
        if command == "labels":
            assert reference == digest
            platforms = [
                {
                    "platform": {"architecture": arch},
                    "labels": {"org.opencontainers.image.revision": REVISION},
                }
                for arch in ("amd64", "arm64")
            ]
            return {"digest": digest, "platforms": platforms}
        if command == "verify":
            assert reference in (VERSION, digest)
            assert options == ["--public-key", str(self.key)]
            return {"reference": reference, "digest": digest}
        assert command == "tag" and reference == digest
        assert options == [TAG, "--public-key", str(self.key)]
        assert service not in self.numbered
        self.numbered[service] = digest
        return {"digest": digest, "tag": TAG, "action": "tagged"}


@pytest.fixture
def importer(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "historical", SCRIPTS / "import_historical_build.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def registry(tmp_path: Path) -> Registry:
    services = [
        "nginx",
        "mlflow-tracking",
        "restapi",
        "pytorch-cpu",
        "tensorflow2-cpu",
        "pytorch-gpu",
        "tensorflow2-gpu",
    ]
    digests = {
        service: "sha256:" + hashlib.sha256(service.encode()).hexdigest()
        for service in services
    }
    key = tmp_path / "caller key.pub"
    key.write_text("verification key")
    return Registry(digests, key)


@pytest.mark.parametrize("apply", [False, True])
def test_verify_before_writing(importer, registry, apply, capsys, monkeypatch):
    """Verify every source before writing any numbered tag.

    Preview and apply use identical source evidence. Each exact version and
    each immutable digest must verify with the caller's key, even on a preview.
    """

    def run(argv, **kwargs):
        """Check the owner and return the simulated registry response.

        Args:
            argv: Command line used to invoke the registry script.
            **kwargs: Subprocess options supplied by the importer.

        Returns:
            Successful subprocess result with registry JSON on standard output.
        """
        command, flag, owner, *args = argv[5:]
        assert (flag, owner) == ("--owner", "example-owner")
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(registry.command(command, *args)), ""
        )

    monkeypatch.setattr(importer, "release_revision", lambda version: REVISION)
    monkeypatch.setattr(importer.shutil, "which", lambda name: f"/tools/{name}")
    monkeypatch.setattr(importer.subprocess, "run", run)
    options = ["--apply"] if apply else []
    assert (
        importer.main(
            [
                "--registry-script",
                str(SCRIPTS / "registry.py"),
                "--owner",
                "example-owner",
                "--public-key",
                str(registry.key),
                "--version",
                VERSION,
                "--digests",
                json.dumps(registry.digests),
                *options,
            ]
        )
        == 0
    )
    first_write = next(
        (i for i, args in enumerate(registry.calls) if args[0] == "tag"),
        len(registry.calls),
    )
    preflight = registry.calls[:first_write]
    output = capsys.readouterr().out
    for service, digest in registry.digests.items():
        assert (
            "verify",
            service,
            VERSION,
            "--public-key",
            str(registry.key),
        ) in preflight
        assert (
            "verify",
            service,
            digest,
            "--public-key",
            str(registry.key),
        ) in preflight
        assert ("labels", service, digest) in preflight
        assert f"{service}:{TAG} at {digest}" in output
    assert registry.numbered == (registry.digests if apply else {})


@pytest.mark.parametrize("reference", ["version", "digest"])
def test_failed_signature_stops_writes(importer, registry, reference):
    """All signatures must verify before the first write.

    Inject a signature failure on the last service, after other services
    have passed, through either the exact tag or the immutable digest.
    """
    service = next(reversed(registry.digests))
    rejected = VERSION if reference == "version" else registry.digests[service]

    def bad_signature(*args):
        if args[:3] == ("verify", service, rejected):
            raise ValueError("Invalid signature")
        return registry.command(*args)

    with pytest.raises(ValueError, match="Invalid signature"):
        importer.import_build(
            bad_signature, VERSION, registry.digests, REVISION, str(registry.key), True
        )
    assert not registry.numbered


def test_exact_tag_moved(importer, registry):
    """A valid signature on a replacement image cannot establish release provenance.

    The exact version tag verifies successfully but returns a different digest
    from the original release job.
    """

    def moved_tag(*args):
        report = registry.command(*args)
        if args[:3] == ("verify", "restapi", VERSION):
            report["digest"] = OTHER_DIGEST
        return report

    with pytest.raises(ValueError, match="resolved to"):
        importer.import_build(
            moved_tag, VERSION, registry.digests, REVISION, str(registry.key), True
        )
    assert not registry.numbered


@pytest.mark.parametrize("problem", ["revision", "empty platforms", "labels digest"])
def test_invalid_platform_evidence(importer, registry, problem):
    """Require matching release revisions from every platform of the original index.

    An empty platform list, a second platform from another commit, or labels
    attached to a different digest must each prevent the import.
    """

    def changed_labels(*args):
        report = registry.command(*args)
        if args[:2] != ("labels", "tensorflow2-cpu"):
            return report
        if problem == "revision":
            report["platforms"][-1]["labels"]["org.opencontainers.image.revision"] = (
                "b" * 40
            )
        elif problem == "empty platforms":
            report["platforms"] = []
        else:
            report["digest"] = OTHER_DIGEST
        return report

    with pytest.raises(ValueError):
        importer.import_build(
            changed_labels, VERSION, registry.digests, REVISION, str(registry.key), True
        )
    assert not registry.numbered


@pytest.mark.parametrize("appears_during_verification", [False, True])
def test_any_numbered_tag_stops_import(importer, registry, appears_during_verification):
    """One reserved number on one service prevents all seven writes.

    This also covers a higher build number that appears during the source checks.
    """

    def with_number(*args):
        report = registry.command(*args)
        if args[0] == "list-tags":
            checked_source = any(call[0] == "verify" for call in registry.calls)
            if not appears_during_verification or checked_source:
                report["tags"]["restapi"] = [f"{VERSION}-build3"]
        return report

    with pytest.raises(ValueError, match="build3"):
        importer.import_build(
            with_number, VERSION, registry.digests, REVISION, str(registry.key), True
        )
    assert not registry.numbered


@pytest.mark.parametrize("problem", ["missing", "unknown"])
def test_incomplete_evidence(importer, registry, problem):
    """Reject a digest map that does not cover exactly the registry's services.

    A typo or an omitted service must be detected before the importer tags an image.
    """
    digests = registry.digests.copy()
    if problem == "missing":
        del digests["nginx"]
    else:
        digests["unknown"] = OTHER_DIGEST
    with pytest.raises(ValueError, match="digest for each service"):
        importer.import_build(
            registry.command, VERSION, digests, REVISION, str(registry.key), True
        )
    assert not registry.numbered


def test_changed_digest_after_tagging(importer, registry):
    """An unexpected destination digest stops further writes and blocks a blind retry.

    A registry write can take effect before its result is verified. The first
    numbered tag survives the failure and reserves the build number.
    """
    first = next(iter(registry.digests))

    def changed(*args):
        report = registry.command(*args)
        if args[0] == "tag":
            report["digest"] = OTHER_DIGEST
        return report

    with pytest.raises(ValueError, match="newly verified tag"):
        importer.import_build(
            changed, VERSION, registry.digests, REVISION, str(registry.key), True
        )
    assert set(registry.numbered) == {first}
    with pytest.raises(ValueError, match="already has numbered tags"):
        importer.import_build(
            registry.command,
            VERSION,
            registry.digests,
            REVISION,
            str(registry.key),
            True,
        )
    assert set(registry.numbered) == {first}


@pytest.mark.parametrize("problem", ["changed digest", "failed signature"])
def test_final_build_verification(importer, registry, problem):
    """Recheck the whole signed set after the last tag has been applied.

    One destination changes or loses its signature after its individual write
    succeeds. The workflow must report failure even though every tag was created.
    """

    def changed_after_writes(*args):
        report = registry.command(*args)
        if args[0] == "classify":
            build = report["builds"][0]
            if problem == "changed digest":
                build["digests"]["nginx"] = OTHER_DIGEST
            else:
                build["complete"] = False
                build["signature_failures"]["nginx"] = "invalid signature"
        return report

    with pytest.raises(ValueError, match="nginx"):
        importer.import_build(
            changed_after_writes,
            VERSION,
            registry.digests,
            REVISION,
            str(registry.key),
            True,
        )
    assert registry.numbered == registry.digests


@pytest.mark.parametrize(
    "digests",
    [
        "[]",
        "{}",
        '{"nginx": "sha256:123"}',
        f'{{"nginx":"{OTHER_DIGEST}", "nginx":"{OTHER_DIGEST}"}}',
    ],
)
def test_invalid_input_fails_locally(importer, registry, digests, monkeypatch, capsys):
    """Invalid JSON evidence must fail before the importer contacts the registry.

    A duplicate service would otherwise silently replace the first recorded digest.
    """
    monkeypatch.setattr(
        importer,
        "run_registry",
        lambda *args: pytest.fail("unexpected registry request"),
    )
    result = importer.main(
        [
            "--registry-script",
            str(SCRIPTS / "registry.py"),
            "--owner",
            "example-owner",
            "--public-key",
            str(registry.key),
            "--version",
            VERSION,
            "--digests",
            digests,
        ]
    )
    assert result == 1
    assert "digest" in capsys.readouterr().err.lower()


def test_exact_git_tag_revision(importer, tmp_path, monkeypatch):
    """Peel an annotated release tag and ignore a same-named branch.

    Import code runs from the trusted checkout, whose HEAD can
    differ from both the release commit and the branch named after the version.
    """
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
            text=True,
        ).strip()

    git("init", "-q")
    git("commit", "-qm", "first", "--allow-empty", "--no-gpg-sign")
    expected = git("rev-parse", "HEAD")
    git("tag", "-a", VERSION, "-m", "release", "--no-sign")
    git("commit", "-qm", "second", "--allow-empty", "--no-gpg-sign")
    git("branch", VERSION)
    assert importer.release_revision(VERSION) == expected
    with pytest.raises(ValueError, match="Git tag"):
        importer.release_revision("9.9.9")


@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_dispatch_uses_selected_mode(tmp_path, dry_run):
    """Execute the workflow shell with a substitute uv command.

    Preview is the default. Only an explicit live dispatch may pass --apply.
    The JSON input must reach the command as one argument.
    """
    workflow = yaml.safe_load(WORKFLOW.read_text())
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["dry_run"]["default"] is True
    steps = workflow["jobs"]["import"]["steps"]
    run = next(
        step["run"]
        for step in steps
        if step.get("name") == "Verify and import historical build"
    )
    executable = tmp_path / "uv"
    executable.write_text(
        "#!/bin/bash\n"
        "printf '%s\\n' \"$@\"\n"
        "while [[ $# -gt 0 ]]; do\n"
        '  if [[ $1 == --public-key ]]; then cp "$2" "$CAPTURED_KEY"; exit; fi\n'
        "  shift\n"
        "done\n"
        "exit 1\n"
    )
    executable.chmod(0o755)
    evidence = json.dumps({"nginx": OTHER_DIGEST}, indent=None)
    public_key = "-----BEGIN PUBLIC KEY-----\nexample\n-----END PUBLIC KEY-----"
    captured_key = tmp_path / "captured key"
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "OWNER": "example-owner",
        "DIOPTRA_PUBLIC_KEY": public_key,
        "CAPTURED_KEY": str(captured_key),
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "VERSION": VERSION,
        "DIGESTS": evidence,
        "DRY_RUN": dry_run,
    }
    result = subprocess.run(
        ["bash", "-eu", "-o", "pipefail", "-c", run],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    args = result.stdout.splitlines()
    assert args[args.index("--digests") + 1] == evidence
    assert args[args.index("--owner") + 1] == "example-owner"
    key_file = Path(args[args.index("--public-key") + 1])
    assert key_file.parent == tmp_path
    assert captured_key.read_text() == public_key
    assert not key_file.exists()
    assert args[args.index("--registry-script") + 1] == ".github/scripts/registry.py"
    assert ("--apply" in args) == (dry_run == "false")
