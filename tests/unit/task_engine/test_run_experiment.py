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

import json
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest
import yaml

ARTIFACT_PLUGIN = """
from dioptra.sdk.api.artifact import ArtifactTaskInterface


class TextArtifactTask(ArtifactTaskInterface):
    @staticmethod
    def serialize(working_dir, name, contents, *, extension):
        path = working_dir / f"{name}.{extension}"
        path.write_text(contents, encoding="utf-8")
        return path

    @staticmethod
    def deserialize(working_dir, path):
        return (working_dir / path).read_text(encoding="utf-8")

    @staticmethod
    def validation():
        return None
"""


def _write(workspace: Path, relative_path: str, text: str) -> Path:
    path = workspace / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _setup_experiment(workspace: Path) -> list[str]:
    _write(
        workspace,
        "plugins/greeting.py",
        """
from pathlib import Path

from dioptra.pyplugs import register


@register
def greet(word, count):
    greeting = (word + "!") * count
    Path("step.txt").write_text(greeting, encoding="utf-8")
    return greeting
""",
    )
    _write(workspace, "serialize/text_plugin/__init__.py", "")
    _write(workspace, "serialize/text_plugin/tasks.py", ARTIFACT_PLUGIN)
    _write(workspace, "deserialize/8_13/tasks.py", ARTIFACT_PLUGIN)
    _write(workspace, "artifact_tasks.json", "{}")
    _write(workspace, "artifact_parameters.json", "{}")
    _write(
        workspace,
        "experiment.yml",
        yaml.safe_dump(
            {
                "parameters": {"word": {"default": "hello"}, "count": {"default": 1}},
                "tasks": {
                    "greeting": {
                        "plugin": "greeting.greet",
                        "outputs": {"result": "string"},
                    }
                },
                "graph": {"greet": {"greeting": ["$word", "$count"]}},
                "artifact_outputs": {
                    "greeting": {
                        "contents": "$greet.result",
                        "task": {
                            "name": "TextArtifactTask",
                            "args": {"extension": "txt"},
                        },
                        "type": "string",
                    }
                },
            }
        ),
    )
    return [
        "experiment.yml",
        "artifact_tasks.json",
        "plugins",
        "serialize",
        "deserialize",
        "artifact_parameters.json",
    ]


@pytest.fixture
def experiment(tmp_path: Path) -> list[str]:
    return _setup_experiment(tmp_path)


def _require_input(workspace: Path) -> None:
    description = workspace / "experiment.yml"
    spec = yaml.safe_load(description.read_text(encoding="utf-8"))
    spec["artifact_inputs"] = {"staged": {"contents": "string"}}
    spec["graph"]["greet"]["greeting"][0] = "$staged.contents"
    description.write_text(yaml.safe_dump(spec), encoding="utf-8")
    _write(
        workspace,
        "artifact_parameters.json",
        json.dumps(
            {
                "staged": {
                    "artifact_id": 101,
                    "artifact_snapshot_id": 202,
                    "artifact_path": "run/path/input.txt",
                    "artifact_task": {
                        "plugin_id": 8,
                        "plugin_snapshot_id": 13,
                        "file_name": "tasks.py",
                        "task_name": "TextArtifactTask",
                        "outputs": [{"name": "contents"}],
                    },
                }
            }
        ),
    )


def _run(
    workspace: Path, args: list[str], *options: str, installed: bool = False
) -> subprocess.CompletedProcess[str]:
    if installed:
        name = "run-experiment.exe" if sys.platform == "win32" else "run-experiment"
        command = [str(Path(sysconfig.get_path("scripts")) / name)]
    else:
        command = [sys.executable, "-m", "dioptra.task_engine.run_experiment"]
    return subprocess.run(
        [*command, *args, *options],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _assert_output(
    workspace: Path, contents: str, snapshot_id: int = 0, task_id: int = 0
) -> None:
    output = workspace / "greeting.txt"
    assert output.read_text(encoding="utf-8") == contents
    assert json.loads((workspace / ".dioptra/artifacts.json").read_text()) == {
        "artifacts": [
            {
                "name": "greeting",
                "path": output.resolve().as_posix(),
                "task_plugin_snapshot_id": snapshot_id,
                "task_id": task_id,
            }
        ]
    }


@pytest.mark.parametrize(
    ("artifacts", "explicit", "installed"),
    [
        (".dioptra/artifacts", False, False),
        ("staged-inputs", True, False),
        (".dioptra/artifacts", False, True),
    ],
)
def test_serializes_with_staged_inputs(
    tmp_path: Path,
    experiment: list[str],
    artifacts: str,
    explicit: bool,
    installed: bool,
) -> None:
    _require_input(tmp_path)
    staged = _write(tmp_path, f"{artifacts}/101_202/input.txt", "staged")
    original = staged.read_bytes()
    options = ["--artifacts", artifacts] if explicit else []

    result = _run(tmp_path, experiment, *options, installed=installed)

    assert result.returncode == 0, result.stderr
    assert staged.read_bytes() == original
    assert list(staged.parent.iterdir()) == [staged]
    _assert_output(tmp_path, "staged!")


def test_serializes_without_staged_inputs(
    tmp_path: Path, experiment: list[str]
) -> None:
    # Metadata is optional per class and may contain unrelated fields.
    _write(
        tmp_path,
        "artifact_tasks.json",
        json.dumps(
            {
                "TextArtifactTask": {
                    "plugin_snapshot_id": 21,
                    "task_id": 34,
                    "task": "unrelated.module.DoesNotExist",
                }
            }
        ),
    )

    result = _run(tmp_path, experiment, "-P", "word=custom", "-P", "count=2")

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".dioptra/artifacts").exists()
    _assert_output(tmp_path, "custom!custom!", snapshot_id=21, task_id=34)


def test_missing_default_with_staged_input_required(
    tmp_path: Path, experiment: list[str]
) -> None:
    _require_input(tmp_path)

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert str(Path(".dioptra/artifacts")) in result.stderr
    assert not (tmp_path / ".dioptra/artifacts").exists()
    assert not (tmp_path / "greeting.txt").exists()
    assert not (tmp_path / ".dioptra/artifacts.json").exists()


@pytest.mark.parametrize(
    ("path", "message"),
    [("absent", "path does not exist"), ("experiment.yml", "path is not a directory")],
)
def test_invalid_explicit_artifact_directory(
    tmp_path: Path, experiment: list[str], path: str, message: str
) -> None:
    result = _run(tmp_path, experiment, "--artifacts", path)

    assert result.returncode == 2
    assert f"argument --artifacts: {message}: '{path}'" in result.stderr
    assert not (tmp_path / "step.txt").exists()


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("", "TextArtifactTask"),
        ("class TextArtifactTask: pass\n", "TextArtifactTask"),
        (
            "from dioptra.sdk.api.artifact import ArtifactTaskInterface\n"
            "class TextArtifactTask(ArtifactTaskInterface): pass\n",
            "serialize",
        ),
    ],
)
def test_missing_or_invalid_serializer(
    tmp_path: Path, experiment: list[str], definition: str, message: str
) -> None:
    _write(tmp_path, "serialize/text_plugin/tasks.py", definition)

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert message in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "greeting.txt").exists()


@pytest.mark.parametrize(
    ("filename", "contents", "message"),
    [
        ("artifact_tasks.json", "{", "invalid JSON"),
        ("artifact_tasks.json", "[]", "JSON object"),
        ("artifact_tasks.json", '{"TextArtifactTask": 2}', "JSON object"),
        ("artifact_tasks.json", '{"TextArtifactTask": {"task_id": true}}', "integer"),
        ("artifact_parameters.json", "null", "JSON object"),
        (
            "artifact_parameters.json",
            '{"staged": null}',
            "staged must be a JSON object",
        ),
    ],
)
def test_invalid_artifact_json(
    tmp_path: Path,
    experiment: list[str],
    filename: str,
    contents: str,
    message: str,
) -> None:
    _write(tmp_path, filename, contents)

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert filename in result.stderr
    assert message in result.stderr
    assert "Traceback" not in result.stderr


def test_workflow_without_artifact_outputs(
    tmp_path: Path, experiment: list[str]
) -> None:
    description = tmp_path / "experiment.yml"
    spec = yaml.safe_load(description.read_text(encoding="utf-8"))
    del spec["artifact_outputs"]
    description.write_text(yaml.safe_dump(spec), encoding="utf-8")
    _write(tmp_path, "serialize/text_plugin/tasks.py", "raise AssertionError('unused')")

    result = _run(tmp_path, experiment, "-P", "word=without_artifacts")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "step.txt").read_text(encoding="utf-8") == "without_artifacts!"
    assert not (tmp_path / ".dioptra").exists()


def test_missing_declared_artifact_metadata(
    tmp_path: Path, experiment: list[str]
) -> None:
    _require_input(tmp_path)
    _write(tmp_path, "artifact_parameters.json", "{}")

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert "artifact_parameters.json: missing staged inputs: staged" in result.stderr
    assert not (tmp_path / "step.txt").exists()


def test_missing_staged_artifact_file(tmp_path: Path, experiment: list[str]) -> None:
    _require_input(tmp_path)
    (tmp_path / ".dioptra/artifacts").mkdir(parents=True)

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert repr(str(Path(".dioptra/artifacts/101_202/input.txt"))) in result.stderr
    assert not (tmp_path / "greeting.txt").exists()


def test_duplicate_serializer_names(tmp_path: Path, experiment: list[str]) -> None:
    _write(tmp_path, "serialize/other.py", ARTIFACT_PLUGIN)

    result = _run(tmp_path, experiment)

    assert result.returncode == 1
    assert "duplicate serializer 'TextArtifactTask'" in result.stderr
    assert not (tmp_path / "greeting.txt").exists()
