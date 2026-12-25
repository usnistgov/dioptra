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
import argparse
import json
import logging
import logging.config
from collections.abc import Iterable, Iterator
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, TextIO, Union

import yaml

import dioptra.task_engine.task_engine as task_engine
from dioptra.sdk.api.artifact import ArtifactTaskInterface
from dioptra.sdk.utilities.contexts import sys_path_dirs


class PathType(object):
    def __init__(self, type: Literal["file", "dir"] = "file"):
        self._type = type

    def __call__(self, input: str) -> Path:
        path = Path(input)
        if not path.exists():
            raise argparse.ArgumentTypeError(f"path does not exist: '{input}'")

        if self._type == "file" and not path.is_file():
            raise argparse.ArgumentTypeError(f"path is not a file: '{input}'")
        elif self._type == "dir" and not path.is_dir():
            raise argparse.ArgumentTypeError(f"path is not a directory: '{input}'")
        return path


def _parse_args() -> argparse.Namespace:
    """
    Set up and parse commandline parameters.
    """
    arg_parser = argparse.ArgumentParser(
        description="Read/process declarative experiment description",
    )

    arg_parser.add_argument(
        "file",
        type=argparse.FileType(mode="r", encoding="utf-8"),
        help="The declarative experiment file to read",
    )

    arg_parser.add_argument(
        "artifact_tasks",
        type=argparse.FileType(mode="r", encoding="utf-8"),
        help="JSON metadata keyed by serializer class name (use {} for no metadata)",
        default=".dioptra/serialize/artifact_tasks.json",
    )

    arg_parser.add_argument(
        "plugins",
        type=PathType(type="dir"),
        help="The location of the plugins folder.",
        default=".dioptra/plugins",
    )

    arg_parser.add_argument(
        "serialize",
        type=PathType(type="dir"),
        help="""
        The path to the artifact plugin tasks folder used during serialization  of
        produced artifacts.
        """,
        default=".dioptra/serialize",
    )

    arg_parser.add_argument(
        "deserialize",
        type=PathType(type="dir"),
        help="""
        The path to the artifact plugin tasks folder used during deserialization of
        produced artifacts.
        """,
        default=".dioptra/deserialize",
    )

    arg_parser.add_argument(
        "artifact_parameters",
        type=argparse.FileType(mode="r", encoding="utf-8"),
        help="The location of the artifact parameters file.",
        default="artifact_parameters.json",
    )

    arg_parser.add_argument(
        "--artifacts",
        type=PathType(type="dir"),
        metavar="DIR",
        default=Path(".dioptra/artifacts"),
        help=(
            "Directory containing staged artifact inputs. Default: %(default)s. "
            "The default directory is needed only when artifact inputs are provided."
        ),
    )

    arg_parser.add_argument(
        "-P",
        help="""
        Assign values to task graph global parameters.  Values must be of the
        form <name>=<value>.  This option can be repeated.
        """,
        action="append",
        metavar="name=value",
    )

    arg_parser.add_argument(
        "-l",
        "--log-level",
        help="""
        Set the logging level.  "all" is a special setting which causes logging
        from all modules to display at the debug level, in addition to this
        application.  This can result in a lot of logging noise.
        Default: %(default)s
        """,
        choices=["all", "debug", "info", "warning", "error", "critical"],
        default="info",
    )

    return arg_parser.parse_args()


def _setup_logging(log_level: Union[int, str] = logging.INFO) -> None:
    """
    Set up logging.

    Args:
        log_level: The logging level to use.  May be one of the integer log
            level constants or names recognized by the logging module, or
            "all".
    """

    if isinstance(log_level, str):
        log_level = log_level.upper()

    config = {
        "version": 1,
        "formatters": {
            "fmt": {
                # Uniform width, so we get nice alignment, with enough room for
                # the word "critical".
                "format": "[%(levelname)8s] %(message)s"
            }
        },
        "handlers": {"stream": {"class": "logging.StreamHandler", "formatter": "fmt"}},
        "disable_existing_loggers": False,
    }

    logger_config: dict[str, Any] = {"handlers": ["stream"]}

    # Set the logging config on the root logger if "ALL", else just on
    # the task_graph module.
    if log_level == "ALL":
        logger_config["level"] = "DEBUG"
        config["root"] = logger_config
    else:
        logger_config["level"] = log_level
        config["loggers"] = {"dioptra.task_engine": logger_config}

    logging.config.dictConfig(config)


def _cmdline_params_to_map(params: Iterable[str]) -> dict[str, str]:
    """
    Convert global parameters given on the commandline in <name>=<value>
    format, into a mapping from name to value.  Values are run through a YAML
    evaluation so that there is more flexibility in terms of value types, than
    just using strings.  If an equals sign and value are missing (e.g. it is
    just <name>), this is treated the same as <name>=true.  If the format is
    =<value> this is an error: a parameter name is required.  If the format is
    <name>= this is not an error: the value is the empty string.

    Args:
        params: The commandline parameters defining global experiment
            parameters, as collected by argparse.

    Returns:
        A mapping from name (string) to value (some python type)
    """
    param_value: Any
    param_map = {}

    if params:
        for param in params:
            equals_idx = param.find("=")

            if equals_idx == 0:
                raise ValueError("Global parameter names must not be empty: " + param)

            elif equals_idx < 0:
                # No equals sign: treat this as setting a "true" value.
                param_name = param
                param_value = True

            else:
                param_name = param[:equals_idx]
                param_value = param[equals_idx + 1 :]

                # run a yaml evaluation to try to convert the value to some
                # Python type which is more specialized than a string.
                param_value = yaml.safe_load(param_value)

            param_map[param_name] = param_value

    return param_map


def _load_json_object(source: TextIO) -> dict[str, Any]:
    try:
        data = json.load(source)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source.name}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{source.name}: expected a JSON object")
    return data


def _output_task_names(outputs: Any) -> set[str]:
    if outputs is None:
        return set()
    if not isinstance(outputs, dict):
        raise ValueError("artifact_outputs must be a mapping")
    names = set()
    for output_name, output in outputs.items():
        task = output.get("task") if isinstance(output, dict) else None
        name = task.get("name") if isinstance(task, dict) else None
        if not isinstance(name, str) or not name:
            raise ValueError(f"artifact output {output_name!r} needs a task name")
        names.add(name)
    return names


def _serializer_modules(directory: Path) -> Iterator[ModuleType]:
    directory = directory.resolve()
    with sys_path_dirs(dirs=(str(directory),)):
        for path in sorted(directory.rglob("*.py")):
            parts = path.relative_to(directory).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if not parts or not all(part.isidentifier() for part in parts):
                continue
            if not path.resolve().is_relative_to(directory):
                raise ValueError(f"serializer file is outside {directory}: {path}")

            # Only files in the explicitly selected plugin directory define import names.
            name = ".".join(parts)
            try:
                module = import_module(name)
            except (ImportError, SyntaxError) as exc:
                raise ValueError(
                    f"could not load serializer module {path}: {exc}"
                ) from exc
            origin = getattr(module, "__file__", None)
            if not origin or Path(origin).resolve() != path.resolve():
                raise ValueError(f"serializer module {name!r} did not load from {path}")
            yield module


def _metadata_id(metadata: dict[str, Any], task: str, field: str, source: str) -> int:
    value = metadata.get(field, 0)
    if type(value) is not int:
        raise ValueError(f"{source}: {task}.{field} must be an integer")
    return value


def _build_artifact_tasks(
    directory: Path, names: set[str], source: TextIO
) -> dict[str, task_engine.ArtifactTaskEntry]:
    metadata = _load_json_object(source)
    entries: dict[str, task_engine.ArtifactTaskEntry] = {}
    if not names:
        return entries

    for module in _serializer_modules(directory):
        for name in names.intersection(vars(module)):
            task = vars(module)[name]
            if not (
                isinstance(task, type)
                and issubclass(task, ArtifactTaskInterface)
                and task.__module__ == module.__name__
                and task.__name__ == name
            ):
                continue
            if name in entries:
                raise ValueError(f"duplicate serializer {name!r} in {directory}")
            if (
                not callable(task.serialize)
                or task.serialize is ArtifactTaskInterface.serialize
            ):
                raise ValueError(f"serializer {name!r} must implement serialize()")

            task_metadata = metadata.get(name, {})
            if not isinstance(task_metadata, dict):
                raise ValueError(
                    f"{source.name}: {name} metadata must be a JSON object"
                )
            entries[name] = task_engine.ArtifactTaskEntry(
                task=task,
                plugin_snapshot_id=_metadata_id(
                    task_metadata, name, "plugin_snapshot_id", source.name
                ),
                task_id=_metadata_id(task_metadata, name, "task_id", source.name),
            )

    if missing := names - entries.keys():
        raise ValueError(
            f"no ArtifactTaskInterface serializer in {directory} for: "
            + ", ".join(sorted(missing))
        )
    return entries


def main() -> None:
    args = _parse_args()
    _setup_logging(args.log_level)

    try:
        with args.file, args.artifact_tasks, args.artifact_parameters:
            experiment_desc = yaml.safe_load(args.file)
            if not isinstance(experiment_desc, dict):
                raise ValueError(f"{args.file.name}: expected a YAML mapping")
            artifact_parameters = _load_json_object(args.artifact_parameters)
            artifact_inputs = experiment_desc.get("artifact_inputs", {})
            if not isinstance(artifact_inputs, dict):
                raise ValueError(f"{args.file.name}: artifact_inputs must be a mapping")
            if missing := artifact_inputs.keys() - artifact_parameters.keys():
                names = ", ".join(sorted(missing))
                raise ValueError(
                    f"{args.artifact_parameters.name}: missing staged inputs: {names}"
                )
            for name, parameter in artifact_parameters.items():
                if not isinstance(parameter, dict):
                    raise ValueError(
                        f"{args.artifact_parameters.name}: {name} must be a JSON object"
                    )
            if artifact_parameters and not args.artifacts.is_dir():
                raise ValueError(
                    f"staged artifact directory does not exist: {args.artifacts}"
                )

            outputs = experiment_desc.get("artifact_outputs")
            artifact_tasks = _build_artifact_tasks(
                args.serialize, _output_task_names(outputs), args.artifact_tasks
            )

        if outputs is not None:
            # The engine writes its manifest here even if the staged inputs live elsewhere.
            Path(".dioptra").mkdir(exist_ok=True)

        task_engine.run_experiment(
            experiment_desc=experiment_desc,
            global_parameters=_cmdline_params_to_map(args.P),
            artifact_parameters=artifact_parameters,
            artifacts_dir=args.artifacts,
            artifact_tasks=artifact_tasks,
            deserialize_dir=args.deserialize,
            serialize_dir=args.serialize,
            plugins_dir=args.plugins,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise SystemExit(f"run-experiment: {exc}") from None


if __name__ == "__main__":
    main()
