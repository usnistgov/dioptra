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
"""Test suite for entrypoint operations.

This module contains a set of tests that validate the CRUD operations and additional
functionalities for the entrypoint entity. The tests ensure that the entrypoints can be
registered, renamed, deleted, and locked/unlocked as expected through the REST API.
"""

import textwrap
from dataclasses import replace
from http import HTTPStatus
from typing import Any

import pytest
import yaml
from flask.testing import FlaskClient
from pytest import MonkeyPatch
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import set_committed_value

from dioptra.client.base import DioptraResponseProtocol, FieldNameCollisionError
from dioptra.client.client import DioptraClient
from dioptra.restapi.db import models
from dioptra.restapi.db.models.resources import resource_dependencies_table
from dioptra.restapi.db.repository.entrypoints import EntrypointRepository
from dioptra.restapi.errors import EntrypointValidationError
from dioptra.restapi.v1.entrypoints import service as entrypoint_service
from dioptra.restapi.v1.entrypoints.service import (
    EntrypointIdService,
    SwapsValidationService,
)
from dioptra.restapi.v1.plugins.service import PluginIdService
from dioptra.task_engine import type_validation_state, validation
from dioptra.task_engine.issues import ValidationIssue

from ..lib import helpers, routines
from ..lib.asserts import assert_retrieving_deleted_resource_snapshots_works
from ..test_utils import assert_retrieving_resource_works, assert_searchable_field_works


@pytest.mark.parametrize(
    "check",
    [
        routines.run_resource_visibility_tests,
        routines.run_snapshot_visibility_tests,
        routines.run_private_creation_denial_test,
        routines.run_reader_write_denial_tests,
        routines.run_request_actor_isolation_tests,
        routines.run_private_group_draft_authorization_tests,
        routines.run_tag_relationship_authorization_tests,
    ],
)
def test_entrypoint_authorization(entrypoint_authorization_scenario, check):
    check(entrypoint_authorization_scenario)


@pytest.mark.parametrize("group", ["private", "public"])
def test_entrypoint_authorized_crud(entrypoint_authorization_scenario, group):
    routines.run_resource_authorized_crud_tests(
        entrypoint_authorization_scenario, group
    )


# -- Dry runs and lint -----------------------------------------------------------------


def _entrypoint_row_counts(db_session):
    return {
        model.__tablename__: db_session.scalar(select(func.count()).select_from(model))
        for model in (
            models.Resource,
            models.ResourceSnapshot,
            models.EntryPoint,
            models.EntryPointPlugin,
            models.EntryPointArtifactPlugin,
            models.EntryPointParameter,
            models.EntryPointArtifactParameter,
        )
    }


@pytest.fixture
def proposed_entrypoint(auth_account, registered_swaps_validation_plugin):
    return {
        "group": auth_account["default_group_id"],
        "name": "dry-run-entrypoint",
        "taskGraph": "selected:\n  task1:\n    input_param: valid\n",
        "plugins": [registered_swaps_validation_plugin["plugin_id"]],
    }


def _request_entrypoint_candidate(
    dioptra_client, payload, entrypoint_id=None, *, validate_only=False
):
    """Submit a candidate through the same client methods used by API callers."""
    arguments = {
        "name": payload["name"],
        "task_graph": payload["taskGraph"],
        "artifact_graph": payload.get("artifactGraph"),
        "description": payload.get("description"),
        "parameters": payload.get("parameters"),
        "artifact_parameters": payload.get("artifactParameters"),
        "queues": payload.get("queues"),
        "validate_only": validate_only,
    }
    if entrypoint_id is None:
        return dioptra_client.entrypoints.create(
            group_id=payload["group"],
            plugins=payload.get("plugins"),
            artifact_plugins=payload.get("artifactPlugins"),
            **arguments,
        )
    return dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_id,
        plugin_snapshot_ids=payload["pluginSnapshotIds"],
        artifact_plugin_snapshot_ids=payload["artifactPluginSnapshotIds"],
        **arguments,
    )


def _prepare_entrypoint_request(dioptra_client, payload, modifying):
    if not modifying:
        return None, payload
    response = _request_entrypoint_candidate(dioptra_client, payload)
    assert response.status_code == HTTPStatus.OK, response.text
    saved = response.json()
    payload = {k: v for k, v in payload.items() if k not in ("group", "plugins")}
    payload["pluginSnapshotIds"] = [p["snapshotId"] for p in saved["plugins"]]
    payload["artifactPluginSnapshotIds"] = [
        p["snapshotId"] for p in saved["artifactPlugins"]
    ]
    return saved["id"], payload


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize(
    "name",
    ["../escape", "nested/name", "/tmp/escape", r"..\escape", r"C:\temp\escape"],
)
def test_entrypoint_rejects_path_traversal_names(
    dioptra_client, proposed_entrypoint, modifying, name, db_session
):
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, proposed_entrypoint, modifying
    )
    counts_before = _entrypoint_row_counts(db_session)
    payload = {**payload, "name": name}

    response = _request_entrypoint_candidate(dioptra_client, payload, entrypoint_id)

    assert response.status_code == HTTPStatus.BAD_REQUEST, response.json()
    assert response.json()["error"] == "ResourceNameError"
    db_session.commit()
    assert _entrypoint_row_counts(db_session) == counts_before
    if modifying:
        assert (
            dioptra_client.entrypoints.get_by_id(entrypoint_id).json()["name"]
            == proposed_entrypoint["name"]
        )


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize("cyclic", [False, True])
def test_full_validation_checks_all_swap_dependencies(
    dioptra_client, proposed_entrypoint, modifying, cyclic, db_session
):
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, proposed_entrypoint, modifying
    )
    before = (
        dioptra_client.entrypoints.get_by_id(entrypoint_id).json()
        if modifying
        else None
    )
    payload["taskGraph"] = textwrap.dedent("""\
        left:
          ?left-choice:
            ?outputs: [output]
            default:
              task1: left
            cross:
              task1: $right.output
        right:
          ?right-choice:
            ?outputs: [output]
            default:
              task1: right
            cross:
              task1: $left.output
    """)
    if not cyclic:
        payload["taskGraph"] = payload["taskGraph"].replace(
            "$left.output", "independent"
        )

    counts_before = _entrypoint_row_counts(db_session)
    preview = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=True
    )
    db_session.commit()
    assert _entrypoint_row_counts(db_session) == counts_before
    saved = _request_entrypoint_candidate(dioptra_client, payload, entrypoint_id)
    assert preview.status_code == saved.status_code
    if cyclic:
        assert saved.status_code == HTTPStatus.BAD_REQUEST
        assert "Step cycle detected" in str(saved.json())
        assert preview.json().get("detail") == saved.json().get("detail")
        db_session.commit()
        assert _entrypoint_row_counts(db_session) == counts_before
        if modifying:
            assert dioptra_client.entrypoints.get_by_id(entrypoint_id).json() == before
    else:
        assert saved.status_code == HTTPStatus.OK, saved.json()


@pytest.mark.parametrize("modifying", [False, True])
def test_dry_run_success_does_not_persist(
    dioptra_client, proposed_entrypoint, modifying, db_session
):
    """Return the live representation while rolling back all proposed changes."""
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, proposed_entrypoint, modifying
    )
    before = (
        dioptra_client.entrypoints.get_by_id(entrypoint_id).json()
        if modifying
        else None
    )
    queue = dioptra_client.queues.create(
        name="preview-queue", group_id=proposed_entrypoint["group"]
    )
    assert queue.status_code == HTTPStatus.OK, queue.json()
    payload = {**payload, "queues": [queue.json()["id"]], "name": "preview-name"}
    counts_before = _entrypoint_row_counts(db_session)
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=True
    )
    # A later commit (which also flushes) must not persist dry-run changes.
    db_session.commit()

    assert response.status_code == HTTPStatus.OK, response.json()
    assert _entrypoint_row_counts(db_session) == counts_before
    if modifying:
        assert dioptra_client.entrypoints.get_by_id(entrypoint_id).json() == before
    else:
        assert dioptra_client.entrypoints.get().json()["data"] == []
    saved = _request_entrypoint_candidate(dioptra_client, payload, entrypoint_id)
    assert saved.status_code == response.status_code, saved.json()
    assert response.json()["deleted"] is False
    assert response.json()["latestSnapshot"] is True
    omitted = {"snapshot", "snapshotCreatedOn", "lastModifiedOn"}
    if not modifying:
        omitted |= {"id", "createdOn"}
    assert response.json() == {
        k: v for k, v in saved.json().items() if k not in omitted
    }


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(
            {"taskGraph": "selected:\n  task1:\n    input_param: $missing_global\n"},
            id="missing-global",
        ),
        pytest.param({"queues": [999999]}, id="queue"),
        pytest.param({"artifactGraph": "[invalid yaml"}, id="artifact-yaml"),
        pytest.param({"name": "taken"}, id="duplicate-name"),
    ],
)
def test_dry_run_error_matches_save(
    dioptra_client, proposed_entrypoint, modifying, overrides, db_session
):
    """Dry runs reject graph, association, and name errors exactly as saves do."""
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, proposed_entrypoint, modifying
    )
    if "name" in overrides:
        other = {**proposed_entrypoint, "name": "taken"}
        assert (
            _request_entrypoint_candidate(dioptra_client, other).status_code
            == HTTPStatus.OK
        )
    payload = {**payload, **overrides}

    counts_before = _entrypoint_row_counts(db_session)
    preview = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=True
    )
    db_session.commit()
    assert _entrypoint_row_counts(db_session) == counts_before
    saved = _request_entrypoint_candidate(dioptra_client, payload, entrypoint_id)
    assert preview.status_code == saved.status_code
    assert preview.status_code >= 400
    assert preview.json().get("error") == saved.json().get("error")
    assert preview.json()["message"] == saved.json()["message"]
    assert preview.json().get("detail") == saved.json().get("detail")


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize(
    "graph, expected_status, expected_valid",
    [
        pytest.param(
            "selected:\n  task1:\n    input_param: $missing_global\n",
            HTTPStatus.OK,
            True,
            id="lightweight-success",
        ),
        pytest.param(
            "selected:\n  unregistered_task: {}\n",
            HTTPStatus.OK,
            False,
            id="finding",
        ),
        pytest.param(None, HTTPStatus.BAD_REQUEST, None, id="malformed-request"),
    ],
)
def test_lint_is_lightweight(
    dioptra_client,
    proposed_entrypoint,
    modifying,
    monkeypatch,
    db_session,
    graph,
    expected_status,
    expected_valid,
):
    """Colon routes report lint issues while leaving full checks to dry runs."""
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, proposed_entrypoint, modifying
    )
    from dioptra.restapi.v1.entrypoints.service import SwapsValidationService

    def unexpected_render(*args, **kwargs):
        pytest.fail("Lint must not render swap combinations")

    monkeypatch.setattr(
        SwapsValidationService, "validate_single_swap_combinations", unexpected_render
    )

    counts_before = _entrypoint_row_counts(db_session)
    before = (
        dioptra_client.entrypoints.get_by_id(entrypoint_id).json()
        if modifying
        else None
    )

    payload = {**payload, "taskGraph": graph} if graph is not None else {}
    if modifying:
        response = dioptra_client.entrypoints.lint_by_id(
            entrypoint_id,
            {
                k: v
                for k, v in payload.items()
                if k not in ("pluginSnapshotIds", "artifactPluginSnapshotIds")
            },
        )
    else:
        response = dioptra_client.entrypoints.lint(payload)

    db_session.commit()
    assert _entrypoint_row_counts(db_session) == counts_before
    if modifying:
        assert dioptra_client.entrypoints.get_by_id(entrypoint_id).json() == before

    assert response.status_code == expected_status, response.text
    if expected_status == HTTPStatus.OK:
        report = response.json()
        assert report["valid"] is expected_valid
        assert bool(report["issues"]) == (not expected_valid)
        assert all(issue["path"] and issue["message"] for issue in report["issues"])


@pytest.mark.parametrize("modifying", [False, True])
def test_dry_run_and_lint_require_group_membership(
    dioptra_client, proposed_entrypoint, auth_account, modifying, db_session
):
    """Authorization failures remain errors, including for invalid lint content."""
    # Keep the entrypoint and its plugin in the same group so setup respects
    # resource association rules before testing the loss of membership.
    group = db_session.get(models.Group, proposed_entrypoint["group"])
    group.public = False
    member = next(
        member for member in group.members if member.user.user_id == auth_account["id"]
    )
    db_session.commit()
    payload = {**proposed_entrypoint, "group": group.group_id}
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, payload, modifying
    )
    db_session.delete(member)
    db_session.commit()
    preview = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=True
    )
    saved = _request_entrypoint_candidate(dioptra_client, payload, entrypoint_id)
    assert preview.status_code == saved.status_code == HTTPStatus.NOT_FOUND
    payload["taskGraph"] = "selected:\n  unknown_task: {}\n"
    lint_payload = {
        k: v
        for k, v in payload.items()
        if k not in ("pluginSnapshotIds", "artifactPluginSnapshotIds")
    }
    lint = (
        dioptra_client.entrypoints.lint_by_id(entrypoint_id, lint_payload)
        if modifying
        else dioptra_client.entrypoints.lint(lint_payload)
    )
    assert lint.status_code == saved.status_code, lint.json()


def test_lint_missing_resource_and_documented_routes(client, auth_account):
    """Missing resources remain errors and both colon routes appear in OpenAPI."""
    response = client.post(
        "/api/v1/entrypoints/999999:lint",
        json={"name": "missing", "taskGraph": "{}"},
    )
    assert response.status_code == HTTPStatus.NOT_FOUND
    schema = client.get("/swagger.json")
    assert schema.status_code == HTTPStatus.OK
    assert "/api/v1/entrypoints:lint" in schema.json["paths"]
    assert "/api/v1/entrypoints/{id}:lint" in schema.json["paths"]


# -- Assertions ------------------------------------------------------------------------

def assert_entrypoint_response_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    """Assert that entrypoint response contents is valid.

    Args:
        response: The actual response from the API.
        expected_contents: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response or if the response contents is not
            valid.
    """
    expected_keys = {
        "id",
        "snapshot",
        "group",
        "user",
        "createdOn",
        "snapshotCreatedOn",
        "lastModifiedOn",
        "latestSnapshot",
        "hasDraft",
        "name",
        "description",
        "taskGraph",
        "artifactGraph",
        "parameters",
        "artifactParameters",
        "plugins",
        "artifactPlugins",
        "queues",
        "tags",
        "deleted",
    }
    assert set(response.keys()) == expected_keys

    # Validate the non-Ref fields
    assert isinstance(response["id"], int)
    assert isinstance(response["snapshot"], int)
    assert isinstance(response["name"], str)
    assert isinstance(response["description"], str)
    assert isinstance(response["createdOn"], str)
    assert isinstance(response["snapshotCreatedOn"], str)
    assert isinstance(response["lastModifiedOn"], str)
    assert isinstance(response["latestSnapshot"], bool)
    assert isinstance(response["hasDraft"], bool)
    assert isinstance(response["deleted"], bool)

    assert response["name"] == expected_contents["name"]
    assert response["description"] == expected_contents["description"]
    assert response["taskGraph"] == expected_contents["task_graph"]

    assert helpers.is_iso_format(response["createdOn"])
    assert helpers.is_iso_format(response["snapshotCreatedOn"])
    assert helpers.is_iso_format(response["lastModifiedOn"])

    # Validate PluginRef structure
    for plugin in response["plugins"]:
        assert isinstance(plugin["id"], int)
        assert isinstance(plugin["snapshotId"], int)
        assert isinstance(plugin["name"], str)
        assert isinstance(plugin["url"], str)
        for plugin_file in plugin["files"]:
            assert isinstance(plugin_file["id"], int)
            assert isinstance(plugin_file["snapshotId"], int)
            assert isinstance(plugin_file["filename"], str)
            assert isinstance(plugin_file["url"], str)

    # Validate the Queue IDs structure
    for queue in response["queues"]:
        assert isinstance(queue["id"], int)
        assert isinstance(queue["group"], dict)
        assert isinstance(queue["url"], str)

    # Validate the UserRef structure
    assert isinstance(response["user"]["id"], int)
    assert isinstance(response["user"]["username"], str)
    assert isinstance(response["user"]["url"], str)
    assert response["user"]["id"] == expected_contents["user_id"]

    # Validate the GroupRef structure
    assert isinstance(response["group"]["id"], int)
    assert isinstance(response["group"]["name"], str)
    assert isinstance(response["group"]["url"], str)
    assert response["group"]["id"] == expected_contents["group_id"]

    # Validate the TagRef structure
    for tag in response["tags"]:
        assert isinstance(tag["id"], int)
        assert isinstance(tag["name"], str)
        assert isinstance(tag["url"], str)
    assert response["tags"] == expected_contents["tags"]

    # Validate the EntryPointParameter structure
    for param in response["parameters"]:
        assert isinstance(param["name"], str)
        assert isinstance(param["defaultValue"], str)
        assert isinstance(param["parameterType"], str)
    assert response["parameters"] == expected_contents["parameters"]

def assert_retrieving_entrypoint_by_id_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    expected: dict[str, Any],
) -> None:
    """Assert that retrieving a entrypoint by id works.

    Args:
        client: The Flask test client.
        entrypoint_id: The id of the entrypoint to retrieve.
        expected: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    response = dioptra_client.entrypoints.get_by_id(entrypoint_id)
    assert response.status_code == HTTPStatus.OK and response.json() == expected

def assert_retrieving_entrypoints_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    expected: list[dict[str, Any]],
    group_id: int | None = None,
    sort_by: str | None = None,
    descending: bool | None = None,
    search: str | None = None,
    paging_info: dict[str, Any] | None = None,
) -> None:
    """Assert that retrieving all entrypoints works.

    Args:
        client: The Flask test client.
        expected: The expected response from the API.
        group_id: The group ID used in query parameters.
        search: The search string used in query parameters.
        paging_info: The paging information used in query parameters.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """

    assert_retrieving_resource_works(
        dioptra_client=dioptra_client.entrypoints,
        expected=expected,
        group_id=group_id,
        sort_by=sort_by,
        descending=descending,
        search=search,
        paging_info=paging_info,
    )

def assert_registering_existing_entrypoint_name_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    name: str,
    description: str,
    group_id: int,
    task_graph: str,
    parameters: list[dict[str, Any]],
    plugin_ids: list[int],
    queue_ids: list[int],
) -> None:
    """Assert that registering a entrypoint with an existing name fails.

    Args:
        client: The Flask test client.
        name: The name to assign to the new entrypoint.

    Raises:
        AssertionError: If the response status code is not 400.
    """
    response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name=name,
        task_graph=task_graph,
        description=description,
        parameters=parameters,
        queues=queue_ids,
        plugins=plugin_ids,
    )
    assert response.status_code == HTTPStatus.CONFLICT

def assert_entrypoint_name_matches_expected_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    expected_name: str,
) -> None:
    """Assert that the name of a entrypoint matches the expected name.

    Args:
        client: The Flask test client.
        entrypoint_id: The id of the entrypoint to retrieve.
        expected_name: The expected name of the entrypoint.

    Raises:
        AssertionError: If the response status code is not 200 or if the name of the
            entrypoint does not match the expected name.
    """
    response = dioptra_client.entrypoints.get_by_id(entrypoint_id)
    assert (
        response.status_code == HTTPStatus.OK
        and response.json()["name"] == expected_name
    )

def assert_entrypoint_is_not_found(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
) -> None:
    """Assert that a entrypoint is not found.

    Args:
        client: The Flask test client.
        entrypoint_id: The id of the entrypoint to retrieve.

    Raises:
        AssertionError: If the response status code is not 404.
    """
    response = dioptra_client.queues.get_by_id(entrypoint_id)
    assert response.status_code == HTTPStatus.NOT_FOUND

def assert_entrypoint_is_not_associated_with_experiment(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    experiment_id: int,
    entrypoint_id: int,
) -> None:
    """Assert that an entrypoint is not associated with an experiment

    Args:
        client: The Flask test client.
        experiment_id: The id of the experiment to retrieve.
        entrypoint_id: The id of the entrypoint to check for association.

    Raises:
        AssertionError: If the response status code is not 200 or if the queue id
            is in the list of queues associated with the entrypoint.
    """
    response = dioptra_client.experiments.get_by_id(experiment_id)
    experiment = response.json()
    entrypoint_ids = set(entrypoint["id"] for entrypoint in experiment["entrypoints"])
    assert response.status_code == HTTPStatus.OK and entrypoint_id not in entrypoint_ids

def assert_entrypoint_is_still_associated_with_experiment(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    experiment_id: int,
    entrypoint_id: int,
) -> None:
    """Assert that an entrypoint is still associated with an experiment."""
    response = dioptra_client.experiments.get_by_id(experiment_id)
    experiment = response.json()
    entrypoint_ids = set(entrypoint["id"] for entrypoint in experiment["entrypoints"])
    assert response.status_code == HTTPStatus.OK and entrypoint_id in entrypoint_ids

def assert_modifying_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    name: str,
    task_graph: str,
    artifact_graph: str,
    description: str,
    parameters: list[dict[str, Any]],
    artifact_parameters: list[dict[str, Any]],
    queues: list[int],
) -> None:
    """Assert that modifying a deleted entrypoint fails."""
    entrypoint = dioptra_client.entrypoints.get_by_id(entrypoint_id).json()
    response = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id,
        name=name,
        task_graph=task_graph,
        artifact_graph=artifact_graph,
        description=description,
        parameters=parameters,
        artifact_parameters=artifact_parameters,
        queues=queues,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint["artifactPlugins"]
        ],
    )
    assert response.status_code == HTTPStatus.LOCKED


def assert_cannot_rename_entrypoint_with_existing_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    existing_name: str,
    existing_description: str,
    existing_task_graph: str,
    existing_artifact_graph: str,
    existing_parameters: list[dict[str, Any]],
    existing_artifact_parameters: list[dict[str, Any]],
    existing_queue_ids: list[int],
) -> None:
    """Assert that renaming a entrypoint with an existing name fails.

    Args:
        client: The Flask test client.
        entrypoint_id: The id of the entrypoint to rename.
        existing_name: str,
        existing_description: str,
        existing_task_graph: str,
        existing_artifact_graph: str,
        existing_parameters: list[dict[str, Any]],
        existing_artifact_parameters: list[dict[str, Any]],
        existing_queue_ids: list[int],

    Raises:
        AssertionError: If the response status code is not 400.
    """
    entrypoint = dioptra_client.entrypoints.get_by_id(entrypoint_id).json()
    response = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_id,
        name=existing_name,
        task_graph=existing_task_graph,
        artifact_graph=existing_artifact_graph,
        description=existing_description,
        parameters=existing_parameters,
        artifact_parameters=existing_artifact_parameters,
        queues=existing_queue_ids,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint["artifactPlugins"]
        ],
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST


def assert_entrypoint_must_have_unique_param_names(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    name: str,
    description: str,
    group_id: int,
    task_graph: str,
    artifact_graph: str,
    parameters: list[dict[str, Any]],
    artifact_parameters: list[dict[str, Any]],
    plugin_ids: list[int],
    artifact_plugin_ids: list[int],
    queue_ids: list[int],
) -> None:
    response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name=name,
        task_graph=task_graph,
        artifact_graph=artifact_graph,
        description=description,
        parameters=parameters,
        artifact_parameters=artifact_parameters,
        queues=queue_ids,
        plugins=plugin_ids,
        artifact_plugins=artifact_plugin_ids,
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST

def assert_retrieving_all_queues_for_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    expected: list[Any],
) -> None:
    response = dioptra_client.entrypoints.queues.get(entrypoint_id)
    assert (
        response.status_code == HTTPStatus.OK
        and [queue_ref["id"] for queue_ref in response.json()] == expected
    )

def assert_append_queues_to_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    queue_ids: list[int],
    expected: list[Any],
) -> None:
    response = dioptra_client.entrypoints.queues.create(
        entrypoint_id=entrypoint_id, queue_ids=queue_ids
    )
    assert (
        response.status_code == HTTPStatus.OK
        and [queue_ref["id"] for queue_ref in response.json()] == expected
    )

def assert_retrieving_all_plugin_snapshots_for_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    expected: list[int],
) -> None:
    response = dioptra_client.entrypoints.plugins.get(entrypoint_id)
    assert (
        response.status_code == HTTPStatus.OK
        and [plugin_snapshot["id"] for plugin_snapshot in response.json()] == expected
    )

def assert_append_plugins_to_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    plugin_ids: list[int],
    expected: list[int],
) -> None:
    response = dioptra_client.entrypoints.plugins.create(
        entrypoint_id=entrypoint_id, plugin_ids=plugin_ids
    )
    response_json = response.json()
    assert (
        response.status_code == HTTPStatus.OK
        and [plugin_snapshot["id"] for plugin_snapshot in response_json] == expected
    )

def assert_retrieving_plugin_snapshots_by_id_for_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    plugin_id: int,
    expected: int,
) -> None:
    response = dioptra_client.entrypoints.plugins.get_by_id(
        entrypoint_id=entrypoint_id, plugin_id=plugin_id
    )
    assert response.status_code == HTTPStatus.OK and response.json()["id"] == expected

def assert_retrieving_all_artifact_plugin_snapshots_for_entrypoint_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entrypoint_id: int,
    expected: list[int],
) -> None:
    response = dioptra_client.entrypoints.artifact_plugins.get(entrypoint_id)
    assert (
        response.status_code == HTTPStatus.OK
        and [plugin_snapshot["id"] for plugin_snapshot in response.json()] == expected
    )


def assert_registering_entrypoint_with_no_queues_succeeds(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    entry_point: dict[str, Any],
    assert_message: str,
) -> None:
    """Assert that registering entryPoint with empty queues, plugins and/or params is OK

    Args:
        dioptra_client (DioptraClient[DioptraResponseProtocol]): the restAPI client
        entry_point (dict[str, Any]): Dict packed with stuffed data for creating entry-point
        assert_message (str): Failed evaluation message for the assert to report
    """

    def assert_correct_emptiness(
        entry_point: dict[str, Any], entity_name: str, entry_point_data: dict[str, Any]
    ):
        # For empties - the empties are stored
        if not entry_point[entity_name] and entity_name in entry_point_data:
            assert not bool(entry_point_data[entity_name])
        # For non-empties - the non-empties match
        if entry_point[entity_name] and entity_name in entry_point_data:
            assert entry_point_data[entity_name] == entry_point[entity_name]

    entrypoint_response = None
    entrypoint_response = dioptra_client.entrypoints.create(
        group_id=entry_point["group_id"],
        name=entry_point["name"],
        artifact_graph=entry_point["artifact_graph"],
        task_graph=entry_point["task_graph"],
        description=entry_point["description"],
        parameters=entry_point["parameters"],
        queues=entry_point["queues"],
        plugins=entry_point["plugins"],
        artifact_plugins=entry_point["artifact_plugins"],
    )
    assert (
        entrypoint_response and entrypoint_response.status_code == HTTPStatus.OK
    ), assert_message
    # Assert the return values match what was expected
    entry_point_data = entrypoint_response.json()
    assert_correct_emptiness(entry_point, "queues", entry_point_data)


def assert_swap_choice_is_correct(choices, expectations):
    """
        expectations: mapping of task names to keyword arguments
    """
    
    for task_name in expectations:
        args = expectations[task_name]

        assert any([
            choice["taskName"] == task_name and
            set(choice["entrypointKeywordArgs"]) == set(args) 
            for choice in choices
        ])

# -- Tests -----------------------------------------------------------------------------

def test_create_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_queues: dict[str, Any],
) -> None:
    """Test that entrypoints can be correctly registered and retrieved using the API.

    Given an authenticated user, registered plugins, and registered queues, this test
    validates the following sequence of actions:

    - The user registers a entrypoint named "tensorflow_cpu".
    - The response is valid matches the expected values given the registration request.
    - The user is able to retrieve information about the entrypoint using the entrypoint
      id.
    """
    name = "my_entrypoint"
    description = "The first entrypoint."
    user_id = auth_account["id"]
    group_id = auth_account["groups"][0]["id"]
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: $my_entrypoint_param_1
        """
    )
    artifact_graph = ""
    parameters = [
        {
            "name": "my_entrypoint_param_1",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
        {
            "name": "my_entrypoint_param_2",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
    ]
    artifact_parameters = []
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    artifact_plugin_ids = []
    queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    entrypoint_response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name=name,
        task_graph=task_graph,
        artifact_graph=artifact_graph,
        description=description,
        parameters=parameters,
        artifact_parameters=artifact_parameters,
        queues=queue_ids,
        plugins=plugin_ids,
    )
    entrypoint_expected = entrypoint_response.json()

    assert_entrypoint_response_contents_matches_expectations(
        response=entrypoint_expected,
        expected_contents={
            "name": name,
            "description": description,
            "user_id": user_id,
            "group_id": group_id,
            "task_graph": task_graph,
            "artifact_graph": artifact_graph,
            "parameters": parameters,
            "artifact_parameters": artifact_parameters,
            "plugin_ids": plugin_ids,
            "queue_ids": queue_ids,
            "tags": [],
        },
    )
    assert_retrieving_entrypoint_by_id_works(
        dioptra_client,
        entrypoint_id=entrypoint_expected["id"],
        expected=entrypoint_expected,
    )

    # Testing that parameter names must be unique
    bad_parameters = [
        {
            "name": "not_unique",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
        {
            "name": "not_unique",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
    ]
    assert_entrypoint_must_have_unique_param_names(
        dioptra_client,
        name=name,
        description=description,
        group_id=group_id,
        task_graph=task_graph,
        artifact_graph=artifact_graph,
        parameters=bad_parameters,
        artifact_parameters=artifact_parameters,
        plugin_ids=plugin_ids,
        artifact_plugin_ids=artifact_plugin_ids,
        queue_ids=queue_ids,
    )

def test_entrypoint_get_all(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that all entrypoints can be retrieved.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - A user registers three entrypoints:
      "tensorflow_cpu",
      "tensorflow_gpu",
      "pytorch_cpu".
    - The user is able to retrieve a list of all registered entrypoints.
    - The returned list of entrypoints matches the full list of registered entrypoints.
    """
    entrypoint_expected_list = list(registered_entrypoints.values())
    assert_retrieving_entrypoints_works(
        dioptra_client, expected=entrypoint_expected_list
    )

@pytest.mark.parametrize(
    "field, value, expected_count",
    [
        ("name", None, 1),
        ("description", None, 1),
        ("task_graph", "*hello_world*", 4),
        ("artifact_graph", "Foo", 0),
        ("tag", "Foo", 0),
    ],
)
def test_entrypoint_searchable_fields(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    field: str,
    value: str | None,
    expected_count: int,
) -> None:
    entrypoint = registered_entrypoints["entrypoint1"]
    search_value = entrypoint[field] if value is None else value
    assert_searchable_field_works(
        dioptra_client=dioptra_client.entrypoints,
        term=field,
        value=search_value,
        expected_count=expected_count,
    )

@pytest.mark.parametrize(
    "sortBy, descending , expected",
    [
        (
            "name",
            True,
            ["entrypoint2", "entrypoint3", "entrypoint1", "entrypoint_no_params"],
        ),
        (
            "name",
            False,
            ["entrypoint_no_params", "entrypoint1", "entrypoint3", "entrypoint2"],
        ),
        (
            "createdOn",
            True,
            ["entrypoint_no_params", "entrypoint3", "entrypoint2", "entrypoint1"],
        ),
        (
            "createdOn",
            False,
            ["entrypoint1", "entrypoint2", "entrypoint3", "entrypoint_no_params"],
        ),
    ],
)
def test_entrypoint_sort(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    sortBy: str,
    descending: bool,
    expected: list[str],
) -> None:
    """Test that entrypoints can be sorted by column.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - A user registers three entrypoints:
      "entrypoint_one",
      "entrypoint_two",
      "entrypoint_three".
    - The user is able to retrieve a list of all registered entrypoints sorted by a
      column ascending/descending.
    - The returned list of entrypoints matches the order in the parametrize lists above.
    """

    expected_entrypoints = [
        registered_entrypoints[expected_name] for expected_name in expected
    ]
    assert_retrieving_entrypoints_works(
        dioptra_client,
        sort_by=sortBy,
        descending=descending,
        expected=expected_entrypoints,
    )

def test_entrypoint_search_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that entrypoints can be queried with a search term.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user is able to retrieve a list of all registered entrypoints with various
      queries.
    - The returned list of entrypoints matches the expected matches from the query.
    """
    entrypoint_expected_list = list(registered_entrypoints.values())[:2]
    assert_retrieving_entrypoints_works(
        dioptra_client,
        expected=entrypoint_expected_list,
        search="description:*entrypoint*",
    )
    entrypoint_expected_list = list(registered_entrypoints.values())
    assert_retrieving_entrypoints_works(
        dioptra_client, expected=entrypoint_expected_list, search="*"
    )

def test_entrypoint_group_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that entrypoints can retrieved using a group filter.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user is able to retrieve a list of all registered entrypoints that are owned
      by the default group.
    - The returned list of entrypoints matches the expected list owned by the default
      group.
    """
    entrypoint_expected_list = list(registered_entrypoints.values())
    assert_retrieving_entrypoints_works(
        dioptra_client,
        expected=entrypoint_expected_list,
        group_id=auth_account["groups"][0]["id"],
    )

def test_entrypoint_get_by_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that entrypoints can be retrieved by their unique ID."""
    entrypoint2_expected = registered_entrypoints["entrypoint2"]

    assert_retrieving_entrypoint_by_id_works(
        dioptra_client,
        entrypoint_id=entrypoint2_expected["id"],
        expected=entrypoint2_expected,
    )

def test_entrypoint_get_deleted_by_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that deleted entrypoints can still be retrieved by their unique ID."""
    entrypoint_to_delete = registered_entrypoints["entrypoint1"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_to_delete["id"])
    entrypoint_to_delete["deleted"] = True

    assert_retrieving_entrypoint_by_id_works(
        dioptra_client,
        entrypoint_id=entrypoint_to_delete["id"],
        expected=entrypoint_to_delete,
    )

def test_entrypoint_modify_deleted_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that modifying a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint1"]
    entrypoint_id = entrypoint_to_delete["id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    assert_modifying_deleted_entrypoint_fails(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        name="new_name",
        task_graph=entrypoint_to_delete["taskGraph"],
        artifact_graph=entrypoint_to_delete["artifactGraph"],
        description="new description",
        parameters=entrypoint_to_delete["parameters"],
        artifact_parameters=entrypoint_to_delete["artifactParameters"],
        queues=[q["id"] for q in entrypoint_to_delete["queues"]],
    )

def test_cannot_register_existing_entrypoint_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_queues: dict[str, Any],
) -> None:
    """Test that registering a entrypoint with an existing name fails.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user attempts to register a second entrypoint with the same name.
    - The request fails with an appropriate error message and response code.
    """
    existing_entrypoint = registered_entrypoints["entrypoint1"]
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    queue_ids = [queue["id"] for queue in list(registered_queues.values())]

    assert_registering_existing_entrypoint_name_fails(
        dioptra_client,
        name=existing_entrypoint["name"],
        description="",
        group_id=existing_entrypoint["group"]["id"],
        task_graph=existing_entrypoint["taskGraph"],
        parameters=existing_entrypoint["parameters"],
        plugin_ids=plugin_ids,
        queue_ids=queue_ids,
    )

def test_rename_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that a entrypoint can be renamed.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user issues a request to change the name of a entrypoint.
    - The user retrieves information about the same entrypoint and it reflects the name
      change.
    - The user issues a request to change the name of the entrypoint to the existing
      name.
    - The user retrieves information about the same entrypoint and verifies the name
      remains unchanged.
    - The user issues a request to change the name of a entrypoint to an existing
      entrypoint's name.
    - The request fails with an appropriate error message and response code.
    """
    updated_entrypoint_name = "new_entrypoint_name"
    entrypoint_to_rename = registered_entrypoints["entrypoint1"]
    existing_entrypoint = registered_entrypoints["entrypoint2"]
    queue_ids = [queue["id"] for queue in entrypoint_to_rename["queues"]]

    modified_entrypoint = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_to_rename["id"],
        name=updated_entrypoint_name,
        task_graph=entrypoint_to_rename["taskGraph"],
        artifact_graph=entrypoint_to_rename["artifactGraph"],
        description=entrypoint_to_rename["description"],
        parameters=entrypoint_to_rename["parameters"],
        artifact_parameters=entrypoint_to_rename["artifactParameters"],
        queues=queue_ids,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint_to_rename["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint_to_rename["artifactPlugins"]
        ],
    ).json()
    assert_entrypoint_name_matches_expected_name(
        dioptra_client,
        entrypoint_id=entrypoint_to_rename["id"],
        expected_name=updated_entrypoint_name,
    )
    entrypoint_expected_list = [
        modified_entrypoint,
        registered_entrypoints["entrypoint2"],
        registered_entrypoints["entrypoint3"],
        registered_entrypoints["entrypoint_no_params"],
    ]
    assert_retrieving_entrypoints_works(
        dioptra_client, expected=entrypoint_expected_list
    )

    modified_entrypoint = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_to_rename["id"],
        name=updated_entrypoint_name,
        task_graph=entrypoint_to_rename["taskGraph"],
        artifact_graph=entrypoint_to_rename["artifactGraph"],
        description=entrypoint_to_rename["description"],
        parameters=entrypoint_to_rename["parameters"],
        artifact_parameters=entrypoint_to_rename["artifactParameters"],
        queues=queue_ids,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint_to_rename["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint_to_rename["artifactPlugins"]
        ],
    ).json()
    assert_entrypoint_name_matches_expected_name(
        dioptra_client,
        entrypoint_id=entrypoint_to_rename["id"],
        expected_name=updated_entrypoint_name,
    )

    assert_cannot_rename_entrypoint_with_existing_name(
        dioptra_client,
        entrypoint_id=entrypoint_to_rename["id"],
        existing_name=existing_entrypoint["name"],
        existing_description=entrypoint_to_rename["description"],
        existing_task_graph=entrypoint_to_rename["taskGraph"],
        existing_artifact_graph=entrypoint_to_rename["artifactGraph"],
        existing_parameters=entrypoint_to_rename["parameters"],
        existing_artifact_parameters=entrypoint_to_rename["artifactParameters"],
        existing_queue_ids=entrypoint_to_rename["queues"],
    )

def test_delete_entrypoint_by_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_experiments: dict[str, Any],
) -> None:
    """Test that a entrypoint can be deleted by referencing its id.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user deletes a entrypoint by referencing its id.
    - The user attempts to retrieve information about the deleted entrypoint.
    - The request fails with an appropriate error message and response code.
    - The entrypoint is no longer associated with the experiment.
    """
    experiment = registered_experiments["experiment1"]
    entrypoint_to_delete = experiment["entrypoints"][0]
    dioptra_client.entrypoints.delete_by_id(entrypoint_to_delete["id"])
    assert_entrypoint_is_not_found(
        dioptra_client, entrypoint_id=entrypoint_to_delete["id"]
    )
    assert_entrypoint_is_still_associated_with_experiment(
        dioptra_client,
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint_to_delete["id"],
    )
    assert_retrieving_deleted_resource_snapshots_works(
        dioptra_client.entrypoints.snapshots,
        entrypoint_to_delete["id"],
    )

def test_entrypoint_show_deleted(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that deleted entrypoints only appear when show_deleted is passed."""
    entrypoint_to_delete = registered_entrypoints["entrypoint3"]
    delete_id = entrypoint_to_delete["id"]

    dioptra_client.entrypoints.delete_by_id(delete_id)

    response_no_show_deleted = dioptra_client.entrypoints.get()
    assert response_no_show_deleted.status_code == HTTPStatus.OK
    ids_no_show_deleted = {
        item["id"] for item in response_no_show_deleted.json()["data"]
    }
    assert delete_id not in ids_no_show_deleted

    response_with_show_deleted = dioptra_client.entrypoints.get(show_deleted=True)
    assert response_with_show_deleted.status_code == HTTPStatus.OK
    ids_with_show_deleted = {
        item["id"] for item in response_with_show_deleted.json()["data"]
    }
    assert delete_id in ids_with_show_deleted

def test_manage_existing_entrypoint_draft(
    draft_authorization,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that a draft of an existing entrypoint can be created and managed by
        the user

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user creates a draft of an existing entrypoint
    - The user retrieves information about the draft and gets the expected response
    - The user attempts to create another draft of the same existing entrypoint
    - The request fails with an appropriate error message and response code.
    - The user modifies the name of the entrypoint in the draft
    - The user retrieves information about the draft and gets the expected response
    - The user deletes the draft
    - The user attempts to retrieve information about the deleted draft.
    - The request fails with an appropriate error message and response code.
    """
    # Requests data
    entrypoint = registered_entrypoints["entrypoint1"]
    name = "draft"
    new_name = "draft2"
    description = "description"
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: $my_entrypoint_param
        """
    )
    parameters = [
        {
            "name": "my_entrypoint_param",
            "defaultValue": "my_value",
            "parameterType": "string",
        }
    ]
    queue_ids = [queue["id"] for queue in entrypoint["queues"]]

    # test creation
    draft = {
        "name": name,
        "description": description,
        "task_graph": task_graph,
        "artifact_graph": "",
        "parameters": parameters,
        "artifact_parameters": [],
        "queues": queue_ids,
    }
    draft_mod = {
        "name": new_name,
        "description": description,
        "task_graph": task_graph,
        "artifact_graph": "",
        "parameters": parameters,
        "artifact_parameters": [],
        "queues": queue_ids,
    }

    # Expected responses
    draft_expected = {
        "user_id": auth_account["id"],
        "group_id": entrypoint["group"]["id"],
        "resource_id": entrypoint["id"],
        "resource_snapshot_id": entrypoint["snapshot"],
        "num_other_drafts": 0,
        "payload": {
            "name": name,
            "description": description,
            "taskGraph": task_graph,
            "artifactGraph": "",
            "parameters": parameters,
            "artifactParameters": [],
            "queues": queue_ids,
        },
    }
    draft_mod_expected = {
        "user_id": auth_account["id"],
        "group_id": entrypoint["group"]["id"],
        "resource_id": entrypoint["id"],
        "resource_snapshot_id": entrypoint["snapshot"],
        "num_other_drafts": 0,
        "payload": {
            "name": new_name,
            "description": description,
            "taskGraph": task_graph,
            "artifactGraph": "",
            "parameters": parameters,
            "artifactParameters": [],
            "queues": queue_ids,
        },
    }

    # Run routine: existing resource drafts tests
    routines.run_existing_resource_drafts_tests(
        dioptra_client.entrypoints,
        dioptra_client.entrypoints.modify_resource_drafts,
        dioptra_client.workflows,
        entrypoint["id"],
        authorization=draft_authorization,
        draft_id_client=dioptra_client.entrypoints.new_resource_drafts,
        wrong_type_client=dioptra_client.queues.new_resource_drafts,
        draft=draft,
        draft_mod=draft_mod,
        draft_expected=draft_expected,
        draft_mod_expected=draft_mod_expected,
        resource_data_adapters=lambda data: {
            **data,
            "plugin_snapshot_ids": [p["snapshotId"] for p in entrypoint["plugins"]],
            "artifact_plugin_snapshot_ids": [
                p["snapshotId"] for p in entrypoint["artifactPlugins"]
            ],
        },
    )

def test_manage_new_entrypoint_drafts(
    draft_authorization,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
) -> None:
    """Test that drafts of entrypoint can be created and managed by the user

    Given an authenticated user, this test validates the following sequence of actions:

    - The user creates two entrypoint drafts
    - The user retrieves information about the drafts and gets the expected response
    - The user modifies the description of the entrypoint in the first draft
    - The user retrieves information about the draft and gets the expected response
    - The user deletes the first draft
    - The user attempts to retrieve information about the deleted draft.
    - The request fails with an appropriate error message and response code.
    """
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: $name
        """
    )
    parameters = [
        {
            "name": "name",
            "defaultValue": "my_value",
            "parameterType": "string",
        }
    ]
    # Requests data
    group_id = auth_account["groups"][0]["id"]
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]

    drafts = {
        "draft1": {
            "name": "entrypoint1",
            "description": "new entrypoint",
            "task_graph": task_graph,
            "artifact_graph": "",
            "parameters": parameters,
            "artifact_parameters": [],
            "plugins": plugin_ids,
            "artifact_plugins": [],
            "queues": [],
        },
        "draft2": {
            "name": "entrypoint2",
            "description": "entrypoint",
            "task_graph": task_graph,
            "artifact_graph": "",
            "parameters": parameters,
            "artifact_parameters": [],
            "plugins": plugin_ids,
            "artifact_plugins": [],
            "queues": [
                registered_queues["queue1"]["id"],
                registered_queues["queue3"]["id"],
            ],
        },
    }
    draft1_mod = {
        "name": "draft1",
        "description": "new description",
        "task_graph": task_graph,
        "artifact_graph": "",
        "parameters": parameters,
        "artifact_parameters": [],
        "plugins": plugin_ids,
        "artifact_plugins": [],
        "queues": [],
    }

    # Expected responses
    draft1_expected = {
        "user_id": auth_account["id"],
        "group_id": group_id,
        "payload": {
            "name": "entrypoint1",
            "description": "new entrypoint",
            "taskGraph": task_graph,
            "artifactGraph": "",
            "parameters": parameters,
            "artifactParameters": [],
            "plugins": plugin_ids,
            "artifactPlugins": [],
            "queues": [],
        },
    }
    draft2_expected = {
        "user_id": auth_account["id"],
        "group_id": group_id,
        "payload": {
            "name": "entrypoint2",
            "description": "entrypoint",
            "taskGraph": task_graph,
            "artifactGraph": "",
            "parameters": parameters,
            "artifactParameters": [],
            "plugins": plugin_ids,
            "artifactPlugins": [],
            "queues": [
                registered_queues["queue1"]["id"],
                registered_queues["queue3"]["id"],
            ],
        },
    }
    draft1_mod_expected = {
        "user_id": auth_account["id"],
        "group_id": group_id,
        "payload": {
            "name": "draft1",
            "description": "new description",
            "taskGraph": task_graph,
            "artifactGraph": "",
            "parameters": parameters,
            "artifactParameters": [],
            "plugins": plugin_ids,
            "artifactPlugins": [],
            "queues": [],
        },
    }

    # Run routine: existing resource drafts tests
    routines.run_new_resource_drafts_tests(
        dioptra_client.entrypoints,
        dioptra_client.entrypoints.new_resource_drafts,
        dioptra_client.workflows,
        authorization=draft_authorization,
        wrong_type_client=dioptra_client.queues.new_resource_drafts,
        drafts=drafts,
        draft1_mod=draft1_mod,
        draft1_expected=draft1_expected,
        draft2_expected=draft2_expected,
        draft1_mod_expected=draft1_mod_expected,
        group_id=group_id,
    )

def test_client_raises_error_on_field_name_collision(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """
    Test that the client errors out if both task_graph and taskGraph are passed as
    keyword arguments to either the create and modify draft resource sub-collection
    clients.

    Given an authenticated user, this test validates the following sequence of actions:

    - The user prepares a payload for either the create or modify draft resource
      sub-collection client. The payload contains both task_graph an taskGraph as keys.
    - The user submits a create new resource request using the payload, which raises
      a FieldNameCollisionError.
    - The user submits a modify resource draft request using the payload, which raises
        a FieldNameCollisionError.
    """
    entrypoint = registered_entrypoints["entrypoint1"]
    group_id = auth_account["groups"][0]["id"]
    name = "draft"
    description = "description"
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: $name
        """
    )
    parameters = [
        {
            "name": "my_entrypoint_param",
            "defaultValue": "my_value",
            "parameterType": "string",
        }
    ]
    plugin_ids = [plugin["id"] for plugin in entrypoint["plugins"]]
    queue_ids = [queue["id"] for queue in entrypoint["queues"]]

    draft = {
        "name": name,
        "description": description,
        "task_graph": task_graph,
        "taskGraph": task_graph,
        "parameters": parameters,
        "plugins": plugin_ids,
        "queues": queue_ids,
    }

    with pytest.raises(FieldNameCollisionError):
        dioptra_client.entrypoints.new_resource_drafts.create(
            group_id=group_id,
            **draft,
        )

    with pytest.raises(FieldNameCollisionError):
        dioptra_client.entrypoints.modify_resource_drafts.modify(
            entrypoint["id"],
            resource_snapshot_id=entrypoint["snapshot"],
            **draft,
        )

def test_manage_entrypoint_snapshots(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that different snapshots of a entrypoint can be retrieved by the user.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:

    - The user modifies a entrypoint
    - The user retrieves information about the original snapshot of the entrypoint and
      gets the expected response
    - The user retrieves information about the new snapshot of the entrypoint and gets
      the expected response
    - The user retrieves a list of all snapshots of the entrypoint and gets the expected
      response
    """
    entrypoint_to_rename = registered_entrypoints["entrypoint1"]
    queue_ids = [queue["id"] for queue in entrypoint_to_rename["queues"]]
    modified_entrypoint = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_to_rename["id"],
        name=entrypoint_to_rename["name"] + "modified",
        task_graph=entrypoint_to_rename["taskGraph"],
        artifact_graph=entrypoint_to_rename["artifactGraph"],
        description=entrypoint_to_rename["description"],
        parameters=entrypoint_to_rename["parameters"],
        artifact_parameters=entrypoint_to_rename["artifactParameters"],
        queues=queue_ids,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint_to_rename["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint_to_rename["artifactPlugins"]
        ],
    ).json()

    # Run routine: resource snapshots tests
    routines.run_resource_snapshots_tests(
        dioptra_client.entrypoints.snapshots,
        resource_to_rename=entrypoint_to_rename.copy(),
        modified_resource=modified_entrypoint.copy(),
        drop_additional_fields=["queues"],
    )

def test_tag_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    registered_tags: dict[str, Any],
) -> None:
    """Test that different versions of a entrypoint can be retrieved by the user.

    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:
    """
    entrypoint = registered_entrypoints["entrypoint1"]
    tag_ids = [tag["id"] for tag in registered_tags.values()]

    # Run routine: resource tag tests
    routines.run_resource_tag_tests(
        dioptra_client.entrypoints.tags,
        entrypoint["id"],
        tag_ids=tag_ids,
    )

def test_get_all_queues_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that queues associated with entrypoints can be retrieved.
    Given an authenticated user, registered entrypoints, and registered queues,
    this test validates the following sequence of actions:
    - A user retrieves a list of all queue refs associated with the entrypoints.
    """
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    expected_queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    assert_retrieving_all_queues_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=expected_queue_ids,
    )

def test_append_queues_to_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that queues can be appended to entrypoints.
    Given an authenticated user, registered entrypoints, and registered queues,
    this test validates the following sequence of actions:
    - A user adds new queue to the list of associated queues with the entrypoint.
    - A user can then retreive the new list that includes all old and new queues refs.
    """
    entrypoint_id = registered_entrypoints["entrypoint3"]["id"]
    queue_ids_to_append = [
        queue["id"] for queue in list(registered_queues.values())[1:]
    ]
    expected_queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    assert_append_queues_to_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        queue_ids=queue_ids_to_append,
        expected=expected_queue_ids,
    )

def test_modify_queues_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that the list of associated queues with entrypoints can be modified.
    Given an authenticated user, registered entrypoints, and registered queues,
    this test validates the following sequence of actions:
    - A user modifies the list of queues associated with an entrypoint.
    - A user retrieves the list of all the new queues associated with the experiemnts.
    """
    entrypoint_id = registered_entrypoints["entrypoint3"]["id"]
    expected_queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    dioptra_client.entrypoints.queues.modify_by_id(
        entrypoint_id=entrypoint_id, queue_ids=expected_queue_ids
    )
    assert_retrieving_all_queues_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=expected_queue_ids,
    )

def test_delete_all_queues_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that the list of all associated queues can be deleted from a entrypoint.
    Given an authenticated user and registered entrypoints, this test validates the
    following sequence of actions:
    - A user deletes the list of associated queues with the entrypoint.
    - A user retrieves an empty list of associated queues with the entrypoint.
    """
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    dioptra_client.entrypoints.queues.delete(entrypoint_id)
    assert_retrieving_all_queues_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[],
    )

def test_delete_queue_by_id_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that queues associated with the entrypoint can be deleted by id.
    Given an authenticated user, registered entrypoints, and registered queues,
    this test validates the following sequence of actions:
    - A user deletes an associated queue with the entrypoint.
    - A user retrieves a list of associated queues that does not include the deleted.
    """
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    queue_id_to_delete = registered_queues["queue1"]["id"]
    expected_queue_ids = [queue["id"] for queue in list(registered_queues.values())[1:]]
    dioptra_client.entrypoints.queues.delete_by_id(
        entrypoint_id=entrypoint_id, queue_id=queue_id_to_delete
    )
    assert_retrieving_all_queues_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=expected_queue_ids,
    )

def test_modify_queues_for_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that modifying queues on a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint3"]
    entrypoint_id = entrypoint_to_delete["id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    expected_queue_ids = [
        queue["id"] for queue in list(registered_queues.values())[:-1]
    ]
    response = dioptra_client.entrypoints.queues.modify_by_id(
        entrypoint_id=entrypoint_id, queue_ids=expected_queue_ids
    )
    assert response.status_code == HTTPStatus.LOCKED

def test_get_plugin_snapshots_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that plugins associated with entrypoints can be retrieved.
    Given an authenticated user, registered entrypoints, and registered plugins,
    this test validates the following sequence of actions:
    - A user retrieves a list of all plugin refs associated with the entrypoints.
    """
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    expected_plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    assert_retrieving_all_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=expected_plugin_ids,
    )

def test_append_plugins_to_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that plugins can be appended to entrypoints.
    Given an authenticated user, registered entrypoints, and registered plugins,
    this test validates the following sequence of actions:
    - A user adds new plugin to the list of associated plugins with the entrypoint.
    - A user can then retreive the new list that includes all old and new plugins refs.
    """
    entrypoint_id = registered_entrypoints["entrypoint3"]["id"]
    expected_plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    assert_append_plugins_to_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        plugin_ids=expected_plugin_ids,
        expected=expected_plugin_ids,
    )


def test_append_same_plugin_as_task_and_artifact_plugin(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that a plugin can be sequentially appended in both entrypoint roles."""
    entrypoint_id = registered_entrypoints["entrypoint3"]["id"]
    plugin_id = registered_plugin_with_files["plugin"]["id"]

    plugin_response = dioptra_client.entrypoints.plugins.create(
        entrypoint_id=entrypoint_id,
        plugin_ids=[plugin_id],
    )
    artifact_plugin_response = dioptra_client.entrypoints.artifact_plugins.create(
        entrypoint_id=entrypoint_id,
        artifact_plugin_ids=[plugin_id],
    )

    assert plugin_response.status_code == HTTPStatus.OK
    assert artifact_plugin_response.status_code == HTTPStatus.OK
    assert [plugin_snapshot["id"] for plugin_snapshot in plugin_response.json()] == [
        plugin_id
    ]
    assert [
        plugin_snapshot["id"] for plugin_snapshot in artifact_plugin_response.json()
    ] == [plugin_id]


def test_get_plugin_snapshot_by_id_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that plugins associated with entrypoints can be retrieved by id.
    Given an authenticated user, registered entrypoints, and registered plugins,
    this test validates the following sequence of actions:
    - A user retrieves a plugin ref associated with the entrypoints by its id.
    """
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    expected_plugin_id = registered_plugin_with_files["plugin"]["id"]
    assert_retrieving_plugin_snapshots_by_id_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        plugin_id=expected_plugin_id,
        expected=expected_plugin_id,
    )

def test_delete_plugin_snapshot_by_id_for_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """A plugin required by the graph cannot be removed from the entrypoint."""
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    plugin_id_to_delete = registered_plugin_with_files["plugin"]["id"]
    response = dioptra_client.entrypoints.plugins.delete_by_id(
        entrypoint_id=entrypoint_id, plugin_id=plugin_id_to_delete
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert_retrieving_all_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[plugin_id_to_delete],
    )

@pytest.mark.parametrize("operation", ["remove", "sync"])
@pytest.mark.parametrize("valid", [False, True])
def test_plugin_changes_validate_prospective_snapshot(
    client,
    auth_account,
    registered_plugin_parameter_types,
    db_session,
    operation,
    valid,
):
    """Association changes validate all choices against their prospective snapshots."""
    group_id = auth_account["default_group_id"]
    string_id = registered_plugin_parameter_types["string"]["id"]
    plugins = []
    files = []
    file_payloads = []
    for name in ("a", "b"):
        response = client.post(
            "/api/v1/plugins/", json={"name": name, "group": group_id}
        )
        assert response.status_code == HTTPStatus.OK, response.json
        plugins.append(response.json["id"])
        payload = {
            "filename": "tasks.py",
            "contents": "# plugin tasks",
            "tasks": {
                "functions": [
                    {
                        "name": f"task_{name}",
                        "inputParams": [
                            {"name": "input_param", "parameterType": string_id}
                        ],
                        "outputParams": [{"name": "value", "parameterType": string_id}],
                    }
                ]
            },
        }
        response = client.post(f"/api/v1/plugins/{plugins[-1]}/files", json=payload)
        assert response.status_code == HTTPStatus.OK, response.json
        files.append(response.json["id"])
        file_payloads.append(payload)

    graph = textwrap.dedent("""\
        choose:
          ?implementation:
            ?outputs: [value]
            use_b:
              task_b:
                input_param: $input_param
            use_a:
              task_a:
                input_param: $input_param
    """)
    if operation == "remove" and valid:
        graph = "choose:\n  task_b:\n    input_param: $input_param\n"
    response = client.post(
        "/api/v1/entrypoints/",
        json={
            "name": "plugin-association-validation",
            "group": group_id,
            "plugins": plugins,
            "taskGraph": graph,
            "parameters": [
                {
                    "name": "input_param",
                    "parameterType": "string",
                    "defaultValue": "value",
                }
            ],
        },
    )
    assert response.status_code == HTTPStatus.OK, response.json
    before = response.json
    url = f"/api/v1/entrypoints/{before['id']}"

    if operation == "sync":
        payload = {**file_payloads[0], "description": "new plugin snapshot"}
        if not valid:
            payload["tasks"] = {"functions": []}
        response = client.put(
            f"/api/v1/plugins/{plugins[0]}/files/{files[0]}", json=payload
        )
        assert response.status_code == HTTPStatus.OK, response.json

    # Plugin updates legitimately change latestSnapshot metadata on old references.
    before = client.get(url).json
    associations_before = client.get(f"{url}/plugins").json
    counts_before = _entrypoint_row_counts(db_session)
    if operation == "remove":
        response = client.delete(f"{url}/plugins/{plugins[0]}")
    else:
        response = client.post(f"{url}/plugins", json={"plugins": [plugins[0]]})
    assert response.status_code == (
        HTTPStatus.OK if valid else HTTPStatus.BAD_REQUEST
    ), response.json
    db_session.commit()
    after = client.get(url).json
    associations_after = client.get(f"{url}/plugins").json
    assert (
        client.get(f"{url}/snapshots/{after['snapshot']}/swaps").status_code
        == HTTPStatus.OK
    )
    if not valid:
        assert "task_a" in str(response.json)
        assert after == before
        assert associations_after == associations_before
        assert _entrypoint_row_counts(db_session) == counts_before
    else:
        assert after["snapshot"] != before["snapshot"]
        assert next(p for p in associations_after if p["id"] == plugins[1]) == next(
            p for p in associations_before if p["id"] == plugins[1]
        )
        if operation == "remove":
            assert [p["id"] for p in associations_after] == [plugins[1]]
        else:
            old_a = next(p for p in associations_before if p["id"] == plugins[0])
            new_a = next(p for p in associations_after if p["id"] == plugins[0])
            assert new_a["snapshotId"] != old_a["snapshotId"]


@pytest.fixture
def entrypoint_interface_lifecycle(
    dioptra_client, auth_account, registered_plugin_parameter_types
):
    """Save two tuple-output tasks before publishing their changed interfaces."""
    group = auth_account["default_group_id"]
    string = registered_plugin_parameter_types["string"]["id"]
    response = dioptra_client.plugin_parameter_types.create(
        group_id=group,
        name="string_pair",
        structure={"tuple": ["string", "string"]},
    )
    assert response.status_code == HTTPStatus.OK, response.text
    pair = response.json()["id"]
    plugins, files, tasks, pins = [], [], [], {}
    for name in ("a", "b"):
        response = dioptra_client.plugins.create(name=name, group_id=group)
        assert response.status_code == HTTPStatus.OK, response.text
        plugins.append(response.json()["id"])
        task = {
            "name": f"task_{name}",
            "inputParams": [],
            "outputParams": [{"name": "pair", "parameterType": pair}],
        }
        response = dioptra_client.plugins.files.create(
            plugin_id=plugins[-1],
            filename="tasks.py",
            contents=f"def task_{name}():\n    return ('one', 'two')\n",
            function_tasks=[task],
        )
        assert response.status_code == HTTPStatus.OK, response.text
        files.append(response.json()["id"])
        tasks.append(task)
        pins[plugins[-1]] = dioptra_client.plugins.get_by_id(plugins[-1]).json()[
            "snapshot"
        ]

    graph = {
        "choose": {
            "?implementation": {
                "?outputs": ["value"],
                "use_a": {"task_a": []},
                "use_b": {"task_b": []},
            }
        }
    }
    old_graph = yaml.safe_dump(graph, sort_keys=False)
    graph["choose"]["?implementation"]["?outputs"] = ["first", "second"]
    new_graph = yaml.safe_dump(graph, sort_keys=False)
    response = dioptra_client.entrypoints.create(
        name="interface-lifecycle",
        group_id=group,
        plugins=plugins,
        task_graph=old_graph,
    )
    assert response.status_code == HTTPStatus.OK, response.text
    saved = response.json()
    configs = {}
    for alias in ("use_a", "use_b"):
        response = dioptra_client.entrypoints.snapshots.get_config(
            entrypoint_id=saved["id"],
            entrypoint_snapshot_id=saved["snapshot"],
            swap_parameters={"implementation": alias},
        )
        assert response.status_code == HTTPStatus.OK, response.text
        configs[alias] = response.json()
        assert response.json()["tasks"]["task_a"]["outputs"] == {"pair": "string_pair"}
        assert response.json()["tasks"]["task_b"]["outputs"] == {"pair": "string_pair"}

    def publish(index, *, split_outputs=False, required_input=False, description="new"):
        task = {**tasks[index]}
        if split_outputs:
            task["outputParams"] = [
                {"name": name, "parameterType": string} for name in ("x", "y")
            ]
        if required_input:
            task["inputParams"] = [
                {"name": "value", "parameterType": string, "required": True}
            ]
        response = dioptra_client.plugins.files.modify_by_id(
            plugin_id=plugins[index],
            plugin_file_id=files[index],
            filename="tasks.py",
            contents=f"def task_{('a', 'b')[index]}():\n    return ('one', 'two')\n",
            description=description,
            function_tasks=[task],
        )
        assert response.status_code == HTTPStatus.OK, response.text
        response = dioptra_client.plugins.get_by_id(plugins[index])
        assert response.status_code == HTTPStatus.OK, response.text
        return response.json()["snapshot"]

    return {
        "entrypoint": saved,
        "plugins": plugins,
        "pins": pins,
        "old_graph": old_graph,
        "new_graph": new_graph,
        "configs": configs,
        "publish": publish,
    }


@pytest.fixture
def entrypoint_binding_selection(
    dioptra_client, auth_account, registered_plugin_parameter_types
):
    """Save a valid scalar-task graph for binding eligibility and persistence checks."""
    group = auth_account["default_group_id"]
    string = registered_plugin_parameter_types["string"]["id"]
    plugins, files, tasks, pins = [], [], [], {}
    for name in ("a", "b"):
        response = dioptra_client.plugins.create(group_id=group, name=name)
        assert response.status_code == HTTPStatus.OK, response.text
        plugin_id = response.json()["id"]
        plugins.append(plugin_id)
        task = {
            "name": f"task_{name}",
            "inputParams": [],
            "outputParams": [{"name": "value", "parameterType": string}],
        }
        tasks.append(task)
        response = dioptra_client.plugins.files.create(
            plugin_id=plugin_id,
            filename="tasks.py",
            contents=f"def task_{name}():\n    return 'value'\n",
            function_tasks=[task],
        )
        assert response.status_code == HTTPStatus.OK, response.text
        files.append(response.json()["id"])
        pins[plugin_id] = dioptra_client.plugins.get_by_id(plugin_id).json()["snapshot"]
    graph = "first:\n  task_a: []\nsecond:\n  task_b: []\n"
    response = dioptra_client.entrypoints.create(
        group_id=group, name="binding-selection", task_graph=graph, plugins=plugins
    )
    assert response.status_code == HTTPStatus.OK, response.text

    def publish(index, *, required_input=False, description="new"):
        task = {**tasks[index]}
        if required_input:
            task["inputParams"] = [
                {"name": "value", "parameterType": string, "required": True}
            ]
        result = dioptra_client.plugins.files.modify_by_id(
            plugin_id=plugins[index],
            plugin_file_id=files[index],
            filename="tasks.py",
            contents=f"def task_{('a', 'b')[index]}():\n    return 'value'\n",
            function_tasks=[task],
            description=description,
        )
        assert result.status_code == HTTPStatus.OK, result.text
        return dioptra_client.plugins.get_by_id(plugins[index]).json()["snapshot"]

    return {
        "entrypoint": response.json(),
        "plugins": plugins,
        "pins": pins,
        "old_graph": graph,
        "publish": publish,
    }


def _entrypoint_lifecycle_state(db_session, entrypoint_id):
    """Read all saved graphs, exact bindings, queue links, and related row counts."""
    # Flush after a rejection so later commits cannot conceal partial changes.
    db_session.commit()
    db_session.expire_all()
    snapshots = db_session.scalars(
        select(models.EntryPoint).where(models.EntryPoint.resource_id == entrypoint_id)
    ).all()
    return {
        "counts": _entrypoint_row_counts(db_session),
        "dependencies": sorted(
            tuple(row)
            for row in db_session.execute(
                select(resource_dependencies_table).where(
                    resource_dependencies_table.c.parent_resource_id == entrypoint_id
                )
            )
        ),
        "snapshots": {
            snapshot.resource_snapshot_id: {
                "graph": snapshot.task_graph,
                "plugins": {
                    binding.plugin.resource_id: binding.plugin.resource_snapshot_id
                    for binding in snapshot.entry_point_plugins
                },
                "artifact_plugins": {
                    binding.plugin.resource_id: binding.plugin.resource_snapshot_id
                    for binding in snapshot.entry_point_artifact_plugins
                },
            }
            for snapshot in snapshots
        },
    }


def _combined_interface_update(dependency_injector, entrypoint, graph, plugins):
    """Exercise the existing resource-ID service control used by import UPDATE."""
    return dependency_injector.get(EntrypointIdService).modify(
        entrypoint_id=entrypoint["id"],
        name=entrypoint["name"],
        description=entrypoint["description"],
        task_graph=graph,
        artifact_graph="",
        parameters=[],
        artifact_parameters=[],
        queue_ids=[],
        plugin_ids=plugins,
        artifact_plugin_ids=[],
    )


@pytest.mark.parametrize("first", ["graph", "plugins"])
def test_interface_lifecycle_public_orders_reject_intermediate_state(
    dioptra_client, entrypoint_interface_lifecycle, db_session, first
):
    """Reject graph-only and synchronization-only incompatible intermediate states."""
    case = entrypoint_interface_lifecycle
    entrypoint = case["entrypoint"]
    for index in range(2):
        case["publish"](index, split_outputs=True)
    before = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    state = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    assert state["snapshots"][entrypoint["snapshot"]]["plugins"] == case["pins"]

    for operation in (first, "plugins" if first == "graph" else "graph"):
        if operation == "graph":
            response = dioptra_client.entrypoints.modify_by_id(
                entrypoint["id"],
                entrypoint["name"],
                case["new_graph"],
                None,
                None,
                [],
                [],
                [],
                plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
                artifact_plugin_snapshot_ids=[
                    p["snapshotId"] for p in entrypoint["artifactPlugins"]
                ],
            )
            expected = "interface requires 2"
        else:
            response = dioptra_client.entrypoints.plugins.create(
                entrypoint["id"], case["plugins"]
            )
            expected = "interface requires 1"
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
        assert expected in response.text
        assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == state
        assert dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json() == before
    for alias, config in case["configs"].items():
        assert (
            dioptra_client.entrypoints.snapshots.get_config(
                entrypoint_id=entrypoint["id"],
                entrypoint_snapshot_id=entrypoint["snapshot"],
                swap_parameters={"implementation": alias},
            ).json()
            == config
        )


@pytest.mark.parametrize("advance_both", [False, True])
def test_interface_lifecycle_combined_candidate_is_atomic(
    dioptra_client,
    entrypoint_interface_lifecycle,
    dependency_injector,
    db_session,
    advance_both,
    actor_session,
    auth_account,
):
    """Require both changed swap tasks and preserve history on success or failure."""
    case = entrypoint_interface_lifecycle
    entrypoint = case["entrypoint"]
    latest = {
        plugin: case["publish"](index, split_outputs=True)
        for index, plugin in enumerate(case["plugins"])
    }
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    selected = case["plugins"] if advance_both else case["plugins"][:1]
    if not advance_both:
        with pytest.raises(EntrypointValidationError) as rejected:
            with actor_session(auth_account["id"]):
                _combined_interface_update(
                    dependency_injector, entrypoint, case["new_graph"], selected
                )
        assert "interface requires 2" in str(rejected.value._validation_error_dict)
        assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == before
        assert (
            dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()["snapshot"]
            == entrypoint["snapshot"]
        )
    else:
        with actor_session(auth_account["id"]):
            _combined_interface_update(
                dependency_injector, entrypoint, case["new_graph"], selected
            )
        saved = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
        after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
        assert saved["snapshot"] != entrypoint["snapshot"]
        assert after["snapshots"][saved["snapshot"]] == {
            "graph": case["new_graph"],
            "plugins": latest,
            "artifact_plugins": {},
        }
        assert len(after["snapshots"]) == len(before["snapshots"]) + 1
        assert after["dependencies"] == before["dependencies"]
        for alias in case["configs"]:
            response = dioptra_client.entrypoints.snapshots.get_config(
                entrypoint_id=entrypoint["id"],
                entrypoint_snapshot_id=saved["snapshot"],
                swap_parameters={"implementation": alias},
            )
            assert response.status_code == HTTPStatus.OK, response.json()
            assert response.json()["graph"]["choose"]["?implementation"][
                "?outputs"
            ] == [
                "first",
                "second",
            ]
            for task in ("task_a", "task_b"):
                assert response.json()["tasks"][task]["outputs"] == [
                    {"x": "string"},
                    {"y": "string"},
                ]
        assert (
            after["snapshots"][entrypoint["snapshot"]]
            == before["snapshots"][entrypoint["snapshot"]]
        )
    for alias, config in case["configs"].items():
        assert (
            dioptra_client.entrypoints.snapshots.get_config(
                entrypoint_id=entrypoint["id"],
                entrypoint_snapshot_id=entrypoint["snapshot"],
                swap_parameters={"implementation": alias},
            ).json()
            == config
        )


@pytest.mark.parametrize("selected_index", [0, 1])
def test_interface_lifecycle_combined_update_advances_plugins_independently(
    dioptra_client,
    entrypoint_interface_lifecycle,
    dependency_injector,
    db_session,
    selected_index,
    actor_session,
    auth_account,
):
    """Advance one compatible plugin while retaining the other plugin's pin."""
    case = entrypoint_interface_lifecycle
    entrypoint = case["entrypoint"]
    latest = {
        plugin: case["publish"](index) for index, plugin in enumerate(case["plugins"])
    }
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    selected = case["plugins"][selected_index]
    with actor_session(auth_account["id"]):
        _combined_interface_update(
            dependency_injector, entrypoint, case["old_graph"], [selected]
        )
    saved = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    assert after["snapshots"][saved["snapshot"]] == {
        "graph": case["old_graph"],
        "plugins": {**case["pins"], selected: latest[selected]},
        "artifact_plugins": {},
    }
    assert after["dependencies"] == before["dependencies"]
    assert (
        after["snapshots"][entrypoint["snapshot"]]
        == before["snapshots"][entrypoint["snapshot"]]
    )


@pytest.mark.parametrize("first", ["graph", "plugins"])
def test_interface_lifecycle_ordinary_signature_requires_combined_update(
    dioptra_client,
    entrypoint_binding_selection,
    db_session,
    first,
):
    """Coordinate a new required task input with its matching graph invocation."""
    case = entrypoint_binding_selection
    entrypoint = case["entrypoint"]
    old_graph = "choose:\n  task_a: []\n"
    new_graph = "choose:\n  task_a:\n    value: supplied\n"
    response = dioptra_client.entrypoints.modify_by_id(
        entrypoint["id"],
        entrypoint["name"],
        old_graph,
        None,
        None,
        [],
        [],
        [],
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint["artifactPlugins"]
        ],
    )
    assert response.status_code == HTTPStatus.OK, response.text
    original = response.json()
    latest = case["publish"](0, required_input=True)
    state = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    for operation in (first, "plugins" if first == "graph" else "graph"):
        if operation == "graph":
            response = dioptra_client.entrypoints.modify_by_id(
                entrypoint["id"],
                entrypoint["name"],
                new_graph,
                None,
                None,
                [],
                [],
                [],
                plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
                artifact_plugin_snapshot_ids=[
                    p["snapshotId"] for p in entrypoint["artifactPlugins"]
                ],
            )
        else:
            response = dioptra_client.entrypoints.plugins.create(
                entrypoint["id"], [case["plugins"][0]]
            )
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
        assert "value" in response.text
        assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == state
    selected = {**case["pins"], case["plugins"][0]: latest}
    for validate_only in (True, False):
        response = dioptra_client.entrypoints.modify_by_id(
            entrypoint["id"],
            entrypoint["name"],
            new_graph,
            None,
            None,
            [],
            [],
            [],
            plugin_snapshot_ids=list(selected.values()),
            artifact_plugin_snapshot_ids=[],
            validate_only=validate_only,
        )
        assert response.status_code == HTTPStatus.OK, response.text
        if validate_only:
            preview = response.json()
            assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == state
        else:
            saved = response.json()
            for representation in (preview, saved):
                representation["plugins"].sort(key=lambda plugin: plugin["id"])
            assert preview == {
                k: v
                for k, v in saved.items()
                if k not in ("snapshot", "snapshotCreatedOn", "lastModifiedOn")
            }
    after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    assert after["snapshots"][saved["snapshot"]] == {
        "graph": new_graph,
        "plugins": {**case["pins"], case["plugins"][0]: latest},
        "artifact_plugins": {},
    }
    assert after["dependencies"] == state["dependencies"]
    assert (
        after["snapshots"][original["snapshot"]]
        == state["snapshots"][original["snapshot"]]
    )
    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint_id=entrypoint["id"], entrypoint_snapshot_id=saved["snapshot"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["tasks"]["task_a"]["inputs"] == [
        {"name": "value", "type": "string", "required": True}
    ]


@pytest.mark.parametrize("publish_between", [False, True])
def test_interface_lifecycle_combined_retry_resolves_latest_resource_ids(
    dioptra_client,
    entrypoint_interface_lifecycle,
    dependency_injector,
    db_session,
    publish_between,
    actor_session,
    auth_account,
):
    """Characterize resource-ID retries and separate content from snapshot history."""
    case = entrypoint_interface_lifecycle
    entrypoint = case["entrypoint"]
    pins = {
        plugin: case["publish"](index, split_outputs=True)
        for index, plugin in enumerate(case["plugins"])
    }
    with actor_session(auth_account["id"]):
        _combined_interface_update(
            dependency_injector, entrypoint, case["new_graph"], case["plugins"]
        )
    first = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    if publish_between:
        pins[case["plugins"][0]] = case["publish"](
            0, split_outputs=True, description="published between retries"
        )
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    with actor_session(auth_account["id"]):
        _combined_interface_update(
            dependency_injector, entrypoint, case["new_graph"], case["plugins"]
        )
    second = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    assert second["snapshot"] != first["snapshot"]
    assert after["snapshots"][second["snapshot"]] == {
        "graph": case["new_graph"],
        "plugins": pins,
        "artifact_plugins": {},
    }
    assert (
        after["snapshots"][first["snapshot"]] == before["snapshots"][first["snapshot"]]
    )
    assert after["dependencies"] == before["dependencies"]
    assert after["counts"]["entry_points"] == before["counts"]["entry_points"] + 1
    assert (
        after["counts"]["resource_snapshots"]
        == before["counts"]["resource_snapshots"] + 1
    )
    if not publish_between:
        assert (
            after["snapshots"][second["snapshot"]]
            == after["snapshots"][first["snapshot"]]
        )
    else:
        assert (
            after["snapshots"][second["snapshot"]]["plugins"]
            != after["snapshots"][first["snapshot"]]["plugins"]
        )


def test_interface_lifecycle_unchanged_put_creates_history_snapshots(
    dioptra_client, entrypoint_interface_lifecycle, db_session
):
    """Preserve effective content and bindings while each unchanged PUT saves history."""
    case = entrypoint_interface_lifecycle
    previous = case["entrypoint"]
    before = _entrypoint_lifecycle_state(db_session, previous["id"])
    effective = before["snapshots"][previous["snapshot"]]
    for _ in range(2):
        response = dioptra_client.entrypoints.modify_by_id(
            previous["id"],
            previous["name"],
            case["old_graph"],
            None,
            None,
            [],
            [],
            [],
            plugin_snapshot_ids=[p["snapshotId"] for p in previous["plugins"]],
            artifact_plugin_snapshot_ids=[
                p["snapshotId"] for p in previous["artifactPlugins"]
            ],
        )
        assert response.status_code == HTTPStatus.OK, response.text
        saved = response.json()
        assert dioptra_client.entrypoints.get_by_id(saved["id"]).json() == saved
        after = _entrypoint_lifecycle_state(db_session, saved["id"])
        assert saved["snapshot"] != previous["snapshot"]
        assert after["snapshots"][saved["snapshot"]] == effective
        assert after["snapshots"][previous["snapshot"]] == effective
        assert after["dependencies"] == before["dependencies"]
        for table, count in before["counts"].items():
            increment = {
                "resource_snapshots": 1,
                "entry_points": 1,
                "entry_point_plugins": 2,
            }.get(table, 0)
            assert after["counts"][table] == count + increment
        for field in ("name", "description", "taskGraph", "parameters", "queues"):
            assert saved[field] == previous[field]
        previous, before = saved, after


def _interface_update_payload(case):
    """Build a complete PUT from the saved lifecycle candidate."""
    entrypoint = case["entrypoint"]
    return {
        "name": entrypoint["name"],
        "taskGraph": case["old_graph"],
        "pluginSnapshotIds": list(case["pins"].values()),
        "artifactPluginSnapshotIds": [],
    }


@pytest.mark.parametrize("advance_both", [False, True])
def test_put_interface_replacement_is_atomic(
    dioptra_client, entrypoint_interface_lifecycle, db_session, advance_both
):
    """Preview then save the edited graph and exact bindings as one candidate."""
    case = entrypoint_interface_lifecycle
    entrypoint = case["entrypoint"]
    latest = {
        plugin: case["publish"](index, split_outputs=True)
        for index, plugin in enumerate(case["plugins"])
    }
    payload = _interface_update_payload(case)
    payload["taskGraph"] = case["new_graph"]
    selected = (
        latest
        if advance_both
        else {**case["pins"], case["plugins"][0]: latest[case["plugins"][0]]}
    )
    payload["pluginSnapshotIds"] = list(selected.values())
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    results = []
    for validate_only in (True, False):
        response = _request_entrypoint_candidate(
            dioptra_client, payload, entrypoint["id"], validate_only=validate_only
        )
        assert response.status_code == (
            HTTPStatus.OK if advance_both else HTTPStatus.BAD_REQUEST
        ), response.text
        result = response.json()
        results.append(result)
        after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
        if validate_only or not advance_both:
            assert after == before
        else:
            assert after["snapshots"][result["snapshot"]] == {
                "graph": case["new_graph"],
                "plugins": latest,
                "artifact_plugins": {},
            }
            assert (
                after["snapshots"][entrypoint["snapshot"]]
                == before["snapshots"][entrypoint["snapshot"]]
            )
            assert after["dependencies"] == before["dependencies"]
            for alias in case["configs"]:
                config = dioptra_client.entrypoints.snapshots.get_config(
                    entrypoint_id=entrypoint["id"],
                    entrypoint_snapshot_id=result["snapshot"],
                    swap_parameters={"implementation": alias},
                )
                assert config.status_code == HTTPStatus.OK, config.text
                for task in ("task_a", "task_b"):
                    assert config.json()["tasks"][task]["outputs"] == [
                        {"x": "string"},
                        {"y": "string"},
                    ]
        if advance_both:
            assert {p["id"]: p["snapshotId"] for p in result["plugins"]} == latest
            result["plugins"].sort(key=lambda plugin: plugin["id"])
        else:
            assert "interface requires 2" in str(result["detail"]["reason"])
    if advance_both:
        assert results[0] == {
            k: v
            for k, v in results[1].items()
            if k not in ("snapshot", "snapshotCreatedOn", "lastModifiedOn")
        }
    else:
        assert {k: v for k, v in results[0].items() if k != "originating_path"} == {
            k: v for k, v in results[1].items() if k != "originating_path"
        }


@pytest.mark.parametrize("selected_index", [0, 1])
def test_put_independent_selection_and_retry_after_publication(
    dioptra_client, entrypoint_binding_selection, db_session, selected_index
):
    """Retain and advance independently, then keep accepted pins after publication."""
    case = entrypoint_binding_selection
    entrypoint = case["entrypoint"]
    latest = {
        plugin: case["publish"](index) for index, plugin in enumerate(case["plugins"])
    }
    selected = {
        **case["pins"],
        case["plugins"][selected_index]: latest[case["plugins"][selected_index]],
    }
    first = None
    for _ in range(2):
        response = dioptra_client.entrypoints.modify_by_id(
            entrypoint["id"],
            entrypoint["name"],
            case["old_graph"],
            None,
            None,
            [],
            [],
            [],
            plugin_snapshot_ids=list(selected.values()),
            artifact_plugin_snapshot_ids=[],
        )
        assert response.status_code == HTTPStatus.OK, response.text
        saved = response.json()
        state = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
        assert state["snapshots"][saved["snapshot"]]["plugins"] == selected
        if first:
            assert saved["snapshot"] != first["snapshot"]
            assert (
                state["snapshots"][saved["snapshot"]]
                == state["snapshots"][first["snapshot"]]
            )
        else:
            first = saved
            case["publish"](selected_index, description="published after acceptance")


@pytest.mark.parametrize("role", ["pluginSnapshotIds", "artifactPluginSnapshotIds"])
@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "null",
        "wrong-resource",
        "unknown",
        "historical",
        "duplicate",
        "two-snapshots",
    ],
)
def test_put_invalid_snapshot_selections_leave_persistence_unchanged(
    dioptra_client, entrypoint_binding_selection, db_session, role, problem
):
    """Reject each selection for its intended reason in preview and save."""
    case = entrypoint_binding_selection
    entrypoint = case["entrypoint"]
    a, b = case["plugins"]
    if role == "artifactPluginSnapshotIds" and problem == "two-snapshots":
        # Both A IDs individually qualify, so an eligibility error cannot conceal
        # failure to reject two snapshots of the same artifact plugin.
        response = dioptra_client.entrypoints.artifact_plugins.create(
            entrypoint_id=entrypoint["id"], artifact_plugin_ids=[a]
        )
        assert response.status_code == HTTPStatus.OK, response.text
        bound = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
        assert {p["id"]: p["snapshotId"] for p in bound["artifactPlugins"]} == {
            a: case["pins"][a]
        }
    payload = _interface_update_payload(case)
    if problem == "missing":
        payload.pop(role)
    elif problem == "null":
        payload[role] = None
    else:
        if problem == "wrong-resource":
            invalid_ids = [entrypoint["snapshot"]]
        elif problem == "unknown":
            invalid_ids = [999999]
        elif problem == "historical":
            stale = case["publish"](0)
            case["publish"](0, description="latest")
            invalid_ids = [stale]
        elif problem == "duplicate":
            invalid_ids = [case["pins"][a], case["pins"][a]]
        else:
            latest = case["publish"](0)
            invalid_ids = [latest, case["pins"][a]]
        # Preserve every unaffected task reference in the complete selection.
        payload[role] = invalid_ids + (
            [case["pins"][b]] if role == "pluginSnapshotIds" else []
        )
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    results = []
    for validate_only in (True, False):
        if problem in ("missing", "null"):
            # Required client arguments cannot express omitted lists, and null
            # is outside their list contract. Use the fixture's native adapter.
            response = dioptra_client.entrypoints._session.put(
                dioptra_client.entrypoints.url,
                str(entrypoint["id"]),
                json_=payload,
                params={"validateOnly": validate_only},
            )
        else:
            response = _request_entrypoint_candidate(
                dioptra_client, payload, entrypoint["id"], validate_only=validate_only
            )
        expected = (
            HTTPStatus.NOT_FOUND
            if problem in ("wrong-resource", "unknown")
            else HTTPStatus.BAD_REQUEST
        )
        assert response.status_code == expected, response.text
        result = response.json()
        results.append(result)
        if problem in ("missing", "null"):
            message = (
                "Missing data for required field."
                if problem == "missing"
                else "Field may not be null."
            )
            assert result["errors"][role] == [message]
        elif problem in ("wrong-resource", "unknown"):
            assert result["error"] == "EntityDoesNotExistError"
            assert result["detail"]["plugin_snapshot_id"] == invalid_ids[0]
        else:
            selected_role = "task" if role == "pluginSnapshotIds" else "artifact"
            message = (
                f"Plugin snapshot {stale} must be the currently bound or latest snapshot for its {selected_role} role."
                if problem == "historical"
                else f"Select only one snapshot per {selected_role} plugin."
            )
            assert result["error"] == "EntrypointValidationError"
            assert result["detail"]["reason"] == {"schema_issues": [message]}
        assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == before
    assert {k: v for k, v in results[0].items() if k != "originating_path"} == {
        k: v for k, v in results[1].items() if k != "originating_path"
    }


@pytest.mark.parametrize("retain_as_artifacts", [False, True])
def test_put_empty_task_list_requires_valid_complete_graph(
    dioptra_client, entrypoint_binding_selection, db_session, retain_as_artifacts
):
    """Neither an empty task role nor artifact-role pins satisfy task references."""
    case = entrypoint_binding_selection
    payload = _interface_update_payload(case)
    payload["pluginSnapshotIds"] = []
    if retain_as_artifacts:
        payload["artifactPluginSnapshotIds"] = list(case["pins"].values())
    before = _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"])
    results = []
    for validate_only in (True, False):
        response = _request_entrypoint_candidate(
            dioptra_client,
            payload,
            case["entrypoint"]["id"],
            validate_only=validate_only,
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
        result = response.json()
        assert result["error"] == "EntrypointValidationError"
        assert result["detail"]["reason"] == {
            "schema_issues": ["schema.error: In tasks section: {} should be non-empty"]
        }
        results.append(result)
        assert (
            _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"]) == before
        )
    assert {k: v for k, v in results[0].items() if k != "originating_path"} == {
        k: v for k, v in results[1].items() if k != "originating_path"
    }


@pytest.mark.parametrize("remaining_role", ["task", "artifact", "neither"])
@pytest.mark.parametrize("advanced_role", ["task", "artifact"])
def test_put_dual_roles_replace_bindings_and_associations(
    dioptra_client,
    entrypoint_binding_selection,
    db_session,
    remaining_role,
    advanced_role,
):
    """Maintain independent role pins and remove each omitted role association."""
    case = entrypoint_binding_selection
    entrypoint = case["entrypoint"]
    a, b = case["plugins"]
    response = dioptra_client.entrypoints.artifact_plugins.create(
        entrypoint_id=case["entrypoint"]["id"], artifact_plugin_ids=[a]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    old = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    latest = case["publish"](0)
    payload = _interface_update_payload(case)
    task_pin = latest if advanced_role == "task" else case["pins"][a]
    artifact_pin = latest if advanced_role == "artifact" else case["pins"][a]
    payload["artifactPluginSnapshotIds"] = [artifact_pin]
    payload["pluginSnapshotIds"] = [task_pin, case["pins"][b]]
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    both = response.json()
    state = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    assert state["snapshots"][both["snapshot"]] == {
        "graph": case["old_graph"],
        "plugins": {a: task_pin, b: case["pins"][b]},
        "artifact_plugins": {a: artifact_pin},
    }
    assert state["dependencies"] == []
    assert state["snapshots"][old["snapshot"]] == {
        "graph": case["old_graph"],
        "plugins": case["pins"],
        "artifact_plugins": {a: case["pins"][a]},
    }
    payload["taskGraph"] = "choose:\n  task_b: []\n"
    payload["pluginSnapshotIds"] = [case["pins"][b]] + (
        [task_pin] if remaining_role == "task" else []
    )
    payload["artifactPluginSnapshotIds"] = (
        [artifact_pin] if remaining_role == "artifact" else []
    )
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    after = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    selected = after["snapshots"][response.json()["snapshot"]]
    assert selected["plugins"] == {
        b: case["pins"][b],
        **({a: task_pin} if remaining_role == "task" else {}),
    }
    assert selected["artifact_plugins"] == (
        {a: artifact_pin} if remaining_role == "artifact" else {}
    )
    assert after["dependencies"] == []
    for snapshot_id in (entrypoint["snapshot"], old["snapshot"], both["snapshot"]):
        assert after["snapshots"][snapshot_id] == state["snapshots"][snapshot_id]


@pytest.mark.parametrize("role", ["pluginSnapshotIds", "artifactPluginSnapshotIds"])
def test_put_new_association_requires_latest_in_its_role(
    dioptra_client, entrypoint_binding_selection, db_session, role
):
    """A pin current in another role is ineligible for a new association."""
    case = entrypoint_binding_selection
    a, b = case["plugins"]
    payload = _interface_update_payload(case)
    payload["taskGraph"] = "choose:\n  task_b: []\n"
    payload["pluginSnapshotIds"] = [case["pins"][b]]
    if role == "pluginSnapshotIds":
        payload["artifactPluginSnapshotIds"] = [case["pins"][a]]
    else:
        payload["pluginSnapshotIds"].append(case["pins"][a])
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    latest = case["publish"](0)
    payload[role].append(case["pins"][a])
    before = _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"])
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.json()
    assert _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"]) == before
    payload[role][-1] = latest
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    field = "plugins" if role == "pluginSnapshotIds" else "artifactPlugins"
    assert {p["id"]: p["snapshotId"] for p in response.json()[field]}[a] == latest


@pytest.mark.parametrize("role", ["pluginSnapshotIds", "artifactPluginSnapshotIds"])
@pytest.mark.parametrize("problem", ["deleted", "inaccessible"])
def test_put_snapshot_selection_checks_resource_access_and_deletion(
    dioptra_client,
    entrypoint_binding_selection,
    db_session,
    registered_users,
    role,
    problem,
):
    """Snapshot identifiers do not bypass resource restrictions in either mode."""
    case = entrypoint_binding_selection
    a, b = case["plugins"]
    resource = db_session.get(models.Resource, a)
    if problem == "deleted":
        response = dioptra_client.plugins.delete_by_id(a)
        assert response.status_code == HTTPStatus.OK, response.text
    else:
        owner = db_session.get(models.User, registered_users["user2"]["id"])
        resource.owner = models.Group(name="private-plugin-group", creator=owner, public=False)
        db_session.commit()
    payload = _interface_update_payload(case)
    if role == "artifactPluginSnapshotIds":
        payload[role] = [case["pins"][a]]
        payload["taskGraph"] = "choose:\n  task_b: []\n"
        payload["pluginSnapshotIds"] = [case["pins"][b]]
    before = _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"])
    results = []
    for validate_only in (True, False):
        response = _request_entrypoint_candidate(
            dioptra_client,
            payload,
            case["entrypoint"]["id"],
            validate_only=validate_only,
        )
        assert response.status_code == (
            HTTPStatus.LOCKED if problem == "deleted" else HTTPStatus.NOT_FOUND
        ), response.text
        result = response.json()
        assert result["error"] == (
            "EntityDeletedError" if problem == "deleted" else "EntityDoesNotExistError"
        )
        results.append(result)
        assert (
            _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"]) == before
        )
    assert {k: v for k, v in results[0].items() if k != "originating_path"} == {
        k: v for k, v in results[1].items() if k != "originating_path"
    }


def test_put_accepted_snapshot_is_not_substituted_after_plugin_publication(
    dioptra_client,
    entrypoint_binding_selection,
    dependency_injector,
    monkeypatch,
    db_session,
):
    """Publish after eligibility and validate/save the originally selected IDs."""
    case = entrypoint_binding_selection
    selected = case["publish"](0)
    payload = _interface_update_payload(case)
    payload["pluginSnapshotIds"][0] = selected
    validation = SwapsValidationService.raise_validation_errors
    published = []

    def publish_then_validate(self, **kwargs):
        plugin = dependency_injector.get(PluginIdService).modify(
            plugin_id=case["plugins"][0],
            name="a",
            description="published after eligibility",
            error_if_not_found=True,
        )["plugin"]
        published.append(plugin.resource_snapshot_id)
        return validation(self, **kwargs)

    monkeypatch.setattr(
        SwapsValidationService, "raise_validation_errors", publish_then_validate
    )
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    assert len(published) == 1 and published[0] != selected
    state = _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"])
    assert (
        state["snapshots"][response.json()["snapshot"]]["plugins"][case["plugins"][0]]
        == selected
    )


@pytest.mark.parametrize("role", ["task", "artifact"])
def test_put_eligibility_uses_current_database_latest_with_cached_resource(
    dioptra_client, entrypoint_binding_selection, monkeypatch, db_session, role
):
    """A stale ORM latest value cannot qualify an unbound historical selection."""
    case = entrypoint_binding_selection
    a, b = case["plugins"]
    stale = case["publish"](0)
    latest = case["publish"](0, description="latest before selection")
    payload = _interface_update_payload(case)
    if role == "task":
        payload["pluginSnapshotIds"][0] = stale
    else:
        payload["taskGraph"] = "choose:\n  task_b: []\n"
        payload["pluginSnapshotIds"] = [case["pins"][b]]
        payload["artifactPluginSnapshotIds"] = [stale]
    select_snapshots = EntrypointIdService._select_plugin_snapshots
    checked = []

    def select_with_cached_latest(self, snapshot_ids, current_plugins, selected_role):
        if selected_role == role:
            resource = self._uow.session.get(models.Resource, a)
            assert resource.latest_snapshot_id == latest
            set_committed_value(resource, "latest_snapshot_id", stale)
            checked.append(True)
        return select_snapshots(self, snapshot_ids, current_plugins, selected_role)

    monkeypatch.setattr(
        EntrypointIdService, "_select_plugin_snapshots", select_with_cached_latest
    )
    before = _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"])
    response = _request_entrypoint_candidate(
        dioptra_client, payload, case["entrypoint"]["id"]
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.json()
    assert "currently bound or latest" in str(response.json())
    assert checked == [True]
    assert _entrypoint_lifecycle_state(db_session, case["entrypoint"]["id"]) == before


def test_put_removes_omitted_deleted_bindings_from_candidate_associations(
    dioptra_client, entrypoint_binding_selection, db_session
):
    """Preview then remove deleted old bindings using replacement associations."""
    case = entrypoint_binding_selection
    a, b = case["plugins"]
    entrypoint_id = case["entrypoint"]["id"]
    response = dioptra_client.entrypoints.artifact_plugins.create(
        entrypoint_id=entrypoint_id, artifact_plugin_ids=[a]
    )
    assert response.status_code == HTTPStatus.OK, response.text
    response = dioptra_client.plugins.delete_by_id(a)
    assert response.status_code == HTTPStatus.OK, response.text
    payload = _interface_update_payload(case)
    payload["taskGraph"] = "choose:\n  task_b: []\n"
    payload["pluginSnapshotIds"] = [case["pins"][b]]
    before = _entrypoint_lifecycle_state(db_session, entrypoint_id)
    results = []
    for validate_only in (True, False):
        response = _request_entrypoint_candidate(
            dioptra_client, payload, entrypoint_id, validate_only=validate_only
        )
        assert response.status_code == HTTPStatus.OK, response.text
        result = response.json()
        results.append(result)
        assert [p["id"] for p in result["plugins"]] == [b]
        assert result["artifactPlugins"] == []
        after = _entrypoint_lifecycle_state(db_session, entrypoint_id)
        if validate_only:
            assert after == before
        else:
            assert after["dependencies"] == before["dependencies"]
            assert len(after["snapshots"]) == len(before["snapshots"]) + 1
            for snapshot_id, snapshot in before["snapshots"].items():
                assert after["snapshots"][snapshot_id] == snapshot
    assert results[0] == {
        k: v
        for k, v in results[1].items()
        if k not in ("snapshot", "snapshotCreatedOn", "lastModifiedOn")
    }


def test_put_name_conflict_rolls_back_replaced_associations(
    dioptra_client,
    entrypoint_binding_selection,
    registered_queues,
    db_session,
    monkeypatch,
):
    """Roll back flushed replacement links when snapshot persistence rejects a name."""
    case = entrypoint_binding_selection
    a, b = case["plugins"]
    entrypoint = case["entrypoint"]
    response = dioptra_client.entrypoints.artifact_plugins.create(
        entrypoint_id=case["entrypoint"]["id"], artifact_plugin_ids=[a]
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    original = dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json()
    response = dioptra_client.entrypoints.create(
        name="occupied",
        group_id=entrypoint["group"]["id"],
        task_graph="choose:\n  task_b: []\n",
        plugins=[b],
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    queue = next(iter(registered_queues.values()))["id"]
    payload = _interface_update_payload(case)
    payload.update(
        {
            "name": "occupied",
            "taskGraph": "choose:\n  task_b: []\n",
            "pluginSnapshotIds": [case["pins"][b]],
            "queues": [queue],
        }
    )
    before = _entrypoint_lifecycle_state(db_session, entrypoint["id"])
    persist = EntrypointRepository.create_snapshot
    replaced = []

    def inspect_dependencies_then_persist(self, candidate):
        self.session.flush()
        dependencies = candidate.resource.children
        replaced.append({resource.resource_id for resource in dependencies})
        assert replaced[-1] == {queue}
        assert candidate.resource.latest_snapshot_id == original["snapshot"]
        return persist(self, candidate)

    monkeypatch.setattr(
        EntrypointRepository, "create_snapshot", inspect_dependencies_then_persist
    )
    results = []
    for validate_only in (True, False):
        calls_before = len(replaced)
        response = _request_entrypoint_candidate(
            dioptra_client, payload, entrypoint["id"], validate_only=validate_only
        )
        assert response.status_code == HTTPStatus.CONFLICT, response.text
        assert response.json()["error"] == "EntityExistsError"
        assert replaced[calls_before:] == [{queue}]
        assert _entrypoint_lifecycle_state(db_session, entrypoint["id"]) == before
        assert dioptra_client.entrypoints.get_by_id(entrypoint["id"]).json() == original
        results.append(response.json())
    assert replaced == [{queue}, {queue}]
    assert {k: v for k, v in results[0].items() if k != "originating_path"} == {
        k: v for k, v in results[1].items() if k != "originating_path"
    }


@pytest.mark.parametrize("deleted_role", ["plugins", "artifactPlugins"])
def test_new_entrypoint_snapshots_reject_retained_deleted_plugins(
    client,
    dioptra_client,
    auth_account,
    entrypoint_binding_selection,
    registered_plugins,
    db_session,
    deleted_role,
):
    """Retained deleted bindings block new snapshots, but can be removed."""
    deleted_id, graph_plugin_id = entrypoint_binding_selection["plugins"]
    other_id = registered_plugins["plugin1"]["id"]
    new_id = registered_plugins["plugin2"]["id"]
    response = dioptra_client.entrypoints.create(
        group_id=auth_account["default_group_id"],
        name="deleted-binding",
        task_graph="only:\n  task_b: []\n",
        plugins=[graph_plugin_id, other_id]
        + ([deleted_id] if deleted_role == "plugins" else []),
        artifact_plugins=[other_id]
        + ([deleted_id] if deleted_role == "artifactPlugins" else []),
    )
    assert response.status_code == HTTPStatus.OK, response.text
    entrypoint = response.json()
    entrypoint_id = entrypoint["id"]
    url = f"/api/v1/entrypoints/{entrypoint_id}"
    assert dioptra_client.plugins.delete_by_id(deleted_id).status_code == HTTPStatus.OK
    before = _entrypoint_lifecycle_state(db_session, entrypoint_id)

    for role in ("plugins", "artifactPlugins"):
        response = client.post(f"{url}/{role}", json={role: [new_id]})
        assert response.status_code == HTTPStatus.LOCKED, response.json
        assert _entrypoint_lifecycle_state(db_session, entrypoint_id) == before

    response = client.delete(f"{url}/{deleted_role}/{other_id}")
    assert response.status_code == HTTPStatus.LOCKED, response.json
    assert _entrypoint_lifecycle_state(db_session, entrypoint_id) == before

    response = client.delete(f"{url}/{deleted_role}/{deleted_id}")
    assert response.status_code == HTTPStatus.OK, response.json
    after = _entrypoint_lifecycle_state(db_session, entrypoint_id)
    assert len(after["snapshots"]) == len(before["snapshots"]) + 1
    for snapshot_id, snapshot in before["snapshots"].items():
        assert after["snapshots"][snapshot_id] == snapshot
    binding_key = "plugins" if deleted_role == "plugins" else "artifact_plugins"
    latest = dioptra_client.entrypoints.get_by_id(entrypoint_id).json()["snapshot"]
    assert deleted_id not in after["snapshots"][latest][binding_key]


def test_delete_task_plugin_preserves_shared_artifact_plugin(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    entrypoint_binding_selection: dict[str, Any],
) -> None:
    """Deleting a task plugin keeps the same plugin's artifact role attached."""
    plugin_id, graph_plugin_id = entrypoint_binding_selection["plugins"]
    response = dioptra_client.entrypoints.create(
        group_id=auth_account["groups"][0]["id"],
        name="shared_plugin_delete_task",
        task_graph="only:\n  task_b: []\n",
        artifact_graph="",
        description="Entrypoint with shared task and artifact plugin.",
        parameters=[],
        artifact_parameters=[],
        queues=[],
        plugins=[plugin_id, graph_plugin_id],
        artifact_plugins=[plugin_id],
    )
    assert response.status_code == HTTPStatus.OK
    entrypoint_id = response.json()["id"]

    response = dioptra_client.entrypoints.plugins.delete_by_id(
        entrypoint_id=entrypoint_id,
        plugin_id=plugin_id,
    )
    assert response.status_code == HTTPStatus.OK

    assert_retrieving_all_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[graph_plugin_id],
    )
    assert_retrieving_all_artifact_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[plugin_id],
    )

    response = dioptra_client.entrypoints.artifact_plugins.delete_by_id(
        entrypoint_id=entrypoint_id,
        artifact_plugin_id=plugin_id,
    )
    assert response.status_code == HTTPStatus.OK
    assert_retrieving_all_artifact_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[],
    )


def test_delete_artifact_plugin_preserves_shared_task_plugin(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
) -> None:
    """Deleting an artifact plugin keeps the same plugin's task role attached."""
    plugin_id = registered_plugin_with_files["plugin"]["id"]
    response = dioptra_client.entrypoints.create(
        group_id=auth_account["groups"][0]["id"],
        name="shared_plugin_delete_artifact",
        task_graph="message:\n  hello_world: world\n",
        artifact_graph="",
        description="Entrypoint with shared task and artifact plugin.",
        parameters=[],
        artifact_parameters=[],
        queues=[],
        plugins=[plugin_id],
        artifact_plugins=[plugin_id],
    )
    assert response.status_code == HTTPStatus.OK
    entrypoint_id = response.json()["id"]

    response = dioptra_client.entrypoints.artifact_plugins.delete_by_id(
        entrypoint_id=entrypoint_id,
        artifact_plugin_id=plugin_id,
    )
    assert response.status_code == HTTPStatus.OK

    assert_retrieving_all_artifact_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[],
    )
    assert_retrieving_all_plugin_snapshots_for_entrypoint_works(
        dioptra_client,
        entrypoint_id=entrypoint_id,
        expected=[plugin_id],
    )

def test_append_plugins_to_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that appending plugins to a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint3"]
    entrypoint_id = entrypoint_to_delete["id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    expected_plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    response = dioptra_client.entrypoints.plugins.create(
        entrypoint_id=entrypoint_id, plugin_ids=expected_plugin_ids
    )
    assert response.status_code == HTTPStatus.LOCKED

def test_delete_plugin_from_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that deleting a plugin from a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint1"]
    entrypoint_id = entrypoint_to_delete["id"]
    plugin_id_to_delete = registered_plugin_with_files["plugin"]["id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    response = dioptra_client.entrypoints.plugins.delete_by_id(
        entrypoint_id=entrypoint_id, plugin_id=plugin_id_to_delete
    )
    assert response.status_code == HTTPStatus.LOCKED

def test_append_artifact_plugins_to_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_artifact_plugins: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that appending artifact plugins to a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint3"]
    entrypoint_id = entrypoint_to_delete["id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    expected_plugin_ids = [registered_artifact_plugins["artifact_plugin"]["plugin_id"]]
    response = dioptra_client.entrypoints.artifact_plugins.create(
        entrypoint_id=entrypoint_id, artifact_plugin_ids=expected_plugin_ids
    )
    assert response.status_code == HTTPStatus.LOCKED

def test_delete_artifact_plugin_from_deleted_entrypoint_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_artifact_plugins: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> None:
    """Test that deleting an artifact plugin from a deleted entrypoint fails."""
    entrypoint_to_delete = registered_entrypoints["entrypoint1"]
    entrypoint_id = entrypoint_to_delete["id"]
    artifact_plugin_id = registered_artifact_plugins["artifact_plugin"]["plugin_id"]

    dioptra_client.entrypoints.delete_by_id(entrypoint_id)

    response = dioptra_client.entrypoints.artifact_plugins.delete_by_id(
        entrypoint_id=entrypoint_id, artifact_plugin_id=artifact_plugin_id
    )
    assert response.status_code == HTTPStatus.LOCKED

def test_create_entrypoint_with_empty_queues_plugins_params(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
) -> None:
    """Verify that API can register entry-point with empty arrays for queues, plugins, and params

    Args:
        dioptra_client (DioptraClient[DioptraResponseProtocol]): Client
        auth_account (dict[str, Any]): Account
    """
    user_id = auth_account["id"]
    group_id = auth_account["groups"][0]["id"]

    parameters = [
        {
            "name": "my_entrypoint_param_1",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
        {
            "name": "my_entrypoint_param_2",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
    ]
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]


    empty_entry_point = {
        "user_id": user_id,
        "group_id": group_id,
        "name": "test_entrypoint_3Empties",
        "description": "new test entrypoint #1 With 3 []s",
        "parameters": parameters,
        "plugins": plugin_ids,
        "artifact_plugins": [],
        "queues": [],
        "task_graph": textwrap.dedent(
            """# my entrypoint graph
                message:
                  hello_world:  "test_entrypoint_3Empties"
                """
        ),
        "artifact_graph": "",
    }
    assert_registering_entrypoint_with_no_queues_succeeds(
        dioptra_client=dioptra_client,
        entry_point=empty_entry_point,
        assert_message="Failed to create EntryPoint with EMPTY queues parameter: [queues=[]]",
    )

def test_create_entrypoint_with_none_queues_plugins_params(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_with_files: dict[str, Any]
) -> None:
    """Tests that queues, plugins and parameters can be None-s

    Args:
        dioptra_client (DioptraClient[DioptraResponseProtocol]): Client
        auth_account (dict[str, Any]): Account
    """
    user_id = auth_account["id"]
    group_id = auth_account["groups"][0]["id"]
    
    
    parameters = [
        {
            "name": "my_entrypoint_param_1",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
        {
            "name": "my_entrypoint_param_2",
            "defaultValue": "my_value",
            "parameterType": "string",
        },
    ]
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]

    none_entry_point = {
        "user_id": user_id,
        "group_id": group_id,
        "name": "test_entrypoint_3Nones",
        "description": "new test entrypoint #2 With 3 Nones",
        "parameters": parameters,
        "plugins": plugin_ids,
        "artifact_plugins": None,
        "queues": None,
        "task_graph": textwrap.dedent(
            """# my entrypoint graph
                message:
                    hello_world:  "test_entrypoint_3Nones"
                """
        ),
        "artifact_graph": "",
    }
    assert_registering_entrypoint_with_no_queues_succeeds(
        dioptra_client=dioptra_client,
        entry_point=none_entry_point,
        assert_message="Failed to create EntryPoint with None queue: [queues=None]",
    )

test_cases_for_file = {}

test_cases_for_file["no_swap_test"] = [
    {
        "swaps": {},
        "globals": ["global1", "global6", "global12"],
        "sort_order": [
            ["step1", "step3", "step4", "step2"],
        ],
        "active_plugins": ["plugin1", "plugin9", "plugin13"],
    },
]

test_cases_for_file["swap_test"] = [
    {
        "swaps": {"step2_choice": "taskalias1", "step3_choice": "taskalias3"},
        "globals": ["global1", "global3", "global6", "global9"],
        "sort_order": [  # it can be any of these three orders
            ["step1", "step2", "step3", "step4"],
            ["step1", "step3", "step2", "step4"],
            ["step1", "step3", "step4", "step2"],
        ],
        "active_plugins": ["plugin1", "plugin9"],
    },
    {
        "swaps": {"step2_choice": "taskalias1", "step3_choice": "taskalias3,v3"},
        "globals": ["global1", "global3", "global6", "global12"],
        "sort_order": [["step1", "step2", "step3", "step4"]],
        "active_plugins": ["plugin1", "plugin9"],
    },
    {
        "swaps": {"step2_choice": "taskalias1:v2", "step3_choice": "taskalias3"},
        "globals": ["global1", "global6", "global9"],
        "sort_order": [["step1", "step3", "step4", "step2"]],
        "active_plugins": ["plugin1", "plugin9", "plugin13"],
    },
    {
        "swaps": {"step2_choice": "taskalias1:v2", "step3_choice": "taskalias3,v3"},
        "globals": ["global1", "global6", "global12"],
        "sort_order": [["step1", "step3", "step4", "step2"]],
        "active_plugins": ["plugin1", "plugin9", "plugin13"],
    },
]

def _test_dynamic_globals_endpoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    file: str,
):
    test_cases = test_cases_for_file[file]

    for case in test_cases:
        swaps = case["swaps"]

        expected_globals = case["globals"]
        expected_sort_order = case["sort_order"]
        expected_active_plugins = case["active_plugins"]

        evaluated = (
            dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
                entrypoint_id=registered_swap_entrypoints[file]["id"],
                entrypoint_snapshot_id=registered_swap_entrypoints[file][
                    "snapshot"
                ],
                swaps=swaps,
            ).json()
        )

        entrypoint_params = evaluated["entrypointParams"]
        assert set(expected_globals) == {
            parameter["name"] for parameter in entrypoint_params
        }
        for parameter in entrypoint_params:
            assert parameter == {
                "name": parameter["name"],
                "defaultValue": "default",
                "parameterType": "string",
            }

        assert evaluated["topologicalSort"] in expected_sort_order
        assert len(expected_active_plugins) == len(evaluated["activePlugins"])
        for plugin in evaluated["activePlugins"]:
            assert plugin["name"] in expected_active_plugins

def test_dynamic_globals_endpoint_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    _test_dynamic_globals_endpoint(
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_swap_entrypoints=registered_swap_entrypoints,
        file="swap_test"
    )

def test_dynamic_globals_endpoint_with_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    _test_dynamic_globals_endpoint(
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_swap_entrypoints=registered_swap_entrypoints,
        file="no_swap_test"
    )

def test_dynamic_globals_endpoint_forgot_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    
    forgot_swaps = (
        dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
            entrypoint_id=registered_swap_entrypoints["swap_test"]["id"],
            entrypoint_snapshot_id=registered_swap_entrypoints["swap_test"][
                "snapshot"
            ],
            swaps={},
        )
    )
    assert forgot_swaps.status_code == HTTPStatus.BAD_REQUEST

def test_dynamic_globals_endpoint_without_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    _test_dynamic_globals_endpoint(
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_swap_entrypoints=registered_swap_entrypoints,
        file="no_swap_test"
    )


@pytest.mark.parametrize("query_string", [None, {}])
def test_dynamic_globals_endpoint_accepts_blank_swaps(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    query_string: dict[str, str] | None,
):
    entrypoint = registered_swap_entrypoints["no_swap_test"]
    response = client.get(
        f"/api/v1/entrypoints/{entrypoint['id']}/snapshots/"
        f"{entrypoint['snapshot']}/dynamicGlobalParameters",
        query_string=query_string,
    )

    assert response.status_code == HTTPStatus.OK
    assert {
        parameter["name"] for parameter in response.json["entrypointParams"]
    } == {
        "global1",
        "global6",
        "global12",
    }


def test_dynamic_globals_endpoint_too_many_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    file = "swap_test"

    test_cases = test_cases_for_file[file]

    for case in test_cases:
        swaps = case["swaps"]

        too_many = swaps
        too_many["extra"] = "task10"

        too_many_swaps = (
            dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
                entrypoint_id=registered_swap_entrypoints[file]["id"],
                entrypoint_snapshot_id=registered_swap_entrypoints[file][
                    "snapshot"
                ],
                swaps=swaps,
            )
        )

        assert too_many_swaps.status_code == HTTPStatus.BAD_REQUEST

def test_dynamic_globals_endpoint_nonexistent_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    file = "swap_test"
    test_cases = test_cases_for_file[file]

    for case in test_cases:
        swaps = case["swaps"]

        imaginary = swaps
        imaginary["step3_choice"] = "doesnt_exist2"

        imaginary_tasks = (
            dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
                entrypoint_id=registered_swap_entrypoints[file]["id"],
                entrypoint_snapshot_id=registered_swap_entrypoints[file][
                    "snapshot"
                ],
                swaps=swaps,
            )
        )

        assert imaginary_tasks.status_code == HTTPStatus.BAD_REQUEST

@pytest.fixture
def swap_payload(dioptra_client, auth_account, registered_plugin_parameter_types):
    """Register differently named producer outputs and build a two-swap request."""
    group = auth_account["default_group_id"]
    number = registered_plugin_parameter_types["number"]["id"]
    string = registered_plugin_parameter_types["string"]["id"]
    response = dioptra_client.plugins.create(name="interfaces", group_id=group)
    assert response.status_code == HTTPStatus.OK
    plugin_id = response.json()["id"]
    response = dioptra_client.plugins.files.create(
        plugin_id=plugin_id,
        filename="tasks.py",
        contents="# interface regression tasks",
        function_tasks=[
            {
                "name": "emit_x",
                "inputParams": [],
                "outputParams": [{"name": "x", "parameterType": number}],
            },
            {
                "name": "emit_y",
                "inputParams": [],
                "outputParams": [{"name": "y", "parameterType": number}],
            },
            {
                "name": "emit_string",
                "inputParams": [],
                "outputParams": [{"name": "y", "parameterType": string}],
            },
            {"name": "constant", "inputParams": [], "outputParams": []},
            {
                "name": "consume",
                "outputParams": [],
                "inputParams": [
                    {"name": "value", "parameterType": number, "required": True}
                ],
            },
        ],
    )
    assert response.status_code == HTTPStatus.OK, response.json()
    return {
        "name": "stable-interface",
        "group": group,
        "plugins": [plugin_id],
        "taskGraph": yaml.safe_dump(
            {
                "producer": {
                    "?producer-choice": {
                        "?outputs": ["value"],
                        "x-output": {"emit_x": []},
                        "y-output": {"emit_y": []},
                    }
                },
                "consumer": {
                    "?consumer-choice": {
                        "?outputs": [],
                        "independent": {"constant": []},
                        "use-value": {"consume": {"value": "$producer.value"}},
                    }
                },
            },
            sort_keys=False,
        ),
    }


@pytest.mark.parametrize("modifying", [False, True])
def test_save_and_dry_run_accept_swap_interfaces(
    dioptra_client, swap_payload, modifying
):
    """Accept canonical swap interfaces on both save and dry-run create/modify paths."""
    entrypoint_id, swap_payload = _prepare_entrypoint_request(
        dioptra_client, swap_payload, modifying
    )
    preview = _request_entrypoint_candidate(
        dioptra_client, swap_payload, entrypoint_id, validate_only=True
    )
    assert preview.status_code == HTTPStatus.OK, preview.json()
    saved = _request_entrypoint_candidate(dioptra_client, swap_payload, entrypoint_id)
    assert saved.status_code == HTTPStatus.OK, saved.json()


def test_entrypoint_config_preserves_swap_interfaces(client, swap_payload):
    """Return selected aliases and canonical interfaces without renaming tasks.

    Both producers must work with the consuming choice, including the nondefault
    combination that previously failed when registered output names differed.
    """
    saved = client.post("/api/v1/entrypoints/", json=swap_payload)
    assert saved.status_code == HTTPStatus.OK, saved.json
    config_url = f"/api/v1/entrypoints/{saved.json['id']}/snapshots/{saved.json['snapshot']}/config"
    graph = yaml.safe_load(swap_payload["taskGraph"])
    # Include the formerly omitted nondefault producer + consuming choice pair.
    for producer in ("x-output", "y-output"):
        selections = {
            "swaps[producer-choice]": producer,
            "swaps[consumer-choice]": "use-value",
        }
        response = client.get(config_url, query_string=selections)
        assert response.status_code == HTTPStatus.OK, response.json
        config = response.json
        assert config["graph"] == {
            "producer": {
                "?producer-choice": {
                    "?outputs": ["value"],
                    producer: graph["producer"]["?producer-choice"][producer],
                }
            },
            "consumer": {
                "?consumer-choice": {
                    "?outputs": [],
                    "use-value": graph["consumer"]["?consumer-choice"]["use-value"],
                }
            },
        }
        assert set(config["tasks"]) == {
            "emit_x",
            "emit_y",
            "emit_string",
            "constant",
            "consume",
        }
        assert config["tasks"]["emit_x"]["outputs"] == {"x": "number"}
        assert config["tasks"]["emit_y"]["outputs"] == {"y": "number"}


@pytest.mark.parametrize(
    "problem, modifying",
    [
        ("registered-name", False),
        ("output-count", False),
        ("output-type", False),
        ("missing-interface", False),
        ("invalid-input", False),
        ("registered-name", True),
        ("output-type", True),
    ],
)
def test_invalid_interfaces_and_inputs_rejected_before_save(
    dioptra_client, swap_payload, problem, modifying
):
    """Return categorized validation errors for invalid interfaces and choice inputs.

    Save and dry-run requests must reject all five failure categories on create;
    noncanonical references and output-type mismatches also check the modify path.
    """
    entrypoint_id, swap_payload = _prepare_entrypoint_request(
        dioptra_client, swap_payload, modifying
    )
    graph = yaml.safe_load(swap_payload["taskGraph"])
    producer = graph["producer"]["?producer-choice"]
    consumer = graph["consumer"]["?consumer-choice"]
    if problem == "registered-name":
        consumer["use-value"]["consume"]["value"] = "$producer.x"
        category = "rendered_validation_errors"
        expected = "unrecognized output: x"
    elif problem == "output-count":
        producer["?outputs"] = []
        category = "swap_issues"
        expected = "interface requires 0"
    elif problem == "output-type":
        producer["y-output"] = {"emit_string": []}
        category = "swap_issues"
        expected = "mismatched output types"
    elif problem == "missing-interface":
        del producer["?outputs"]
        category = "schema_issues"
        expected = None
    else:
        consumer["use-value"] = {"consume": []}
        category = "rendered_validation_errors"
        expected = (
            'In step "consumer": illegal task invocation: required task '
            "parameter is not assigned a value: value"
        )
    invalid = {
        **swap_payload,
        "taskGraph": yaml.safe_dump(graph, sort_keys=False),
    }
    for preview in (True, False):
        response = _request_entrypoint_candidate(
            dioptra_client, invalid, entrypoint_id, validate_only=preview
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.json()
        messages = response.json()["detail"]["reason"][category]
        if category == "rendered_validation_errors":
            assert all("[Swap combination {" in message for message in messages)
        assert messages
        if expected is not None:
            assert any(expected in message for message in messages), messages


def test_validate_swaps_graph(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that the validation logic works for a swaps graph via ``create``.
    """
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]

    swaps_graph = textwrap.dedent("""
          # Swaps graph with swappable tasks
          step1:
            task1:
              input_param: $input_param
          step2:
            ?step2_choice:
              ?outputs: [output]
              alias1:
                task2:
                  input_param: $input_param
              alias2:
                task: task3
                args: [$input_param]
          step3:
            task4:
              input_param: $input_param
    """)

    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name="test_swaps_graph",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    assert create_response.status_code == HTTPStatus.OK
    assert modify_response.status_code == HTTPStatus.OK


def test_validate_entrypoint_with_plugin_in_both_roles(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
) -> None:
    """Test validation when one plugin is both a task and artifact plugin."""
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]
    task_graph = textwrap.dedent(
        """
        step1:
          task1:
            input_param: $input_param
        """
    )
    parameters = [
        {
            "name": "input_param",
            "defaultValue": "test_value",
            "parameterType": "string",
        }
    ]

    validation_response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name="test_plugin_in_both_roles_validation",
        task_graph=task_graph,
        plugins=[plugin_id],
        artifact_plugins=[plugin_id],
        parameters=parameters,
        validate_only=True,
    )

    assert validation_response.status_code == HTTPStatus.OK

    create_response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name="test_plugin_in_both_roles",
        task_graph=task_graph,
        plugins=[plugin_id],
        artifact_plugins=[plugin_id],
        parameters=parameters,
    )

    assert create_response.status_code == HTTPStatus.OK
    entrypoint = create_response.json()
    assert [plugin["id"] for plugin in entrypoint["plugins"]] == [plugin_id]
    assert [plugin["id"] for plugin in entrypoint["artifactPlugins"]] == [plugin_id]

    modify_response = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint["id"],
        name=entrypoint["name"],
        description=entrypoint["description"],
        task_graph=task_graph,
        artifact_graph=entrypoint["artifactGraph"],
        parameters=parameters,
        artifact_parameters=entrypoint["artifactParameters"],
        queues=[],
        validate_only=True,
        plugin_snapshot_ids=[p["snapshotId"] for p in entrypoint["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in entrypoint["artifactPlugins"]
        ],
    )

    assert modify_response.status_code == HTTPStatus.OK


def test_validate_non_swaps_graph(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
) -> None:
    """Test that the validate function can validate a swaps graph.
    """
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]

    swaps_graph = textwrap.dedent("""
        # Graph graph with no swaps
          step1:
            task1:
              input_param: $input_param
          step3:
            task4:
              input_param: $input_param
    """)

    response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name="test_ep_2",
        task_graph=swaps_graph,
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        plugins=[plugin_id],
        validate_only=True,
    )

    assert response.status_code == HTTPStatus.OK

def test_validate_swaps_graph_bad_schema(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that the validate function can validate a swaps with a bad schema.
    """
    group_id = auth_account["default_group_id"]

    bad_schema_graph = textwrap.dedent("""
          step1:
            ?step1_choice:
              ?outputs: []
              task: []
              kwargs: []
    """) # for keyword invocations, task must be a string, and kwargs must be an object

    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name="test_ep_bad_schema",
        task_graph=bad_schema_graph,
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        plugins=[registered_swaps_validation_plugin["plugin_id"]],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    assert create_response.status_code == HTTPStatus.BAD_REQUEST
    assert modify_response.status_code == HTTPStatus.BAD_REQUEST

    validation_result = create_response.json()["detail"]["reason"]
    assert "schema_issues" in validation_result
    assert len(validation_result["schema_issues"]) > 0

    validation_result = modify_response.json()["detail"]["reason"]
    assert "schema_issues" in validation_result
    assert len(validation_result["schema_issues"]) > 0


def test_validate_swaps_graph_invalid_yaml(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that invalid YAML returns a client error via create and modify."""
    invalid_yaml_graph = textwrap.dedent(
        """
        aaa:
          task: multiply_numbers
          kwargs:
            num1: $num1
            num2
        """
    )

    create_response, modify_response = _test_create_and_modify(
        group_id=auth_account["default_group_id"],
        name="test_invalid_yaml",
        task_graph=invalid_yaml_graph,
        plugins=[registered_swaps_validation_plugin["plugin_id"]],
        parameters=[],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types,
    )

    for response in (create_response, modify_response):
        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.json()["error"] == "InvalidYamlError"
        assert response.json()["message"].startswith(
            "Bad Request - Failed to parse entrypoint task graph YAML:"
        )
        assert response.json()["detail"] == {}


def test_validate_swaps_graph_missing_globals(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that the validate function can validate a swaps with missing global parameters.
    """
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]

    swaps_graph = textwrap.dedent("""
        step1:
            task1:
                input_param: $missing_param1
        step2:
            ?step2_choice:
                ?outputs: [output]
                alias1:
                    task2:
                        input_param: $missing_param2
                alias2:
                    task3:
                        input_param: $missing_param3
    """)
    
    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name="test_missing_globals",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        validate_only=False,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    assert create_response.status_code == HTTPStatus.BAD_REQUEST

    validation_result = create_response.json()["detail"]["reason"]
    assert "missing_global_params" in validation_result
    assert "missing_param1" in validation_result["missing_global_params"]
    assert "missing_param2" in validation_result["missing_global_params"]
    assert "missing_param3" in validation_result["missing_global_params"]

def test_validate_swaps_graph_duplicate_swap_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that the validation logic catches duplicate swap names."""
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]

    swaps_graph = textwrap.dedent(
        """
        step1:
          ?dup_swap:
            ?outputs: [output]
            alias1:
              task1:
                input_param: $input_param
        step2:
          ?dup_swap:
            ?outputs: [output]
            alias2:
              task2:
                input_param: $input_param
        """
    )

    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name="test_duplicate_swap_name",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types,
    )

    assert create_response.status_code == HTTPStatus.BAD_REQUEST
    assert modify_response.status_code == HTTPStatus.BAD_REQUEST

    error_detail = create_response.json()["detail"]["reason"]
    assert "swap_issues" in error_detail
    assert any("Duplicate swap name" in issue for issue in error_detail["swap_issues"])


@pytest.mark.parametrize("validate_only", [True, False])
def test_validate_swaps_graph_multiple_swaps_per_step(
    validate_only: bool,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that a graph step cannot contain multiple swaps."""
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]

    swaps_graph = textwrap.dedent(
        """
        step_name:
          ?math_swap:
            ?outputs: [output]
            add:
              task1:
                input_param: $input_param
          ?string_swap:
            ?outputs: [output]
            hi:
              task2:
                input_param: $input_param
        """
    )

    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name=f"test_multiple_swaps_per_step_{validate_only}",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        validate_only=validate_only,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types,
    )

    for response in (create_response, modify_response):
        assert response.status_code == HTTPStatus.BAD_REQUEST
        error_detail = response.json()["detail"]["reason"]
        assert "swap_issues" in error_detail
        assert any(
            "contains multiple swaps" in issue
            for issue in error_detail["swap_issues"]
        )


def test_validate_swaps_graph_rendered_errors(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swaps_validation_plugin: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that the validate function can validate a swaps graph with errors after rendering.
    """
    group_id = auth_account["default_group_id"]
    plugin_id = registered_swaps_validation_plugin["plugin_id"]
    swaps_graph = textwrap.dedent("""
        step1:
            task1:
                input_param: $input_param
        step2:
            ?step2_choice:
                ?outputs: [output]
                alias1:
                    task2:
                        input_param: $input_param
                alias2:
                    task: non_existent_task
                    args: [$input_param]
    """)

    create_response, modify_response = _test_create_and_modify(
        group_id=group_id,
        name="test_rendered_errors",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[
            {
                "name": "input_param",
                "defaultValue": "test_value",
                "parameterType": "string",
            }
        ],
        validate_only=False,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    assert create_response.status_code == HTTPStatus.BAD_REQUEST
    assert modify_response.status_code == HTTPStatus.BAD_REQUEST

    validation_result = create_response.json()["detail"]["reason"]
    assert any("non_existent_task" in error for error in validation_result["swap_issues"])

    validation_result = modify_response.json()["detail"]["reason"]
    assert any("non_existent_task" in error for error in validation_result["swap_issues"])


# -- Tests -----------------------------------------------------------------------------


def test_validate_unrendered_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that correct entrypoint inputs pass validation.

    Given an authenticated user, this test validates the following sequence of actions:

    - A user creates the plugin "hello_world".
    - A user adds a plugin file with a single task "hello_world".
    - The user correctly sets up a proposed entrypoint input consisting of a task graph
      and global parameters.
    - The entrypoint input validates successfully.
    """
    response = _create_valid_entrypoint(dioptra_client, auth_account, registered_plugin_parameter_types)

    assert (
        response.status_code == HTTPStatus.OK
    )

def _create_valid_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
    name: str | None = None,
    plugins: list[int] | None = None
):

    # Create a plugin
    registered_plugin = dioptra_client.plugins.create(
        group_id=auth_account["default_group_id"],
        name="hello_world",
        description="The hello world plugin.",
    ).json()

    # Add a plugin file with a single task
    filename = "tasks.py"
    description = "The task plugin file for hello world."
    contents = textwrap.dedent(
        """"from dioptra import pyplugs

        @pyplugs.register
        def hello_world(name: str) -> str:
            return f'Hello, {name}!'"
        """
    )
    string_parameter_type = registered_plugin_parameter_types["string"]
    tasks = [
        {
            "name": "hello_world",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "greeting",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
    ]
    dioptra_client.plugins.files.create(
        plugin_id=registered_plugin["id"],
        filename=filename,
        description=description,
        contents=contents,
        function_tasks=tasks,
        artifact_tasks=None,
    )

    # Set up the entrypoint inputs
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        hello_step:
          hello_world:
            name: $name
        """
    )
    parameters = [
        {
            "name": "name",
            "defaultValue": "User",
            "parameterType": "string",
        },
    ]

    plugin_ids = [registered_plugin["id"], *(plugins or [])]

    response = dioptra_client.entrypoints.create(
        group_id=auth_account["default_group_id"],
        name=name or "test_invalid_task",
        task_graph=task_graph,
        plugins=plugin_ids,
        parameters=parameters,
        validate_only=False,
    )

    return response

def _test_create_and_modify(
    group_id: int,
    name: str,
    task_graph: str,
    plugins: list[int],
    parameters: list[dict[str, Any]],
    validate_only: bool,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
):
    create_response = dioptra_client.entrypoints.create(
        group_id=group_id,
        name=name,
        task_graph=task_graph,
        plugins=plugins,
        parameters=parameters,
        validate_only=validate_only,
    )

    response = _create_valid_entrypoint(
        dioptra_client,
        auth_account,
        registered_plugin_parameter_types,
        plugins=plugins,
        name=name + "_to_modify",
    )

    modify_response = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=response.json()["id"],
        name=name + "_to_modify",
        description="updated",
        task_graph=task_graph,
        parameters=parameters,
        artifact_graph="",
        artifact_parameters=[],
        queues=[],
        validate_only=validate_only,
        plugin_snapshot_ids=[p["snapshotId"] for p in response.json()["plugins"]],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"] for p in response.json()["artifactPlugins"]
        ],
    )

    return create_response, modify_response



def test_validate_unrendered_entrypoint_with_error(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test that an incorrect entrypoint input fails validation.

    Given an authenticated user, this test validates the following sequence of actions:

    - A user creates the plugin "hello_world".
    - A user adds a plugin file with a single task "hello_world".
    - The user incorrectly sets up a proposed entrypoint input consisting of a task
      graph and global parameters. The task graph misspells the task "hello_world" as
      "hello_wrld".
    - The entrypoint input fails validation.
    """
    # Create a plugin
    registered_plugin = dioptra_client.plugins.create(
        group_id=auth_account["default_group_id"],
        name="hello_world_def",
        description="The hello world plugin.",
    ).json()

    # Add a plugin file with a single task
    filename = "tasks.py"
    description = "The task plugin file for hello world."
    contents = textwrap.dedent(
        """"from dioptra import pyplugs

        @pyplugs.register
        def hello_world(name: str) -> str:
            return f'Hello, {name}!'"
        """
    )
    string_parameter_type = registered_plugin_parameter_types["string"]
    tasks = [
        {
            "name": "hello_world",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "greeting",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
    ]
    dioptra_client.plugins.files.create(
        plugin_id=registered_plugin["id"],
        filename=filename,
        description=description,
        contents=contents,
        function_tasks=tasks,
        artifact_tasks=None,
    )

    # Set up the entrypoint inputs with an unregistered task.
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        hello_step:
          task: hello_wrld
          kwargs:
            name: $name
        """
    )
    parameters = [
        {
            "name": "name",
            "defaultValue": "User",
            "parameterType": "string",
        },
    ]

    create_response, modify_response = _test_create_and_modify(
        group_id=auth_account["default_group_id"],
        name="test_mixed_output_error",
        task_graph=task_graph,
        plugins=[registered_plugin["id"]],
        parameters=parameters,
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    for response in (create_response, modify_response):
        assert response.status_code == HTTPStatus.BAD_REQUEST
        validation_result = response.json()["detail"]["reason"]
        assert "swap_issues" in validation_result
        assert any(
            "hello_step" in issue and "hello_wrld" in issue
            for issue in validation_result["swap_issues"]
        )

def test_validate_swaps_graph_success(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_multi_task_plugin: int,
    registered_plugin_parameter_types: dict[str, Any],
) -> None:
    """Test a valid swaps graph.
    """
    plugin_id = registered_multi_task_plugin

    swaps_graph = textwrap.dedent(
        """
        step1:
          ?swap1:
            ?outputs: [result]
            alias1:
              task_one: arthur
            alias2:
              task: task_two
              args: [lancelot]
            alias3:
              task: task_three
              kwargs:
                name: galahad
        measure:
          task_int: $step1

        """
    )

    create_response, modify_response = _test_create_and_modify(
        group_id=auth_account["default_group_id"],
        name="test_swaps_graph",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    assert (
        create_response.status_code == HTTPStatus.OK
    )
    assert (
        modify_response.status_code == HTTPStatus.OK
    )

def test_validate_swaps_graph_invalid_task(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_multi_task_plugin: int,
    registered_plugin_parameter_types: dict[str, Any]
) -> None:
    """Test that use of nonexistent tasks in a swap returns an error.
    """

    plugin_id = registered_multi_task_plugin

    swaps_graph = textwrap.dedent(
        """
        step1:
          ?swap1:
            ?outputs: [result]
            alias1:
              task: nonexistent_task
        """
    )

    create_response, modify_response = _test_create_and_modify(
        group_id=auth_account["default_group_id"],
        name="test_swaps_graph_invalid_task",
        task_graph=swaps_graph,
        plugins=[plugin_id],
        parameters=[],
        validate_only=True,
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_plugin_parameter_types=registered_plugin_parameter_types
    )

    create_error_details = create_response.json()['detail']['reason']
    modify_error_details = modify_response.json()['detail']['reason']

    assert (
        create_response.status_code == HTTPStatus.BAD_REQUEST        
        and len(create_error_details["swap_issues"]) > 0
    )
    assert (
        modify_response.status_code == HTTPStatus.BAD_REQUEST
        and len(modify_error_details["swap_issues"]) > 0
    )


def test_entrypoint_swaps_config(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    entrypoint = registered_swap_entrypoints["swap_test"]

    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], swap_parameters={"step2_choice": "taskalias1:v2", "step3_choice": "taskalias3,v3"}
    )

    assert response.status_code == HTTPStatus.OK

    response_json = response.json()
    for step, swap, alias, task in (
        ("step2", "?step2_choice", "taskalias1:v2", "task10"),
        ("step3", "?step3_choice", "taskalias3,v3", "task2"),
    ):
        declaration = response_json["graph"][step][swap]
        assert set(declaration) == {"?outputs", alias}
        assert declaration["?outputs"] == ["out"]
        assert task in declaration[alias]

    for endpoint in ("config", "dynamicGlobalParameters"):
        url = (
            f"/api/v1/entrypoints/{entrypoint['id']}/snapshots/"
            f"{entrypoint['snapshot']}/{endpoint}"
        )
        for duplicate in ("taskalias1:v2", "taskalias1"):
            response = client.get(url, query_string=[
                ("swaps[step2_choice]", "taskalias1:v2"),
                ("swaps[step2_choice]", duplicate),
                ("swaps[step3_choice]", "taskalias3,v3"),
            ])
            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert "exactly one alias" in response.get_data(as_text=True)

        for malformed in ("swaps", "swaps[step2_choice", "swaps[]"):
            response = client.get(url, query_string={malformed: "taskalias1:v2"})
            assert response.status_code == HTTPStatus.BAD_REQUEST

@pytest.mark.parametrize("sections", [None, ["graph"]])
def test_entrypoint_config_rejects_unresolved_rendered_task(
    client,
    dioptra_client,
    auth_account,
    registered_plugin_parameter_types,
    db_session,
    sections,
):
    group_id = auth_account["default_group_id"]
    string_id = registered_plugin_parameter_types["string"]["id"]
    plugin_ids = []
    for suffix in ("a", "b"):
        response = client.post(
            "/api/v1/plugins/",
            json={"name": f"plugin_{suffix}", "group": group_id},
        )
        assert response.status_code == HTTPStatus.OK, response.json
        plugin_ids.append(response.json["id"])
        response = client.post(
            f"/api/v1/plugins/{plugin_ids[-1]}/files",
            json={
                "filename": "tasks.py",
                "contents": "# task plugin",
                "tasks": {
                    "functions": [
                        {
                            "name": f"task_from_plugin_{suffix}",
                            "inputParams": [
                                {"name": "input_param", "parameterType": string_id}
                            ],
                            "outputParams": [
                                {"name": "value", "parameterType": string_id}
                            ],
                        }
                    ]
                },
            },
        )
        assert response.status_code == HTTPStatus.OK, response.json

    response = client.post(
        "/api/v1/entrypoints/",
        json={
            "name": "unresolved-task-config",
            "group": group_id,
            "plugins": plugin_ids,
            "parameters": [
                {
                    "name": "input_param",
                    "parameterType": "string",
                    "defaultValue": "value",
                }
            ],
            "taskGraph": textwrap.dedent("""\
                choose:
                  ?implementation:
                    ?outputs: [value]
                    use_plugin_a:
                      task_from_plugin_a:
                        input_param: $input_param
                    use_plugin_b:
                      task_from_plugin_b:
                        input_param: $input_param
            """),
        },
    )
    assert response.status_code == HTTPStatus.OK, response.json
    saved = response.json
    entrypoint = db_session.get(models.EntryPoint, saved["snapshot"])
    # Reproduce the removed association directly: DELETE now rejects this change.
    # Plugin A itself and the entrypoint's saved graph remain intact.
    removed = next(
        p
        for p in entrypoint.entry_point_plugins
        if p.plugin.resource_id == plugin_ids[0]
    )
    db_session.delete(removed)
    db_session.commit()

    response = dioptra_client.entrypoints.snapshots.get_config(
        saved["id"],
        saved["snapshot"],
        swap_parameters={"implementation": "use_plugin_a"},
        sections=sections,
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    errors = response.json()["detail"]["reason"]["rendered_validation_errors"]
    assert any(
        "unrecognized task plugin: task_from_plugin_a" in error for error in errors
    )

    # An unselected invalid choice does not invalidate the selected configuration.
    response = dioptra_client.entrypoints.snapshots.get_config(
        saved["id"],
        saved["snapshot"],
        swap_parameters={"implementation": "use_plugin_b"},
        sections=sections,
    )
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["graph"] == {
        "choose": {"?implementation": {
            "?outputs": ["value"],
            "use_plugin_b": {"task_from_plugin_b": {"input_param": "$input_param"}},
        }}
    }
    if sections:
        assert set(response.json()) == set(sections)
    else:
        assert set(response.json()["tasks"]) == {"task_from_plugin_b"}


@pytest.mark.parametrize(
    "partial, sections",
    [
        (False, ["graph"]),
        (False, ["tasks"]),
        (True, None),
        (True, ["graph"]),
        (True, ["tasks"]),
        (True, ["types", "graph"]),
    ],
)
def test_entrypoint_swaps_config_projection(client, swap_payload, partial, sections):
    """Preserve public names and unresolved choices when rendering and filtering.

    Requested sections must equal the corresponding unfiltered response, and
    partial renders must retain every unresolved alias and its output interface.
    """
    saved = client.post("/api/v1/entrypoints/", json=swap_payload)
    assert saved.status_code == HTTPStatus.OK, saved.json
    url = f"/api/v1/entrypoints/{saved.json['id']}/snapshots/{saved.json['snapshot']}/config"
    query = {"swaps[producer-choice]": "y-output", "partial": str(partial).lower()}
    if not partial:
        query["swaps[consumer-choice]"] = "use-value"
    response = client.get(url, query_string=query)
    assert response.status_code == HTTPStatus.OK, response.json
    config = response.json
    assert set(config) == {
        "graph",
        "tasks",
        "types",
        "parameters",
        "artifact_inputs",
        "artifact_outputs",
    }
    assert set(config["tasks"]) == {
        "emit_x",
        "emit_y",
        "emit_string",
        "constant",
        "consume",
    }
    expected_graph = yaml.safe_load(swap_payload["taskGraph"])
    del expected_graph["producer"]["?producer-choice"]["x-output"]
    if not partial:
        del expected_graph["consumer"]["?consumer-choice"]["independent"]
    # Partial renders must retain every unresolved alias and the output interface.
    assert config["graph"] == expected_graph
    if sections is not None:
        projected = client.get(
            url, query_string={**query, "sections": ",".join(sections)}
        )
        assert projected.status_code == HTTPStatus.OK, projected.json
        assert projected.json == {section: config[section] for section in sections}


@pytest.mark.parametrize("partial", [False, True])
def test_entrypoint_swaps_config_no_graph(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    partial: bool,
):
    entrypoint = registered_swap_entrypoints["swap_test"]

    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], partial=partial, sections=["types"]
    )

    assert response.status_code == HTTPStatus.OK

    response_json = response.json()

    assert 'types' in response_json


@pytest.mark.parametrize("sections", [["invalid"], ["graph", "invalid"]])
def test_entrypoint_swaps_config_invalid_sections(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    sections: list[str],
) -> None:
    entrypoint = registered_swap_entrypoints["swap_test"]

    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"],
        entrypoint["snapshot"],
        partial=True,
        sections=sections,
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST


def test_entrypoint_swaps_config_unspecified(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    entrypoint = registered_swap_entrypoints["swap_test"]

    # oops forgot to specify swaps
    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], swap_parameters={}
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST

    response_json = response.json()

    assert 'step2_choice' in response_json['message']
    assert 'step3_choice' in response_json['message']


def test_entrypoint_swaps_parameters_only_without_selections(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
) -> None:
    """Keep declared parameters available when a swap remains unselected."""
    entrypoint = registered_swap_entrypoints["swap_test"]
    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"],
        entrypoint["snapshot"],
        sections=["parameters"],
    )

    assert response.status_code == HTTPStatus.OK
    assert set(response.json()["parameters"]) == {
        parameter["name"] for parameter in entrypoint["parameters"]
    }


@pytest.mark.parametrize(
    ("exception_type", "expected_status"),
    [
        (ValueError, HTTPStatus.BAD_REQUEST),
        (RuntimeError, HTTPStatus.INTERNAL_SERVER_ERROR),
    ],
)
def test_entrypoint_parameters_config_classifies_rendering_errors(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_swap_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
    exception_type: type[Exception],
    expected_status: HTTPStatus,
) -> None:
    """Classify failures while rendering selected parameters-only configuration."""
    import dioptra.restapi.v1.entrypoints.service as entrypoints_service

    monkeypatch.setitem(client.application.config, "PROPAGATE_EXCEPTIONS", False)

    def fail_render(*args: Any, **kwargs: Any) -> None:
        raise exception_type("Injected rendering failure")

    monkeypatch.setattr(entrypoints_service, "render_swaps_graph", fail_render)
    entrypoint = registered_swap_entrypoints["swap_test"]
    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"],
        entrypoint["snapshot"],
        swap_parameters={
            "step2_choice": "taskalias1:v2",
            "step3_choice": "taskalias3,v3",
        },
        sections=["parameters"],
    )

    assert response.status_code == expected_status
    if exception_type is ValueError:
        assert response.json()["error"] == "EntrypointSwapsRenderError"


def test_entrypoint_swaps_config_nonexistent(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
):
    entrypoint = registered_swap_entrypoints["swap_test"]

    # oops step4_choice doesn't exist
    response = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], swap_parameters={"step2_choice": "taskalias1", "step3_choice": "taskalias3,v3", "step4_choice": "taskalias1"}
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST

    response_json = response.json()
    assert 'step4_choice' in response_json['message']

def test_get_swaps_success(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
) -> None:
    """ Test the swaps retrieval endpoint for a graph that has swaps in it.
    """

    entrypoint = registered_swap_entrypoints["swap_test"]
    entrypoint_id = entrypoint["id"]
    entrypoint_snapshot_id = entrypoint["snapshot"]

    response = dioptra_client.entrypoints.snapshots.get_swaps(
        entrypoint_id=entrypoint_id, entrypoint_snapshot_id=entrypoint_snapshot_id
    )

    assert response.status_code == HTTPStatus.OK
    response = response.json()

    assert isinstance(response, list)
    assert(len(response) == 4)

    expected = {
        "step2_choice": {
            "tasks": ["task2", "task10"],
            "aliases": ["taskalias1", "taskalias1:v2"],
            "params": {
                "task2" : ["global3"],
                "task10": []
            }
        },
        "step3_choice": {
            "tasks": ["task1", "task2"],
            "aliases": ["taskalias3", "taskalias3,v3"],
            "params": {
                "task1" : ["global9"],
                "task2": ["global12"]
            }
        }
    }

    for swap in response:
        swap_name = swap["swapName"]
        assert swap_name in expected
        assert swap["taskName"] in expected[swap_name]["tasks"]
        assert swap["taskAlias"] in expected[swap_name]["aliases"]
        assert set(swap["entrypointKeywordArgs"]) == set(expected[swap_name]["params"][swap["taskName"]])




@pytest.fixture
def artifact_output_entrypoint(
    proposed_entrypoint: dict[str, Any],
    registered_artifact_plugins: dict[str, Any],
) -> dict[str, Any]:
    """Provide a valid graph with a registered artifact output task."""
    return {
        **proposed_entrypoint,
        "artifactPlugins": [
            registered_artifact_plugins["artifact_plugin"]["plugin_id"]
        ],
        "artifactGraph": yaml.safe_dump(
            {
                "greeting": {
                    "contents": "$selected",
                    "task": {"name": "TestArtifactTask"},
                }
            }
        ),
    }


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize("validate_only", [False, True])
@pytest.mark.parametrize(
    "task_name", ["TestArtifactTask", "TestArtifactTask_updated", "task1"]
)
def test_entrypoint_artifact_output_task_references(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    artifact_output_entrypoint: dict[str, Any],
    modifying: bool,
    validate_only: bool,
    task_name: str,
) -> None:
    """Reject artifact outputs whose names do not resolve to registered artifact tasks."""
    if task_name == "task1":
        # A function task remains invalid even in an artifact-role plugin.
        artifact_output_entrypoint["artifactPlugins"].extend(
            artifact_output_entrypoint["plugins"]
        )
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, artifact_output_entrypoint, modifying
    )
    outputs = yaml.safe_load(payload["artifactGraph"])
    outputs["greeting"]["task"]["name"] = task_name
    payload["artifactGraph"] = yaml.safe_dump(outputs)
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=validate_only
    )
    if task_name == "TestArtifactTask":
        assert response.status_code == HTTPStatus.OK, response.text
    else:
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
        result = response.json()
        assert result["error"] == "EntrypointValidationError"
        assert result["detail"]["reason"]["swap_issues"] == [
            "semantic.error: In artifact output 'greeting', artifact task with name "
            f"'{task_name}' not found in registered artifact tasks."
        ]


@pytest.mark.parametrize("modifying", [False, True])
@pytest.mark.parametrize("validate_only", [False, True])
def test_entrypoint_artifact_output_requires_artifact_plugin_binding(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    artifact_output_entrypoint: dict[str, Any],
    modifying: bool,
    validate_only: bool,
) -> None:
    """An artifact task in only the function plugin selection cannot resolve."""
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, artifact_output_entrypoint, modifying
    )
    if modifying:
        payload["pluginSnapshotIds"].extend(payload["artifactPluginSnapshotIds"])
        payload["artifactPluginSnapshotIds"] = []
    else:
        payload["plugins"].extend(payload["artifactPlugins"])
        payload["artifactPlugins"] = []
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=validate_only
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert "TestArtifactTask' not found" in str(
        response.json()["detail"]["reason"]["swap_issues"]
    )


@pytest.mark.parametrize("validate_only", [False, True])
def test_entrypoint_artifact_task_rename_uses_selected_snapshot(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    artifact_output_entrypoint: dict[str, Any],
    registered_artifact_plugins: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
    validate_only: bool,
) -> None:
    """Allow the old pin, reject a stale name with the new pin, and accept a fix."""
    entrypoint_id, payload = _prepare_entrypoint_request(
        dioptra_client, artifact_output_entrypoint, True
    )
    plugin = registered_artifact_plugins["artifact_plugin"]
    plugin_file = plugin["plugin_file"]
    response = dioptra_client.plugins.files.modify_by_id(
        plugin_id=plugin["plugin_id"],
        plugin_file_id=plugin_file["id"],
        filename=plugin_file["filename"],
        contents=plugin_file["contents"].replace(
            "TestArtifactTask", "TestArtifactTask_updated"
        ),
        artifact_tasks=[
            {
                "name": "TestArtifactTask_updated",
                "outputParams": [
                    {
                        "name": "contents",
                        "parameterType": registered_plugin_parameter_types["string"][
                            "id"
                        ],
                    }
                ],
            }
        ],
    )
    assert response.status_code == HTTPStatus.OK, response.text

    # Publishing a new task does not invalidate the entrypoint's existing pin.
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=validate_only
    )
    assert response.status_code == HTTPStatus.OK, response.text

    latest = dioptra_client.plugins.get_by_id(plugin["plugin_id"]).json()["snapshot"]
    assert latest != payload["artifactPluginSnapshotIds"][0]
    payload["artifactPluginSnapshotIds"] = [latest]
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=validate_only
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert "TestArtifactTask' not found" in str(
        response.json()["detail"]["reason"]["swap_issues"]
    )

    payload["artifactGraph"] = payload["artifactGraph"].replace(
        "TestArtifactTask", "TestArtifactTask_updated"
    )
    response = _request_entrypoint_candidate(
        dioptra_client, payload, entrypoint_id, validate_only=validate_only
    )
    assert response.status_code == HTTPStatus.OK, response.text


def test_get_no_swaps_success(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
) -> None:
    """ Test the swaps retrieval endpoint for a graph that has no swaps in it.
    """

    entrypoint = registered_swap_entrypoints["no_swap_test"]
    entrypoint_id = entrypoint["id"]
    entrypoint_snapshot_id = entrypoint["snapshot"]

    response = dioptra_client.entrypoints.snapshots.get_swaps(
        entrypoint_id=entrypoint_id, entrypoint_snapshot_id=entrypoint_snapshot_id
    )

    assert response.status_code == HTTPStatus.OK
    response = response.json()

    assert isinstance(response, list)
    assert(len(response) == 0)


@pytest.mark.parametrize("early", [False, True])
def test_validation_resource_limit_returns_clear_api_error(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    proposed_entrypoint: dict[str, Any],
    monkeypatch: MonkeyPatch,
    early: bool,
) -> None:
    """An ordinary API candidate gets a controlled error under a tiny allowance."""
    limits = replace(
        type_validation_state.TypeValidationLimits(),
        **({"input_depth": 1} if early else {"work": 0}),
    )
    monkeypatch.setattr(type_validation_state, "TypeValidationLimits", lambda: limits)
    response = _request_entrypoint_candidate(
        dioptra_client, proposed_entrypoint, validate_only=True
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert "Type validation exceeded" in response.text
    assert "Swap combination" not in response.text
    assert "Error rendering graph" not in response.text
    assert len(response.text) < 4_000


@pytest.fixture
def proposed_entrypoint_with_swaps(
    proposed_entrypoint: dict[str, Any],
) -> dict[str, Any]:
    """Build an entrypoint request for testing validation across swap choices.

    Args:
        proposed_entrypoint: The base entrypoint request whose graph is to be
            replaced.

    Returns:
        A copy of the request with a single graph step offering three choices.
        The first two pass integers to their tasks and the third passes text.
    """
    return {
        **proposed_entrypoint,
        "taskGraph": textwrap.dedent("""
            selected:
              ?implementation:
                ?outputs: [output]
                first:
                  task1:
                    input_param: 1
                second:
                  task2:
                    input_param: 2
                third:
                  task3:
                    input_param: valid
        """),
    }


@pytest.mark.parametrize("resource", ["input nesting", "work"])
def test_limit_stops_the_request_after_an_earlier_swap_error(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    proposed_entrypoint_with_swaps: dict[str, Any],
    monkeypatch: MonkeyPatch,
    resource: str,
) -> None:
    """End validation after a swap exhausts an allowance.

    The first choice has an ordinary type error. Apply a low allowance while
    preparing or checking the second choice. The response should contain only
    the limit error, and validation should stop before rendering the third choice.
    """
    render = entrypoint_service.render_swaps_config
    validate = validation.validate
    attempted: list[str] = []
    nesting_limit = replace(type_validation_state.TypeValidationLimits(), input_depth=1)
    work_limit = replace(type_validation_state.TypeValidationLimits(), work=0)

    def render_choice(
        config: dict[str, Any], choices: dict[str, str]
    ) -> dict[str, Any]:
        """Record the selected choice and render its workflow.

        Args:
            config: The workflow containing the swap.
            choices: The selection for each swap in the workflow.

        Returns:
            The workflow with the selected choices applied.

        Raises:
            ValidationLimitError: The second choice exceeds the reduced
                nesting limit when the test exercises that limit.
        """
        choice = choices["implementation"]
        attempted.append(choice)
        if choice == "second" and resource == "input nesting":
            with monkeypatch.context() as patch:
                patch.setattr(
                    type_validation_state, "TypeValidationLimits", lambda: nesting_limit
                )
                return render(config, choices)
        return render(config, choices)

    def validate_choice(config: dict[str, Any]) -> list[ValidationIssue]:
        """Validate a rendered choice with the work limit selected by the test.

        Args:
            config: The workflow rendered for the current swap choice.

        Returns:
            The issues found by validation. When testing the work limit, the
            second choice receives a reduced allowance and reports that limit.
        """
        if attempted[-1] == "second" and resource == "work":
            return validate(config, limits=work_limit)
        return validate(config)

    monkeypatch.setattr(entrypoint_service, "render_swaps_config", render_choice)
    monkeypatch.setattr(validation, "validate", validate_choice)

    response = _request_entrypoint_candidate(
        dioptra_client, proposed_entrypoint_with_swaps, validate_only=True
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert attempted == ["first", "second"]
    errors = response.json()["detail"]["reason"]
    assert set(errors) == {"rendered_validation_errors"}
    (message,) = errors["rendered_validation_errors"]
    assert f"supported {resource} limit" in message
    assert "Swap combination" not in message


def test_ordinary_type_errors_identify_each_swap_choice(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    proposed_entrypoint_with_swaps: dict[str, Any],
) -> None:
    """Collect and identify both incompatible choices in one validation.

    The first two choices supply numbers where their tasks require strings.
    Both errors should tell the caller which choice to correct.
    """
    response = _request_entrypoint_candidate(
        dioptra_client, proposed_entrypoint_with_swaps, validate_only=True
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    errors = response.json()["detail"]["reason"]["rendered_validation_errors"]
    assert len(errors) == 2
    for choice in ("first", "second"):
        assert any(choice in error and "incompatible" in error for error in errors)
