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
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.restapi.db import models

expected_outputs = {}

expected_outputs["sample_test_real_world.py"] = [
    {
        "name": "load_dataset",
        "inputs": [
            {"name": "ep_seed", "type": "integer", "required": False},
            {"name": "training_dir", "type": "string", "required": False},
            {"name": "testing_dir", "type": "string", "required": False},
            {"name": "subsets", "type": "list_str", "required": False},
            {"name": "image_size", "type": "tuple_int_int_int", "required": False},
            {"name": "rescale", "type": "number", "required": False},
            {"name": "validation_split", "type": "optional_float", "required": False},
            {"name": "batch_size", "type": "integer", "required": False},
            {"name": "label_mode", "type": "string", "required": False},
            {"name": "shuffle", "type": "boolean", "required": False},
        ],
        "outputs": [{"name": "output", "type": "directoryiterator"}],
        "missing_types": [
            {"name": "list_str", "description": "List[str]"},
            {
                "name": "tuple_int_int_int",
                "description": "Tuple[int, int, int]",
            },
            {"name": "optional_float", "description": "Optional[float]"},
            {"name": "directoryiterator", "description": "DirectoryIterator"},
        ],
    },
    {
        "name": "create_model",
        "inputs": [
            {"name": "dataset", "type": "directoryiterator", "required": False},
            {"name": "model_architecture", "type": "string", "required": False},
            {"name": "input_shape", "type": "tuple_int_int_int", "required": False},
            {"name": "loss", "type": "string", "required": False},
            {"name": "learning_rate", "type": "number", "required": False},
            {"name": "optimizer", "type": "string", "required": False},
            {"name": "metrics_list", "type": "list_dict_str_any", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "directoryiterator", "description": "DirectoryIterator"},
            {
                "name": "tuple_int_int_int",
                "description": "Tuple[int, int, int]",
            },
            {
                "name": "list_dict_str_any",
                "description": "List[Dict[str, Any]]",
            },
        ],
    },
    {
        "name": "load_model",
        "inputs": [
            {"name": "model_name", "type": "str_none", "required": False},
            {"name": "model_version", "type": "int_none", "required": False},
            {"name": "imagenet_preprocessing", "type": "boolean", "required": False},
            {"name": "art", "type": "boolean", "required": False},
            {"name": "image_size", "type": "any", "required": False},
            {
                "name": "classifier_kwargs",
                "type": "optional_dict_str_any",
                "required": False,
            },
        ],
        "outputs": [],
        "missing_types": [
            {"name": "str_none", "description": "str | None"},
            {"name": "int_none", "description": "int | None"},
            {
                "name": "optional_dict_str_any",
                "description": "Optional[Dict[str, Any]]",
            },
        ],
    },
    {
        "name": "train",
        "inputs": [
            {"name": "estimator", "type": "any", "required": True},
            {"name": "x", "type": "any", "required": False},
            {"name": "y", "type": "any", "required": False},
            {"name": "callbacks_list", "type": "list_dict_str_any", "required": False},
            {"name": "fit_kwargs", "type": "optional_dict_str_any", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {
                "name": "list_dict_str_any",
                "description": "List[Dict[str, Any]]",
            },
            {
                "name": "optional_dict_str_any",
                "description": "Optional[Dict[str, Any]]",
            },
        ],
    },
    {
        "name": "save_artifacts_and_models",
        "inputs": [
            {"name": "artifacts", "type": "list_dict_str_any", "required": False},
            {"name": "models", "type": "list_dict_str_any", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {
                "name": "list_dict_str_any",
                "description": "List[Dict[str, Any]]",
            }
        ],
    },
    {
        "name": "load_artifacts_for_job",
        "inputs": [
            {"name": "job_id", "type": "string", "required": True},
            {"name": "files", "type": "list_str_path", "required": False},
            {"name": "extract_files", "type": "list_str_path", "required": False},
        ],
        "outputs": [],
        "missing_types": [{"name": "list_str_path", "description": "List[str | Path]"}],
    },
    {
        "name": "load_artifacts",
        "inputs": [
            {"name": "artifact_ids", "type": "list_int", "required": False},
            {"name": "extract_files", "type": "list_str_path", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "list_int", "description": "List[int]"},
            {"name": "list_str_path", "description": "List[str | Path]"},
        ],
    },
    {
        "name": "attack_fgm",
        "inputs": [
            {"name": "dataset", "type": "any", "required": True},
            {"name": "adv_data_dir", "type": "union_str_path", "required": True},
            {"name": "classifier", "type": "any", "required": True},
            {"name": "distance_metrics", "type": "list_dict_str_str", "required": True},
            {"name": "batch_size", "type": "integer", "required": False},
            {"name": "eps", "type": "number", "required": False},
            {"name": "eps_step", "type": "number", "required": False},
            {"name": "minimal", "type": "boolean", "required": False},
            {"name": "norm", "type": "union_int_float_str", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "union_str_path", "description": "Union[str, Path]"},
            {
                "name": "list_dict_str_str",
                "description": "List[Dict[str, str]]",
            },
            {
                "name": "union_int_float_str",
                "description": "Union[int, float, str]",
            },
        ],
    },
    {
        "name": "attack_patch",
        "inputs": [
            {"name": "data_flow", "type": "any", "required": True},
            {"name": "adv_data_dir", "type": "union_str_path", "required": True},
            {"name": "model", "type": "any", "required": True},
            {"name": "patch_target", "type": "integer", "required": True},
            {"name": "num_patch", "type": "integer", "required": True},
            {"name": "num_patch_samples", "type": "integer", "required": True},
            {"name": "rotation_max", "type": "number", "required": True},
            {"name": "scale_min", "type": "number", "required": True},
            {"name": "scale_max", "type": "number", "required": True},
            {"name": "learning_rate", "type": "number", "required": True},
            {"name": "max_iter", "type": "integer", "required": True},
            {"name": "patch_shape", "type": "tuple", "required": True},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "union_str_path", "description": "Union[str, Path]"},
            {"name": "tuple", "description": "Tuple"},
        ],
    },
    {
        "name": "augment_patch",
        "inputs": [
            {"name": "data_flow", "type": "any", "required": True},
            {"name": "adv_data_dir", "type": "union_str_path", "required": True},
            {"name": "patch_dir", "type": "union_str_path", "required": True},
            {"name": "model", "type": "any", "required": True},
            {"name": "patch_shape", "type": "tuple", "required": True},
            {"name": "distance_metrics", "type": "list_dict_str_str", "required": True},
            {"name": "batch_size", "type": "integer", "required": False},
            {"name": "patch_scale", "type": "number", "required": False},
            {"name": "rotation_max", "type": "number", "required": False},
            {"name": "scale_min", "type": "number", "required": False},
            {"name": "scale_max", "type": "number", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "union_str_path", "description": "Union[str, Path]"},
            {"name": "tuple", "description": "Tuple"},
            {
                "name": "list_dict_str_str",
                "description": "List[Dict[str, str]]",
            },
        ],
    },
    {
        "name": "model_metrics",
        "inputs": [
            {"name": "classifier", "type": "any", "required": True},
            {"name": "dataset", "type": "any", "required": True},
        ],
        "outputs": [],
        "missing_types": [],
    },
    {
        "name": "prediction_metrics",
        "inputs": [
            {"name": "y_true", "type": "np_ndarray", "required": True},
            {"name": "y_pred", "type": "np_ndarray", "required": True},
            {"name": "metrics_list", "type": "list_dict_str_str", "required": True},
            {"name": "func_kwargs", "type": "dict_str_dict_str_any", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "np_ndarray", "description": "np.ndarray"},
            {
                "name": "list_dict_str_str",
                "description": "List[Dict[str, str]]",
            },
            {
                "name": "dict_str_dict_str_any",
                "description": "Dict[str, Dict[str, Any]]",
            },
        ],
    },
    {
        "name": "augment_data",
        "inputs": [
            {"name": "dataset", "type": "any", "required": True},
            {"name": "def_data_dir", "type": "union_str_path", "required": True},
            {"name": "image_size", "type": "tuple_int_int_int", "required": True},
            {"name": "distance_metrics", "type": "list_dict_str_str", "required": True},
            {"name": "batch_size", "type": "integer", "required": False},
            {"name": "def_type", "type": "string", "required": False},
            {
                "name": "defense_kwargs",
                "type": "optional_dict_str_any",
                "required": False,
            },
        ],
        "outputs": [],
        "missing_types": [
            {"name": "union_str_path", "description": "Union[str, Path]"},
            {
                "name": "tuple_int_int_int",
                "description": "Tuple[int, int, int]",
            },
            {
                "name": "list_dict_str_str",
                "description": "List[Dict[str, str]]",
            },
            {
                "name": "optional_dict_str_any",
                "description": "Optional[Dict[str, Any]]",
            },
        ],
    },
    {
        "name": "predict",
        "inputs": [
            {"name": "classifier", "type": "any", "required": True},
            {"name": "dataset", "type": "any", "required": True},
            {"name": "show_actual", "type": "boolean", "required": False},
            {"name": "show_target", "type": "boolean", "required": False},
        ],
        "outputs": [],
        "missing_types": [],
    },
    {
        "name": "load_predictions",
        "inputs": [
            {"name": "paths", "type": "list_str", "required": True},
            {"name": "filename", "type": "string", "required": True},
            {"name": "format", "type": "string", "required": False},
            {"name": "dataset", "type": "directoryiterator", "required": False},
            {"name": "n_classes", "type": "integer", "required": False},
        ],
        "outputs": [],
        "missing_types": [
            {"name": "list_str", "description": "List[str]"},
            {"name": "directoryiterator", "description": "DirectoryIterator"},
        ],
    },
]

expected_outputs["sample_test_alias.py"] = [
    {"name": "test_plugin", "inputs": [], "outputs": [], "missing_types": []}
]

expected_outputs["sample_test_complex_type.py"] = [
    {
        "name": "the_plugin",
        "inputs": [
            {
                "name": "arg1",
                "type": "optional_str",
                "required": True,
            }
        ],
        "outputs": [{"name": "output", "type": "union_int_bool"}],
        "missing_types": [
            {"name": "optional_str", "description": "Optional[str]"},
            {"name": "union_int_bool", "description": "Union[int, bool]"},
        ],
    }
]

expected_outputs["sample_test_function_type.py"] = [
    {
        "name": "plugin_func",
        "inputs": [
            {
                "name": "arg1",
                "type": "type1",
                "required": True,
            }
        ],
        "outputs": [{"name": "output", "type": "type1"}],
        "missing_types": [
            {"name": "type1", "description": "foo(2)"},
        ],
    }
]

expected_outputs["sample_test_none_return.py"] = [
    {"name": "my_plugin", "inputs": [], "outputs": [], "missing_types": []}
]

expected_outputs["sample_test_optional.py"] = [
    {
        "name": "do_things",
        "inputs": [
            {
                "name": "arg1",
                "type": "optional_str",
                "required": True,
            },
            {
                "name": "arg2",
                "type": "integer",
                "required": False,
            },
        ],
        "outputs": [],
        "missing_types": [
            {"name": "optional_str", "description": "Optional[str]"},
        ],
    }
]

expected_outputs["sample_test_pyplugs_alias.py"] = [
    {"name": "test_plugin", "inputs": [], "outputs": [], "missing_types": []}
]

expected_outputs["sample_test_redefinition.py"] = [
    {"name": "test_plugin", "inputs": [], "outputs": [], "missing_types": []},
    {"name": "test_plugin2", "inputs": [], "outputs": [], "missing_types": []},
]

expected_outputs["sample_test_register_alias.py"] = [
    {"name": "test_plugin", "inputs": [], "outputs": [], "missing_types": []}
]

expected_outputs["sample_test_type_conflict.py"] = [
    {
        "name": "plugin_func",
        "inputs": [
            {
                "name": "arg1",
                "type": "type2",
                "required": True,
            },
            {
                "name": "arg2",
                "type": "type1",
                "required": True,
            },
        ],
        "outputs": [{"name": "output", "type": "type2"}],
        "missing_types": [
            {"name": "type2", "description": "foo(2)"},
            {"name": "type1", "description": "Type1"},
        ],
    }
]

# -- Assertions ------------------------------------------------------------------------


def assert_signature_analysis_response_matches_expectations(
    response: dict[str, Any],
    expected_contents: dict[str, Any],
    builtin_suggestions: dict[str, Any],
) -> None:
    suggestions = {
        **builtin_suggestions,
        **{
            item["name"]: {"kind": "missing", **item}
            for item in expected_contents["missing_types"]
        },
    }
    assert set(response) == {"name", "inputs", "outputs"}
    assert response["name"] == expected_contents["name"]
    for direction in ("inputs", "outputs"):
        assert response[direction] == [
            {**param, "suggestion": suggestions[param["type"]]}
            for param in expected_contents[direction]
        ]


def assert_signature_analysis_responses_matches_expectations(
    responses: list[dict[str, Any]],
    expected_contents: list[dict[str, Any]],
    builtin_suggestions: dict[str, Any],
) -> None:
    assert len(responses) == len(expected_contents)
    for response, expected in zip(
        sorted(responses, key=lambda task: task["name"]),
        sorted(expected_contents, key=lambda task: task["name"]),
    ):
        assert_signature_analysis_response_matches_expectations(
            response, expected, builtin_suggestions
        )


def assert_signature_analysis_file_load_and_contents(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    filename: str,
    builtin_suggestions: dict[str, Any],
):
    location = Path(__file__).absolute().parent / "signature_analysis" / filename

    with location.open("r") as f:
        contents = f.read()

    contents_analysis = dioptra_client.workflows.analyze_plugin_task_signatures(
        python_code=contents,
    )

    assert contents_analysis.status_code == HTTPStatus.OK

    assert_signature_analysis_responses_matches_expectations(
        contents_analysis.json()["tasks"],
        expected_contents=expected_outputs[filename],
        builtin_suggestions=builtin_suggestions,
    )


# -- Tests -----------------------------------------------------------------------------


def test_signature_analysis(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Check the workflow response for each sample plugin file."""
    builtin_suggestions = {
        name: {
            "kind": "proposed",
            "name": name,
            "description": annotation,
            "resourceIds": [registered_plugin_parameter_types[name]["id"]],
        }
        for name, annotation in {
            "integer": "int",
            "string": "str",
            "number": "float",
            "boolean": "bool",
            "any": "Any",
        }.items()
    }
    for fn in expected_outputs:
        assert_signature_analysis_file_load_and_contents(
            dioptra_client=dioptra_client,
            filename=fn,
            builtin_suggestions=builtin_suggestions,
        )


def analyze_tasks(dioptra_client: DioptraClient[DioptraResponseProtocol], source: str):
    response = dioptra_client.workflows.analyze_plugin_task_signatures(
        python_code=source
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    return response.json()["tasks"]


def register_type(dioptra_client, group_id, name, structure):
    response = dioptra_client.plugin_parameter_types.create(
        group_id=group_id, name=name, structure=structure
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    return response.json()["id"]


@pytest.mark.parametrize("arguments", ["a: list[int], b: list_int", "b: list_int, a: list[int]"])
def test_same_inferred_name_keeps_each_parameters_definition(
    dioptra_client, auth_account, arguments
):
    type_id = register_type(
        dioptra_client, auth_account["default_group_id"], "list_int", {"list": "integer"}
    )
    source = (
        "from dioptra.pyplugs import register\n@register\n"
        f"def task({arguments}) -> list[int]: pass"
    )
    task, = analyze_tasks(dioptra_client, source)
    inputs = {param["name"]: param for param in task["inputs"]}
    proposed = {
        "kind": "proposed", "name": "list_int", "description": "list[int]",
        "resourceIds": [type_id],
    }
    assert inputs["a"]["type"] == inputs["b"]["type"] == "list_int"
    assert inputs["a"]["suggestion"] == proposed
    assert inputs["b"]["suggestion"] == {
        "kind": "missing", "name": "list_int", "description": "list_int",
    }
    assert task["outputs"] == [{"name": "output", "type": "list_int", "suggestion": proposed}]


def test_nested_mapping_proposes_only_exact_matches(
    dioptra_client, auth_account, db_session
):
    type_name = "dict_str_dict_str_model"
    exact = {"mapping": ["string", {"mapping": ["string", "model"]}]}
    wrong_leaf = {"mapping": ["string", {"mapping": ["string", "other_model"]}]}
    default_group = auth_account["default_group_id"]
    first_id = register_type(dioptra_client, default_group, type_name, exact)
    register_type(dioptra_client, default_group, type_name.upper(), exact)
    owner = db_session.get(models.User, auth_account["id"])
    groups = [models.Group(name=name, creator=owner) for name in ("second", "third")]
    for group in groups:
        group.members.append(models.GroupMember(True, True, True, True, owner))
    db_session.add_all(groups)
    db_session.commit()
    second_id = register_type(dioptra_client, groups[0].group_id, type_name, exact)
    register_type(dioptra_client, groups[1].group_id, type_name, wrong_leaf)

    task, = analyze_tasks(
        dioptra_client,
        "from dioptra.pyplugs import register\n@register\n"
        "def task(models: dict[str, dict[str, Model]]): pass",
    )
    param, = task["inputs"]
    assert param["suggestion"]["kind"] == "proposed"
    assert sorted(param["suggestion"]["resourceIds"]) == sorted([first_id, second_id])


@pytest.mark.parametrize(
    ("annotation", "name", "structure", "kind"),
    [
        ("int | str", "int_str", {"union": ["string", "integer"]}, "proposed"),
        ("tuple[int, str]", "tuple_int_str", {"tuple": ["string", "integer"]}, "missing"),
        ("tuple[int, str]", "tuple_int_str", {"tuple": ["integer", "string"]}, "proposed"),
    ],
    ids=["reversed-union", "reversed-tuple", "ordered-tuple"],
)
def test_member_order_in_registered_type(
    dioptra_client, auth_account, annotation, name, structure, kind
):
    type_id = register_type(
        dioptra_client, auth_account["default_group_id"], name, structure
    )
    (task,) = analyze_tasks(
        dioptra_client,
        "from dioptra.pyplugs import register\n@register\n"
        f"def task(value: {annotation}): pass",
    )
    (param,) = task["inputs"]
    expected = {"kind": kind, "name": name, "description": annotation}
    if kind == "proposed":
        expected["resourceIds"] = [type_id]
    assert param["suggestion"] == expected


def test_unannotated_parameter_skips_coincidentally_named_type(
    dioptra_client, auth_account
):
    register_type(dioptra_client, auth_account["default_group_id"], "type1", None)
    task, = analyze_tasks(
        dioptra_client, "from dioptra.pyplugs import register\n@register\ndef task(x): pass"
    )
    param, = task["inputs"]
    assert param["suggestion"] == {"kind": "missing", "name": "type1"}
