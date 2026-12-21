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
"""Test suite for job operations.

This module contains a set of tests that validate the CRUD operations and additional
functionalities for the job entity. The tests ensure that the queues can be
registered, renamed, queried, and deleted as expected through the REST API.
"""

import datetime
import logging
import math
import textwrap
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call

import pytest
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.sdk.utilities import run_dioptra_job
from dioptra.sdk.utilities.logging import forward_job_logs_to_api

from ..lib import actions, asserts, helpers, mock_rq, routines
from ..lib.asserts import assert_retrieving_deleted_resource_snapshots_works
from ..test_utils import assert_retrieving_resource_works


@pytest.mark.parametrize(
    "check",
    [
        routines.run_resource_visibility_tests,
        routines.run_request_actor_isolation_tests,
    ],
)
def test_job_authorization(job_authorization_scenario, check):
    check(job_authorization_scenario)


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "/snapshots",
        "/metrics",
        "/metrics/accuracy/snapshots",
        "/log",
        "/mlflowRun",
        "/parameters",
        "/artifactParameters",
        "/status",
    ],
)
def test_job_private_subresources(job_authorization_scenario, suffix):
    scenario = job_authorization_scenario
    path = f"{scenario.route}/{scenario.ids['hidden']}{suffix}"
    assert scenario.client_for("outsider").get(path).status_code == HTTPStatus.NOT_FOUND
    response = scenario.client_for("reader").get(path)
    assert response.status_code == HTTPStatus.OK, response.json


def test_job_worker_permissions(job_authorization_scenario):
    scenario = job_authorization_scenario
    path = f"{scenario.route}/{scenario.ids['hidden']}/metrics"
    payload = {
        "name": "accuracy",
        "value": 0.9,
        "step": 1,
        "timestamp": "2026-12-09T00:00:00+00:00",
    }
    assert (
        scenario.client_for("outsider").post(path, json=payload).status_code
        == HTTPStatus.NOT_FOUND
    )
    assert (
        scenario.client_for("reader").post(path, json=payload).status_code
        == HTTPStatus.FORBIDDEN
    )
    response = scenario.client_for("worker").post(path, json=payload)
    assert response.status_code == HTTPStatus.OK, response.json


def test_job_status_uses_worker_authority(job_authorization_scenario):
    scenario = job_authorization_scenario
    job = (
        scenario.client_for("owner")
        .get(f"{scenario.route}/{scenario.ids['hidden']}")
        .json
    )
    path = f"/api/v1/experiments/{job['experiment']['id']}/jobs/{job['id']}/status"
    for actor, status in (
        ("outsider", HTTPStatus.NOT_FOUND),
        ("reader", HTTPStatus.FORBIDDEN),
    ):
        response = scenario.client_for(actor).put(path, json={"status": "started"})
        assert response.status_code == status, response.json
    response = scenario.client_for("worker").put(path, json={"status": "started"})
    assert response.status_code == HTTPStatus.OK, response.json


@pytest.fixture
def registered_job_logs(dioptra_client, registered_jobs):
    log_records = [
        {
            "severity": "DEBUG",
            "loggerName": "hello_world.tasks",
            "message": "Log message 1",
        },
        {
            "severity": "INFO",
            "loggerName": "goodbye_world.tasks",
            "message": "Log message 2",
        },
        {
            "severity": "WARNING",
            "loggerName": "return_world.tasks",
            "message": "Log message 3",
        },
        {
            "severity": "ERROR",
            "loggerName": "error_world.tasks",
            "message": "Log message 4",
        },
        {
            "severity": "CRITICAL",
            "loggerName": "critical_world.tasks",
            "message": "Log message 5",
        },
    ]

    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    dioptra_client.jobs.append_logs_by_id(
        job_resource_id,
        log_records,
    )

    return log_records


# -- Assertions ------------------------------------------------------------------------


def assert_job_response_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    """Assert that a job response contents is valid.

    Args:
        response: The actual response from the API.
        expected_contents: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response or if the response contents is not
            valid.
    """
    # Check expected keys
    expected_keys = {
        "id",
        "snapshot",
        "createdOn",
        "snapshotCreatedOn",
        "lastModifiedOn",
        "latestSnapshot",
        "hasDraft",
        "description",
        "timeout",
        "status",
        "values",
        "user",
        "group",
        "tags",
        "queue",
        "experiment",
        "entrypoint",
        "artifacts",
        "artifactValues",
        "swaps",
        "deleted",
    }
    assert set(response.keys()) == expected_keys

    # Check basic response types for base resources
    asserts.assert_base_resource_contents_match_expectations(response)

    # Check basic response types for job
    assert isinstance(response["description"], str)
    assert isinstance(response["timeout"], str)
    assert isinstance(response["values"], dict)
    assert isinstance(response["swaps"], list)

    assert response["description"] == expected_contents["description"]
    assert response["timeout"] == expected_contents["timeout"]
    assert response["values"] == expected_contents["values"]
    assert response["swaps"] == expected_contents.get("swaps", [])

    assert helpers.is_timeout_format(response["timeout"])

    # Check Refs for base resources
    asserts.assert_user_ref_contents_matches_expectations(
        user=response["user"], expected_user_id=expected_contents["user_id"]
    )
    asserts.assert_group_ref_contents_matches_expectations(
        group=response["group"], expected_group_id=expected_contents["group_id"]
    )
    asserts.assert_tag_ref_contents_matches_expectations(tags=response["tags"])

    # Check Refs for jobs
    asserts.assert_queue_ref_contents_matches_expectations(
        queue=response["queue"],
        expected_queue_id=expected_contents["queue_id"],
        expected_queue_snapshot_id=expected_contents["queue_snapshot_id"],
        expected_group_id=expected_contents["group_id"],
    )
    asserts.assert_experiment_ref_contents_matches_expectations(
        experiment=response["experiment"],
        expected_experiment_id=expected_contents["experiment_id"],
        expected_experiment_snapshot_id=expected_contents["experiment_snapshot_id"],
        expected_group_id=expected_contents["group_id"],
    )
    asserts.assert_entrypoint_ref_contents_matches_expectations(
        entrypoint=response["entrypoint"],
        expected_entrypoint_id=expected_contents["entrypoint_id"],
        expected_entrypoint_snapshot_id=expected_contents["entrypoint_snapshot_id"],
        expected_group_id=expected_contents["group_id"],
    )


def assert_retrieving_job_by_id_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    job_id: int,
    expected: dict[str, Any],
) -> None:
    """Assert that retrieving a job by id works.

    Args:
        client: The Flask test client.
        job_id: The id of the job to retrieve.
        expected: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    response = dioptra_client.jobs.get_by_id(job_id)
    assert response.status_code == HTTPStatus.OK and response.json() == expected


def assert_retrieving_jobs_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    expected: list[dict[str, Any]],
    group_id: int | None = None,
    sort_by: str | None = None,
    descending: bool | None = None,
    search: str | None = None,
    paging_info: dict[str, Any] | None = None,
) -> None:
    """Assert that retrieving all jobs works.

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
        dioptra_client=dioptra_client.jobs,
        expected=expected,
        group_id=group_id,
        sort_by=sort_by,
        descending=descending,
        search=search,
        paging_info=paging_info,
    )


def assert_job_is_not_found(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    job_id: int,
) -> None:
    """Assert that a job is not found.

    Args:
        client: The Flask test client.
        job_id: The id of the job to retrieve.

    Raises:
        AssertionError: If the response status code is not 404.
    """
    response = dioptra_client.jobs.get_by_id(job_id)
    assert response.status_code == HTTPStatus.NOT_FOUND


def assert_job_metrics_validation_error(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    job_id: int,
    metric_name: str,
    metric_value: float,
) -> None:
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id, metric_name=metric_name, metric_value=metric_value
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST


def assert_job_metrics_matches_expectations(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    job_id: int,
    expected: list[dict[str, Any]],
) -> None:
    response = dioptra_client.jobs.get_metrics_by_id(job_id=job_id)
    assert response.status_code == HTTPStatus.OK and response.json() == expected


def assert_experiment_metrics_matches_expectations(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    experiment_id: int,
    expected: list[dict[str, Any]],
) -> None:
    response = dioptra_client.experiments.get_metrics_by_id(experiment_id=experiment_id)
    assert response.status_code == HTTPStatus.OK and response.json()["data"] == expected


def assert_job_metrics_snapshots_matches_expectations(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    job_id: int,
    metric_name: str,
    expected: list[dict[str, Any]],
) -> None:
    response = dioptra_client.jobs.get_metrics_snapshots_by_id(
        job_id=job_id, metric_name=metric_name
    )
    assert response.status_code == HTTPStatus.OK

    history = response.json()["data"]

    assert all(
        "name" in m and "value" in m and "timestamp" in m and "step" in m
        for m in history
    )
    assert all(
        any(e["name"] == m["name"] and e["value"] == m["value"] for e in expected)
        for m in history
    )


def create_experiment_with_artifact_parameter_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    artifact_parameter_name = "model_artifact"
    string_parameter_type_id = registered_plugin_parameter_types["string"]["id"]

    entrypoint = dioptra_client.entrypoints.create(
        group_id=auth_account["groups"][0]["id"],
        name="entrypoint_with_artifact_parameter",
        description="Entrypoint with a required artifact parameter.",
        task_graph="# artifact input graph\nmessage:\n  hello_world: world\n",
        artifact_parameters=[
            {
                "name": artifact_parameter_name,
                "outputParams": [
                    {"name": "contents", "parameterType": string_parameter_type_id}
                ],
            }
        ],
        queues=[registered_queues["queue1"]["id"]],
        plugins=[registered_plugin_with_files["plugin"]["id"]],
    ).json()
    experiment = dioptra_client.experiments.create(
        group_id=auth_account["groups"][0]["id"],
        name="experiment_with_artifact_parameter_entrypoint",
        description="Experiment with an artifact parameter entrypoint.",
        entrypoints=[entrypoint["id"]],
    ).json()

    return experiment, entrypoint


# -- Tests -----------------------------------------------------------------------------


def test_create_job(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_experiments: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    """Test that jobs can be correctly registered and retrieved using the API.

    Given an authenticated user, registered queues, registered experiments, and
    registered entrypoints, this test validates the following sequence of actions:

    - The user registers a job.
    - The response is valid and matches the expected values given the registration
      request.
    - The user is able to retrieve information about the job using the job id.
    """

    """
    Register a Job
    ==============

    actions.py::register_job(*args: JobSchema)):
      JobSchema:
        From base resource schema:
          - group_id: The ID of the group the job belongs to.
        From job schema:
          - description: The description of the job
          - queue_id: The ID of queue the job is to run on.
          - experiment_id: The ID of the experiment the job belongs to.
          - entrypoint_id: The ID of the entrypoint that the job calls.
          - values: The values the job supplies to the entrypoint
          - timeout: The timeout value for the job to terminate if not completed by.
    """
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    description = "The new job."
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_experiments["experiment1"]["id"]
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    values = {
        registered_entrypoints["entrypoint1"]["parameters"][0]["name"]: "new_value",
    }
    timeout = "24h"

    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        values=values,
        timeout=timeout,
        description=description,
    ).json()

    """
    Validate the response matches the expected contents
    ===================================================

    response: The response from actions.py::register_job()
    expected_contents: The raw data passed to actions.py::register_job() as *args
      *Note: group_id is given as an arg for registration in the service layer
    """

    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_experiments["experiment1"]["id"]
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    queue_snapshot_id = registered_queues["queue1"]["snapshot"]
    experiment_snapshot_id = registered_experiments["experiment1"]["snapshot"]
    entrypoint_snapshot_id = registered_entrypoints["entrypoint1"]["snapshot"]

    assert_job_response_contents_matches_expectations(
        response=job_response,
        expected_contents={
            "description": description,
            "timeout": timeout,
            "values": values,
            "user_id": auth_account["id"],
            "group_id": registered_experiments["experiment1"]["group"]["id"],
            "queue_id": queue_id,
            "experiment_id": experiment_id,
            "entrypoint_id": entrypoint_id,
            "queue_snapshot_id": queue_snapshot_id,
            "experiment_snapshot_id": experiment_snapshot_id,
            "entrypoint_snapshot_id": entrypoint_snapshot_id,
        },
    )

    """
    Validate the job can be retrieved from the database
    ===================================================

    job_id: The id of the job
    expected: The response from the calling get on the database should match
      the response of the actions.py::register_job()
    """
    assert_retrieving_job_by_id_works(
        dioptra_client, job_id=job_response["id"], expected=job_response
    )


def test_create_job_with_unused_no_swap_parameters(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    """Require graph references while retaining explicitly supplied declarations."""
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    queue = registered_queues["queue1"]
    entrypoint_response = actions.register_entrypoint(
        client,
        name="used_no_swap_parameters",
        description="An entrypoint with used and unused parameters.",
        group_id=auth_account["default_group_id"],
        task_graph=textwrap.dedent(
            """\
            provided:
              hello_world: $used
            defaulted:
              hello_world: $used_default
            """
        ),
        parameters=[
            {"name": "used", "parameterType": "string"},
            {
                "name": "used_default",
                "parameterType": "string",
                "defaultValue": "fallback",
            },
            {"name": "unused", "parameterType": "string"},
            {"name": "unused_default", "parameterType": "integer", "defaultValue": "7"},
        ],
        plugin_ids=[registered_plugin_with_files["plugin"]["id"]],
        queue_ids=[queue["id"]],
    )
    assert entrypoint_response.status_code == HTTPStatus.OK
    entrypoint = entrypoint_response.get_json()

    experiment_response = actions.register_experiment(
        client,
        name="used_no_swap_parameters",
        group_id=auth_account["default_group_id"],
        entrypoint_ids=[entrypoint["id"]],
    )
    assert experiment_response.status_code == HTTPStatus.OK
    experiment = experiment_response.get_json()

    expected_names = {"used", "used_default"}
    full_config = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"]
    )
    assert full_config.status_code == HTTPStatus.OK
    assert set(full_config.json()["parameters"]) == expected_names

    parameters_only = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], sections=["parameters"]
    )
    assert parameters_only.status_code == HTTPStatus.OK
    assert parameters_only.json() == {"parameters": full_config.json()["parameters"]}

    dynamic = dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
        entrypoint["id"], entrypoint["snapshot"], swaps={}
    )
    assert dynamic.status_code == HTTPStatus.OK
    assert {
        param["name"] for param in dynamic.json()["entrypointParams"]
    } == expected_names

    partial = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], partial=True
    )
    assert partial.status_code == HTTPStatus.OK
    assert set(partial.json()["parameters"]) == {
        "used",
        "used_default",
        "unused",
        "unused_default",
    }

    def create_job(values: dict[str, str]):
        return dioptra_client.experiments.jobs.create(
            experiment_id=experiment["id"],
            entrypoint_id=entrypoint["id"],
            queue_id=queue["id"],
            values=values,
        )

    used_only = create_job({"used": "provided"})
    assert used_only.status_code == HTTPStatus.OK
    job = used_only.json()
    assert job["values"] == {"used": "provided", "used_default": "fallback"}
    assert dioptra_client.jobs.get_parameters(job["id"]).json() == job["values"]
    job_config = dioptra_client.jobs.get_config(job["id"])
    assert job_config.status_code == HTTPStatus.OK
    assert job_config.json()["parameters"] == full_config.json()["parameters"]

    with_unused = create_job(
        {"used": "provided", "unused": "still accepted", "unused_default": "9"}
    )
    assert with_unused.status_code == HTTPStatus.OK
    extra_job = with_unused.json()
    assert extra_job["values"] == {
        "used": "provided",
        "used_default": "fallback",
        "unused": "still accepted",
        "unused_default": "9",
    }
    assert dioptra_client.jobs.get_parameters(extra_job["id"]).json() == {
        **extra_job["values"],
        "unused_default": 9,
    }
    assert (
        set(dioptra_client.jobs.get_config(extra_job["id"]).json()["parameters"])
        == expected_names
    )

    missing = create_job({})
    assert missing.status_code == HTTPStatus.BAD_REQUEST
    assert missing.json()["error"] == "JobParameterMissingError"
    assert "used" in missing.json()["message"]

    undeclared = create_job({"used": "provided", "unknown": "value"})
    assert undeclared.status_code == HTTPStatus.BAD_REQUEST
    assert undeclared.json()["error"] == "JobInvalidParameterNameError"
    assert "unknown" in undeclared.json()["message"]

    invalid_type = create_job({"used": "provided", "unused_default": "not an integer"})
    assert invalid_type.status_code == HTTPStatus.BAD_REQUEST
    assert invalid_type.json()["error"] == "EntrypointParameterTypeMismatchError"


def test_create_job_with_no_referenced_parameters(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    """Allow an empty values mapping when declarations are unused."""
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    queue = registered_queues["queue1"]
    entrypoint_response = actions.register_entrypoint(
        client,
        name="zero_referenced_parameters",
        description="An entrypoint with only unused parameters.",
        group_id=auth_account["default_group_id"],
        task_graph="message:\n  hello_world: literal\n",
        parameters=[
            {"name": "unused_required", "parameterType": "string"},
            {
                "name": "unused_default",
                "parameterType": "string",
                "defaultValue": "fallback",
            },
        ],
        plugin_ids=[registered_plugin_with_files["plugin"]["id"]],
        queue_ids=[queue["id"]],
    )
    assert entrypoint_response.status_code == HTTPStatus.OK
    entrypoint = entrypoint_response.get_json()

    experiment_response = actions.register_experiment(
        client,
        name="zero_referenced_parameters",
        group_id=auth_account["default_group_id"],
        entrypoint_ids=[entrypoint["id"]],
    )
    assert experiment_response.status_code == HTTPStatus.OK
    experiment = experiment_response.get_json()

    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint["id"],
        queue_id=queue["id"],
        values={},
    )
    assert job_response.status_code == HTTPStatus.OK
    job = job_response.json()
    assert job["values"] == {}
    assert dioptra_client.jobs.get_parameters(job["id"]).json() == {}

    entrypoint_config = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"]
    )
    assert entrypoint_config.status_code == HTTPStatus.OK
    assert entrypoint_config.json()["parameters"] == {}
    parameters_only = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint["id"], entrypoint["snapshot"], sections=["parameters"]
    )
    assert parameters_only.status_code == HTTPStatus.OK
    assert parameters_only.json() == {"parameters": {}}
    assert dioptra_client.jobs.get_config(job["id"]).json()["parameters"] == {}

    dynamic = dioptra_client.entrypoints.snapshots.get_task_graph_global_params(
        entrypoint["id"], entrypoint["snapshot"], swaps={}
    )
    assert dynamic.status_code == HTTPStatus.OK
    assert dynamic.json()["entrypointParams"] == []


def test_create_job_with_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_swap_experiments: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
):
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    entrypoint_name = "swap_test"
    description = "The new job."
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_swap_experiments["experiment1"]["id"]
    entrypoint_id = registered_swap_entrypoints[entrypoint_name]["id"]
    values = {
        "global1": "default",
        "global3": "default",
        "global6": "default",
        "global9": "default",
        "global12": "default",
    }
    timeout = "24h"

    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        values=values,
        timeout=timeout,
        description=description,
        swaps={
            "step2_choice": "taskalias1:v2",
            "step3_choice": "taskalias3,v3",
        },
    ).json()

    (queue_snapshot_id, queue_id) = (
        registered_queues["queue1"]["snapshot"],
        registered_queues["queue1"]["id"],
    )

    (experiment_snapshot_id, experiment_id, group_id) = (
        registered_swap_experiments["experiment1"]["snapshot"],
        registered_swap_experiments["experiment1"]["id"],
        registered_swap_experiments["experiment1"]["group"]["id"],
    )

    (entrypoint_snapshot_id, entrypoint_id) = (
        registered_swap_entrypoints[entrypoint_name]["snapshot"],
        registered_swap_entrypoints[entrypoint_name]["id"],
    )

    swaps_response = dioptra_client.entrypoints.snapshots.get_swaps(
        entrypoint_id=entrypoint_id, entrypoint_snapshot_id=entrypoint_snapshot_id
    )
    assert swaps_response.status_code == HTTPStatus.OK
    swaps_response_json = swaps_response.json()
    selected_swaps = {
        ("step2_choice", "taskalias1:v2"),
        ("step3_choice", "taskalias3,v3"),
    }
    expected_swaps = sorted(
        [
            {
                "swapName": swap["swapName"],
                "taskAlias": swap["taskAlias"],
                "taskName": swap["taskName"],
                "pluginFileResourceSnapshotId": swap["pluginFileResourceSnapshotId"],
            }
            for swap in swaps_response_json
            if (swap["swapName"], swap["taskAlias"]) in selected_swaps
        ],
        key=lambda swap: swap["swapName"],
    )

    assert_job_response_contents_matches_expectations(
        response=job_response,
        expected_contents={
            "description": description,
            "timeout": timeout,
            "values": values,
            "swaps": expected_swaps,
            "user_id": auth_account["id"],
            "group_id": group_id,
            "queue_id": queue_id,
            "experiment_id": experiment_id,
            "entrypoint_id": entrypoint_id,
            "queue_snapshot_id": queue_snapshot_id,
            "experiment_snapshot_id": experiment_snapshot_id,
            "entrypoint_snapshot_id": entrypoint_snapshot_id,
        },
    )

    assert_retrieving_job_by_id_works(
        dioptra_client, job_id=job_response["id"], expected=job_response
    )

    job_config = dioptra_client.jobs.get_config(job_response["id"]).json()
    rendered_yaml = job_config["graph"]

    preview = dioptra_client.entrypoints.snapshots.get_config(
        entrypoint_id,
        entrypoint_snapshot_id,
        swap_parameters=dict(selected_swaps),
    )
    assert preview.status_code == HTTPStatus.OK
    assert preview.json()["graph"] == rendered_yaml
    assert preview.json()["tasks"] == job_config["tasks"]
    assert "task10" in rendered_yaml["step2"]["?step2_choice"]["taskalias1:v2"]
    assert "task2" in rendered_yaml["step3"]["?step3_choice"]["taskalias3,v3"]


@pytest.mark.parametrize(
    ("exception_type", "expected_status"),
    [
        (ValueError, HTTPStatus.BAD_REQUEST),
        (RuntimeError, HTTPStatus.INTERNAL_SERVER_ERROR),
    ],
)
def test_create_job_classifies_swap_rendering_errors(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_queues: dict[str, Any],
    registered_swap_experiments: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
    exception_type: type[Exception],
    expected_status: HTTPStatus,
) -> None:
    """Return client errors only for expected swap-rendering failures."""
    import dioptra.restapi.v1.jobs.service as jobs_service
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)
    monkeypatch.setitem(client.application.config, "PROPAGATE_EXCEPTIONS", False)

    def fail_render(*args: Any, **kwargs: Any) -> None:
        raise exception_type("Injected rendering failure")

    monkeypatch.setattr(jobs_service, "render_swaps_graph", fail_render)

    response = dioptra_client.experiments.jobs.create(
        experiment_id=registered_swap_experiments["experiment1"]["id"],
        entrypoint_id=registered_swap_entrypoints["swap_test"]["id"],
        queue_id=registered_queues["queue1"]["id"],
        values={
            "global1": "default",
            "global3": "default",
            "global6": "default",
            "global9": "default",
            "global12": "default",
        },
        swaps={
            "step2_choice": "taskalias1:v2",
            "step3_choice": "taskalias3,v3",
        },
    )

    assert response.status_code == expected_status
    if exception_type is ValueError:
        assert response.json()["error"] == "EntrypointSwapsRenderError"


@pytest.mark.parametrize(
    ("parameter_name", "parameter_value"),
    [("epsilon", "0.1"), ("iterations", "10")],
)
@pytest.mark.parametrize("supply_selected_parameter", [True, False])
def test_create_job_with_unselected_required_swap_parameter(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_swap_plugins: dict[str, Any],
    monkeypatch: MonkeyPatch,
    parameter_name: str,
    parameter_value: str,
    supply_selected_parameter: bool,
) -> None:
    """Test that only parameters used by the selected swap are required by a job."""
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    queue = registered_queues["queue1"]
    entrypoint_response = actions.register_entrypoint(
        client,
        name="required_swap_parameters",
        description="An entrypoint with mutually exclusive required parameters.",
        group_id=auth_account["default_group_id"],
        task_graph=textwrap.dedent(
            """\
            step1:
              ?parameter_choice:
                ?outputs: [out]
                epsilon_task:
                  task1:
                    arg1: $epsilon
                iterations_task:
                  task1:
                    arg1: $iterations
            """
        ),
        parameters=[
            {"name": "epsilon", "parameterType": "string"},
            {"name": "iterations", "parameterType": "string"},
        ],
        plugin_ids=[registered_swap_plugins["plugin1"]["id"]],
        queue_ids=[queue["id"]],
    )
    assert entrypoint_response.status_code == HTTPStatus.OK
    entrypoint = entrypoint_response.get_json()

    experiment_response = actions.register_experiment(
        client,
        name="required_swap_parameters",
        group_id=auth_account["default_group_id"],
        entrypoint_ids=[entrypoint["id"]],
    )
    assert experiment_response.status_code == HTTPStatus.OK
    experiment = experiment_response.get_json()

    values = {parameter_name: parameter_value} if supply_selected_parameter else {}
    response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint["id"],
        queue_id=queue["id"],
        values=values,
        swaps={"parameter_choice": f"{parameter_name}_task"},
    )

    if not supply_selected_parameter:
        assert response.status_code == HTTPStatus.BAD_REQUEST
        error = response.json()
        assert error["error"] == "JobParameterMissingError"
        assert error["message"].endswith(f": {parameter_name}.")
        return

    assert response.status_code == HTTPStatus.OK
    job = response.json()
    assert job["values"] == values
    assert dioptra_client.jobs.get_parameters(job["id"]).json() == values
    assert set(dioptra_client.jobs.get_config(job["id"]).json()["parameters"]) == {
        parameter_name
    }

    unused_name = "iterations" if parameter_name == "epsilon" else "epsilon"
    extra_values = {**values, unused_name: "additional"}
    with_unused = dioptra_client.experiments.jobs.create(
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint["id"],
        queue_id=queue["id"],
        values=extra_values,
        swaps={"parameter_choice": f"{parameter_name}_task"},
    )
    assert with_unused.status_code == HTTPStatus.OK
    extra_job = with_unused.json()
    assert extra_job["values"] == extra_values
    assert dioptra_client.jobs.get_parameters(extra_job["id"]).json() == extra_values
    assert set(
        dioptra_client.jobs.get_config(extra_job["id"]).json()["parameters"]
    ) == {parameter_name}


def test_create_job_with_extra_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_swap_experiments: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
):
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    entrypoint_name = "no_swap_test"
    description = "The new job."
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_swap_experiments["experiment1"]["id"]
    entrypoint_id = registered_swap_entrypoints[entrypoint_name]["id"]
    values = {
        "global1": "default",
        "global6": "default",
        "global12": "default",
    }
    timeout = "24h"

    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        values=values,
        timeout=timeout,
        description=description,
        swaps={
            "step2_choice": "taskalias1",
            "step3_choice": "taskalias3",
        },
    )

    assert job_response.status_code == HTTPStatus.BAD_REQUEST
    assert (
        "('step2_choice', 'taskalias1')" in job_response.json()["message"]
        and "('step3_choice', 'taskalias3')" in job_response.json()["message"]
    )


def test_create_job_with_missing_swaps(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_swap_experiments: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
):
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    entrypoint_name = "swap_test"
    description = "The new job."
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_swap_experiments["experiment1"]["id"]
    entrypoint_id = registered_swap_entrypoints[entrypoint_name]["id"]
    values = {
        "global1": "default",
        "global3": "default",
        "global6": "default",
        "global9": "default",
        "global12": "default",
    }
    timeout = "24h"

    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        values=values,
        timeout=timeout,
        description=description,
        swaps={},
    )

    assert job_response.status_code == HTTPStatus.BAD_REQUEST
    assert "UnspecifiedSwapsError" in job_response.json()["error"]
    assert (
        "step2_choice" in job_response.json()["message"]
        and "step3_choice" in job_response.json()["message"]
    )


def test_create_job_with_empty_values(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_experiments: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    """Test that new job can be create with EMPTY values using API
    Args:
        dioptra_client (DioptraClient[DioptraResponseProtocol]): _description_
        auth_account (dict[str, Any]): _description_
        registered_queues (dict[str, Any]): _description_
        registered_experiments (dict[str, Any]): _description_
        registered_entrypoints (dict[str, Any]): _description_
        monkeypatch (MonkeyPatch): _description_
    """

    """ Test that jobs (!!! with no-params !!!) can be correctly registered and retrieved using the API.
    General plan:
    Given an authenticated user, registered queues, registered experiments, and
    registered entrypoints, this test validates the following sequence of actions:
    - The user registers an entry point with no queues, no plugins, and no params.
    - The user registers a job.
    - The response is valid and matches the expected values given the registration
      request.
    - The user is able to retrieve information about the job using the job id.
    """
    # Begin with registering the entry-point with empty parameters, queues, and plugins
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    entrypoint_name = "entrypoint_no_params"
    description = "The new job."
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_experiments["experiment1"]["id"]
    entrypoint_id = registered_entrypoints[entrypoint_name]["id"]
    values = {}
    timeout = "24h"

    """
    Register a Job
    ==============
    actions.py::register_job(*args: JobSchema)):
      JobSchema:
        From base resource schema:
          - group_id: The ID of the group the job belongs to.
        From job schema:
          - description: The description of the job
          - queue_id: The ID of queue the job is to run on.
          - experiment_id: The ID of the experiment the job belongs to.
          - entrypoint_id: The ID of the entrypoint that the job calls.
          - values: The values the job supplies to the entrypoint
          - timeout: The timeout value for the job to terminate if not completed by.
    """
    job_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        values=values,
        timeout=timeout,
        description=description,
    ).json()

    """
    Validate the response matches the expected contents
    ===================================================
    response: The response from actions.py::register_job()
    expected_contents: The raw data passed to actions.py::register_job() as *args
      *Note: group_id is given as an arg for registration in the service layer
    """
    (queue_snapshot_id, queue_id) = (
        registered_queues["queue1"]["snapshot"],
        registered_queues["queue1"]["id"],
    )

    (experiment_snapshot_id, experiment_id, group_id) = (
        registered_experiments["experiment1"]["snapshot"],
        registered_experiments["experiment1"]["id"],
        registered_experiments["experiment1"]["group"]["id"],
    )

    (entrypoint_snapshot_id, entrypoint_id) = (
        registered_entrypoints[entrypoint_name]["snapshot"],
        registered_entrypoints[entrypoint_name]["id"],
    )

    assert_job_response_contents_matches_expectations(
        response=job_response,
        expected_contents={
            "description": description,
            "timeout": timeout,
            "values": values,
            "user_id": auth_account["id"],
            "group_id": group_id,
            "queue_id": queue_id,
            "experiment_id": experiment_id,
            "entrypoint_id": entrypoint_id,
            "queue_snapshot_id": queue_snapshot_id,
            "experiment_snapshot_id": experiment_snapshot_id,
            "entrypoint_snapshot_id": entrypoint_snapshot_id,
        },
    )
    assert_retrieving_job_by_id_works(
        dioptra_client, job_id=job_response["id"], expected=job_response
    )


def test_create_job_missing_artifact_value_reports_missing_parameter(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    experiment, entrypoint = create_experiment_with_artifact_parameter_entrypoint(
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_queues=registered_queues,
        registered_plugin_parameter_types=registered_plugin_parameter_types,
        registered_plugin_with_files=registered_plugin_with_files,
    )

    response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint["id"],
        queue_id=registered_queues["queue1"]["id"],
        artifact_values={},
    )

    response_json = response.json()
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response_json["error"] == "JobArtifactParameterMissingError"
    assert "model_artifact" in response_json["message"]


def test_create_job_invalid_artifact_value_reports_invalid_parameter(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    experiment, entrypoint = create_experiment_with_artifact_parameter_entrypoint(
        dioptra_client=dioptra_client,
        auth_account=auth_account,
        registered_queues=registered_queues,
        registered_plugin_parameter_types=registered_plugin_parameter_types,
        registered_plugin_with_files=registered_plugin_with_files,
    )

    response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment["id"],
        entrypoint_id=entrypoint["id"],
        queue_id=registered_queues["queue1"]["id"],
        artifact_values={"unknown_artifact": {"id": 1, "snapshotId": 1}},
    )

    response_json = response.json()
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response_json["error"] == "JobInvalidParameterNameError"
    assert "unknown_artifact" in response_json["message"]


def test_create_job_using_entrypoint_snapshot_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_experiments: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> None:
    """Test creation of jobs using an entrypoint snapshot id.

    Given an authenticated user, registered queues, registered experiments, and
    registered entrypoints, this test validates the following sequence of actions:

    - The user modifies an existing entrypoint, which creates a new snapshot.
    - The user then submits three job creation requests, one that omits the entrypoint
      snapshot id, one that uses the latest entrypoint snapshot id (equivalent to
      omitting the ID), and one that uses the old entrypoint snapshot id.
    - The response is valid and the entrypoint snapshot ID in the response matches the
      one provided in the request.
    - The user then attempts to create a job using an entrypoint snapshot ID that
      corresponds to an experiment snapshot ID, which will not exist.
    - The response returns a 404 EntityDoesNotExist error.
    """
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    # Parameters for creating a job
    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_experiments["experiment1"]["id"]
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    old_entrypoint_snapshot_id = registered_entrypoints["entrypoint1"]["snapshot"]

    # Parameters for modifying the entrypoint
    updated_entrypoint_name = "new_entrypoint_name"
    queue_ids = [
        queue["id"] for queue in registered_entrypoints["entrypoint1"]["queues"]
    ]

    # Modify the entrypoint by changing its name, which creates a new snapshot
    modified_entrypoint = dioptra_client.entrypoints.modify_by_id(
        entrypoint_id=entrypoint_id,
        name=updated_entrypoint_name,
        plugin_snapshot_ids=[
            p["snapshotId"] for p in registered_entrypoints["entrypoint1"]["plugins"]
        ],
        artifact_plugin_snapshot_ids=[
            p["snapshotId"]
            for p in registered_entrypoints["entrypoint1"]["artifactPlugins"]
        ],
        task_graph=registered_entrypoints["entrypoint1"]["taskGraph"],
        artifact_graph=registered_entrypoints["entrypoint1"]["artifactGraph"],
        description=registered_entrypoints["entrypoint1"]["description"],
        parameters=registered_entrypoints["entrypoint1"]["parameters"],
        artifact_parameters=registered_entrypoints["entrypoint1"]["artifactParameters"],
        queues=queue_ids,
    ).json()
    new_entrypoint_snapshot_id = modified_entrypoint["snapshot"]

    # Validate as a sanity check that the new entrypoint snapshot ID is greater
    # than the old entrypoint snapshot ID.
    assert old_entrypoint_snapshot_id < new_entrypoint_snapshot_id

    # Create a job 3 different ways:
    #
    # 1. Omit the entrypoint snapshot ID (default to using the latest entrypoint
    #    snapshot)
    # 2. Use the latest entrypoint snapshot ID (equivalent to omitting the ID)
    # 3. Use the old entrypoint snapshot ID (job will run using the previous version of
    #    the entrypoint)
    job_latest_entrypoint_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
    ).json()
    job_old_entrypoint_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        entrypoint_snapshot_id=old_entrypoint_snapshot_id,
    ).json()
    job_new_entrypoint_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        entrypoint_snapshot_id=new_entrypoint_snapshot_id,
    ).json()

    # Validate that the entrypoint snapshot IDs in the responses match the ones
    # provided in the requests
    assert (
        job_latest_entrypoint_response["entrypoint"]["snapshotId"]
        == new_entrypoint_snapshot_id
    )
    assert (
        job_old_entrypoint_response["entrypoint"]["snapshotId"]
        == old_entrypoint_snapshot_id
    )
    assert (
        job_new_entrypoint_response["entrypoint"]["snapshotId"]
        == new_entrypoint_snapshot_id
    )

    # Create a job using an entrypoint snapshot ID that corresponds to an experiment
    # snapshot ID, which doesn't match with the entrypoint resource ID and hence does
    # not exist.
    experiment_snapshot_id = registered_experiments["experiment1"]["snapshot"]
    job_erroneous_entrypoint_snapshot_response = dioptra_client.experiments.jobs.create(
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        queue_id=queue_id,
        entrypoint_snapshot_id=experiment_snapshot_id,
    )

    # Validate that the response returns a 404 EntityDoesNotExist error
    assert (
        job_erroneous_entrypoint_snapshot_response.status_code == HTTPStatus.NOT_FOUND
    )
    assert (
        "EntityDoesNotExist"
        in job_erroneous_entrypoint_snapshot_response.json()["error"]
    )


def test_mlflowrun(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_jobs: dict[str, Any],
):
    """Verify that two submissions receive distinct server-allocated runs.

    The jobs use the same experiment, entrypoint and inputs. Each job receives
    a different run so repeated submissions track outputs independently. Both
    supported read routes expose the same association for a given job.
    """
    run_ids = set()
    for job in registered_jobs.values():
        run = dioptra_client.jobs.get_mlflow_run_id(job["id"]).json()
        experiment_run = dioptra_client.experiments.jobs.get_mlflow_run_id(
            job["experiment"]["id"], job["id"]
        ).json()
        assert run["mlflowRunId"]
        assert run == experiment_run
        run_ids.add(run["mlflowRunId"])

    assert len(run_ids) == len(registered_jobs)


@pytest.mark.parametrize(
    "rejected, expected_status, expected_outcome",
    [
        (True, "failed", "not_queued"),
        (False, "queued", "queue_acceptance_unknown"),
    ],
)
def test_submission_failure_preserves_saved_run(
    dioptra_client,
    registered_jobs,
    monkeypatch,
    rejected,
    expected_status,
    expected_outcome,
):
    """A queue failure must preserve the saved job and its allocated run."""
    from dioptra.restapi.db import db, models
    from dioptra.restapi.v1.shared.rq_service import (
        JobEnqueueRejectedError,
        RQServiceV1,
    )

    submitted = {}

    def fail_submit(self, job_id, **kwargs):
        binding = db.session.get(models.JobMlflowRun, job_id)
        assert binding is not None
        submitted.update(job_id=job_id, run_id=binding.mlflow_run_id.hex)
        if rejected:
            raise JobEnqueueRejectedError("Local queue preparation failed")
        raise ConnectionError("Queue acknowledgement lost")

    monkeypatch.setattr(RQServiceV1, "submit", fail_submit)
    source = registered_jobs["job1"]
    response = dioptra_client.experiments.jobs.create(
        experiment_id=source["experiment"]["id"],
        entrypoint_id=source["entrypoint"]["id"],
        queue_id=source["queue"]["id"],
    )
    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["detail"]["submissionOutcome"] == expected_outcome
    assert response.json()["detail"]["jobId"] == submitted["job_id"]
    saved = dioptra_client.jobs.get_by_id(submitted["job_id"]).json()
    assert saved["status"] == expected_status
    run = dioptra_client.jobs.get_mlflow_run_id(submitted["job_id"]).json()
    assert run["mlflowRunId"] == submitted["run_id"]


def test_metrics(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_experiments: dict[str, Any],
) -> None:
    experiment_id = registered_experiments["experiment1"]["id"]
    job1_id = registered_jobs["job1"]["id"]
    job2_id = registered_jobs["job2"]["id"]
    job3_id = registered_jobs["job3"]["id"]

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job1_id,
        metric_name="accuracy",
        metric_value=4.0,
    ).json()

    assert_job_metrics_matches_expectations(
        dioptra_client, job_id=job1_id, expected=[{"name": "accuracy", "value": 4.0}]
    )

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job1_id,
        metric_name="accuracy",
        metric_value=4.1,
    ).json()

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job1_id,
        metric_name="accuracy",
        metric_value=4.2,
    ).json()

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job1_id,
        metric_name="roc_auc",
        metric_value=0.99,
    ).json()

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job2_id,
        metric_name="job_2_metric",
        metric_value=0.11,
    ).json()

    assert_job_metrics_matches_expectations(
        dioptra_client,
        job_id=job1_id,
        expected=[
            {"name": "accuracy", "value": 4.2},
            {"name": "roc_auc", "value": 0.99},
        ],
    )

    assert_job_metrics_validation_error(
        dioptra_client,
        job_id=job1_id,
        metric_name="!+_",
        metric_value=4.0,
    )

    assert_job_metrics_validation_error(
        dioptra_client,
        job_id=job1_id,
        metric_name="!!!!!",
        metric_value=4.0,
    )

    assert_job_metrics_validation_error(
        dioptra_client,
        job_id=job1_id,
        metric_name="$23",
        metric_value=4.0,
    )

    assert_job_metrics_validation_error(
        dioptra_client,
        job_id=job1_id,
        metric_name="abcdefghijk(lmnop)",
        metric_value=4.0,
    )

    assert_experiment_metrics_matches_expectations(
        dioptra_client,
        experiment_id=experiment_id,
        expected=[
            {
                "id": job1_id,
                "metrics": [
                    {"name": "accuracy", "value": 4.2},
                    {"name": "roc_auc", "value": 0.99},
                ],
            },
            {"id": job2_id, "metrics": [{"name": "job_2_metric", "value": 0.11}]},
            {"id": job3_id, "metrics": []},
        ],
    )

    assert_job_metrics_snapshots_matches_expectations(
        dioptra_client,
        job_id=registered_jobs["job1"]["id"],
        metric_name="accuracy",
        expected=[
            {"name": "accuracy", "value": 4.2},
            {"name": "accuracy", "value": 4.1},
            {"name": "accuracy", "value": 4.0},
        ],
    )


def test_get_metrics_for_deleted_job(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    job_id = registered_jobs["job1"]["id"]

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job_id,
        metric_name="accuracy",
        metric_value=4.0,
    ).json()
    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job_id,
        metric_name="accuracy",
        metric_value=4.1,
    ).json()
    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job_id,
        metric_name="roc_auc",
        metric_value=0.99,
    ).json()

    response = dioptra_client.jobs.delete_by_id(job_id)
    assert response.status_code == HTTPStatus.OK

    assert_job_metrics_matches_expectations(
        dioptra_client,
        job_id=job_id,
        expected=[
            {"name": "accuracy", "value": 4.1},
            {"name": "roc_auc", "value": 0.99},
        ],
    )


def test_get_metric_snapshots_for_deleted_job(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    job_id = registered_jobs["job1"]["id"]

    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job_id,
        metric_name="accuracy",
        metric_value=4.0,
    ).json()
    _ = dioptra_client.jobs.append_metric_by_id(  # noqa: F841
        job_id=job_id,
        metric_name="accuracy",
        metric_value=4.1,
    ).json()

    response = dioptra_client.jobs.delete_by_id(job_id)
    assert response.status_code == HTTPStatus.OK

    assert_job_metrics_snapshots_matches_expectations(
        dioptra_client,
        job_id=job_id,
        metric_name="accuracy",
        expected=[
            {"name": "accuracy", "value": 4.1},
            {"name": "accuracy", "value": 4.0},
        ],
    )


def test_job_child_endpoints_reject_queue_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
) -> None:
    queue_id = registered_queues["queue1"]["id"]

    responses = (
        dioptra_client.jobs.get_metrics_by_id(job_id=queue_id),
        dioptra_client.jobs.get_metrics_snapshots_by_id(
            job_id=queue_id, metric_name="accuracy"
        ),
        dioptra_client.jobs.get_logs_by_id(job_id=queue_id),
    )

    assert all(response.status_code == HTTPStatus.NOT_FOUND for response in responses)


def test_metrics_special_float_values(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_experiments: dict[str, Any],
) -> None:
    """Test that special float values (NaN, Inf, -Inf) are correctly stored/retrieved.

    Special float values are stored and returned as strings: "nan", "inf", "-inf".
    Regular float values remain as floats in JSON responses.
    """
    job_id = registered_jobs["job1"]["id"]

    # Post NaN value
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="loss_nan",
        metric_value=float("nan"),
    )
    assert response.status_code == HTTPStatus.OK

    # Post positive infinity
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="loss_inf",
        metric_value=float("inf"),
    )
    assert response.status_code == HTTPStatus.OK

    # Post negative infinity
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="loss_neg_inf",
        metric_value=float("-inf"),
    )
    assert response.status_code == HTTPStatus.OK

    # Post regular float for comparison
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="regular_float",
        metric_value=3.14159,
    )
    assert response.status_code == HTTPStatus.OK

    # Retrieve metrics and verify values
    response = dioptra_client.jobs.get_metrics_by_id(job_id=job_id)
    assert response.status_code == HTTPStatus.OK

    metrics = {m["name"]: m["value"] for m in response.json()}  # type: ignore[index]

    # Special values should be returned as strings
    assert metrics["loss_nan"] == "nan"
    assert metrics["loss_inf"] == "inf"
    assert metrics["loss_neg_inf"] == "-inf"

    # Regular float should remain a float
    assert math.isclose(metrics["regular_float"], 3.14159, abs_tol=1e-6)  # type: ignore
    assert isinstance(metrics["regular_float"], float)

    response = dioptra_client.experiments.get_metrics_by_id(
        experiment_id=registered_experiments["experiment1"]["id"]
    )
    assert response.status_code == HTTPStatus.OK

    experiment_metrics = {
        metric["name"]: metric["value"]
        for job_metrics in response.json()["data"]
        if job_metrics["id"] == job_id
        for metric in job_metrics["metrics"]
    }

    assert experiment_metrics["loss_nan"] == "nan"
    assert experiment_metrics["loss_inf"] == "inf"
    assert experiment_metrics["loss_neg_inf"] == "-inf"
    assert math.isclose(experiment_metrics["regular_float"], 3.14159, abs_tol=1e-6)  # type: ignore
    assert isinstance(experiment_metrics["regular_float"], float)


def test_metrics_step_and_timestamp(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that metric_step and timestamp fields are correctly handled.

    The metric_step field tracks the evolution of a metric over time.
    The timestamp field records when the metric was captured.
    """
    job_id = registered_jobs["job1"]["id"]
    timestamp1 = datetime.datetime(2024, 1, 15, 10, 30, 0, tzinfo=datetime.timezone.utc)
    timestamp2 = datetime.datetime(2024, 1, 15, 10, 35, 0, tzinfo=datetime.timezone.utc)
    timestamp3 = datetime.datetime(2024, 1, 15, 10, 40, 0, tzinfo=datetime.timezone.utc)

    # Post metrics with explicit step values and timestamps
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="training_loss",
        metric_value=0.9,
        metric_step=0,
        timestamp=timestamp1,
    )
    assert response.status_code == HTTPStatus.OK

    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="training_loss",
        metric_value=0.5,
        metric_step=1,
        timestamp=timestamp2,
    )
    assert response.status_code == HTTPStatus.OK

    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="training_loss",
        metric_value=0.2,
        metric_step=2,
        timestamp=timestamp3,
    )
    assert response.status_code == HTTPStatus.OK

    # Retrieve metric snapshots to verify step and timestamp are stored
    response = dioptra_client.jobs.get_metrics_snapshots_by_id(
        job_id=job_id,
        metric_name="training_loss",
    )
    assert response.status_code == HTTPStatus.OK

    snapshots = response.json()["data"]
    assert len(snapshots) == 3

    # Snapshots are returned in reverse order (most recent first)
    # Verify each snapshot has the correct step and timestamp
    snapshot_by_step = {s["step"]: s for s in snapshots}

    assert snapshot_by_step[0]["value"] == 0.9
    assert snapshot_by_step[0]["timestamp"] == timestamp1.isoformat()

    assert snapshot_by_step[1]["value"] == 0.5
    assert snapshot_by_step[1]["timestamp"] == timestamp2.isoformat()

    assert snapshot_by_step[2]["value"] == 0.2
    assert snapshot_by_step[2]["timestamp"] == timestamp3.isoformat()

    # Also test with ISO format string timestamp
    timestamp_str = "2024-01-15T11:00:00+00:00"
    response = dioptra_client.jobs.append_metric_by_id(
        job_id=job_id,
        metric_name="training_loss",
        metric_value=0.1,
        metric_step=3,
        timestamp=timestamp_str,
    )
    assert response.status_code == HTTPStatus.OK

    # Verify the new snapshot
    response = dioptra_client.jobs.get_metrics_snapshots_by_id(
        job_id=job_id,
        metric_name="training_loss",
    )
    assert response.status_code == HTTPStatus.OK

    snapshots = response.json()["data"]
    snapshot_by_step = {s["step"]: s for s in snapshots}

    assert snapshot_by_step[3]["value"] == 0.1
    assert snapshot_by_step[3]["timestamp"] == timestamp_str


def test_job_get_all(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that all jobs can be retrieved.

    Given an authenticated user and registered jobs this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all registered jobs.
    - The returned list of jobs matches the full list of registered jobs.
    """
    job_expected_list = list(registered_jobs.values())
    assert_retrieving_jobs_works(dioptra_client, expected=job_expected_list)


@pytest.mark.parametrize(
    "experiment_scoped", [False, True], ids=["jobs", "experiment-jobs"]
)
def test_job_show_deleted(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_experiments: dict[str, Any],
    experiment_scoped: bool,
) -> None:
    """Include deleted jobs only when requested, preserving experiment scoping."""
    experiment_id = registered_experiments["experiment1"]["id"]
    url = (
        f"/api/v1/experiments/{experiment_id}/jobs"
        if experiment_scoped
        else "/api/v1/jobs/"
    )
    deleted_id = registered_jobs["job3"]["id"]
    response = dioptra_client.jobs.delete_by_id(deleted_id)
    assert response.status_code == HTTPStatus.OK
    all_ids = {job["id"] for job in registered_jobs.values()}

    for query, expected_ids in (
        ({}, all_ids - {deleted_id}),
        ({"showDeleted": "false"}, all_ids - {deleted_id}),
        ({"showDeleted": "true"}, all_ids),
    ):
        response = client.get(url, query_string=query)
        assert response.status_code == HTTPStatus.OK
        listing = response.get_json()
        assert {job["id"] for job in listing["data"]} == expected_ids
        assert listing["totalNumResults"] == len(expected_ids)
        for job in listing["data"]:
            assert job["deleted"] is (job["id"] == deleted_id)

    if experiment_scoped:
        other_experiment_id = registered_experiments["experiment2"]["id"]
        response = client.get(
            f"/api/v1/experiments/{other_experiment_id}/jobs",
            query_string={"showDeleted": "true"},
        )
        assert response.status_code == HTTPStatus.OK
        assert response.get_json()["data"] == []
        assert response.get_json()["totalNumResults"] == 0


@pytest.mark.parametrize(
    "sortBy, descending , expected",
    [
        ("description", True, ["job2", "job1", "job3"]),
        ("description", False, ["job3", "job1", "job2"]),
        ("createdOn", True, ["job3", "job2", "job1"]),
        ("createdOn", False, ["job1", "job2", "job3"]),
    ],
)
def test_job_sort(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    sortBy: str,
    descending: bool,
    expected: list[str],
) -> None:
    """Test that jobs can be sorted by column.

    Given an authenticated user and registered jobs, this test validates the following
    sequence of actions:

    - A user registers three jobs descriptions:
      "The first job.",
      "The second job.",
      "Not retrieved.".
    - The user is able to retrieve a list of all registered jobs sorted by a column
      ascending/descending.
    - The returned list of jobs matches the order in the parametrize lists above.
    """

    expected_jobs = [registered_jobs[expected_name] for expected_name in expected]
    assert_retrieving_jobs_works(
        dioptra_client, sort_by=sortBy, descending=descending, expected=expected_jobs
    )


def test_job_search_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that jobs can be queried with a search term.

    Given an authenticated user and registered jobs this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all registered jobs with a query on its
      description.
    - The returned list of jobs matches the expected list from the query.
    """
    job_expected_list = list(registered_jobs.values())[:2]
    assert_retrieving_jobs_works(
        dioptra_client, expected=job_expected_list, search="description:*job*"
    )
    jobs_expected_list = list(registered_jobs.values())
    assert_retrieving_jobs_works(
        dioptra_client, expected=jobs_expected_list, search="*"
    )


def test_job_group_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that jobs can be queried with a group filter.

    Given an authenticated user and registered jobs this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all registered jobs with the specified
      group id.
    - The returned list of jobs matches the expected list from the query.
    """
    job_expected_list = list(registered_jobs.values())
    assert_retrieving_jobs_works(
        dioptra_client,
        expected=job_expected_list,
        group_id=auth_account["groups"][0]["id"],
    )


def test_delete_job(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that a job can be deleted by referencing its id.

    Given an authenticated user and registered jobs, this test validates the following
    sequence of actions:

    - The user deletes a job by referencing its id.
    - The user retrieves information about the deleted job.
    - The request succeeds and returns the deleted job.
    - The job snapshots can still be retrieved.
    """
    job_to_delete = registered_jobs["job1"]
    job_id = job_to_delete["id"]

    dioptra_client.jobs.delete_by_id(job_id)

    response = dioptra_client.jobs.get_by_id(job_id)
    assert response.status_code == HTTPStatus.OK

    for get in (
        dioptra_client.jobs.get_parameters,
        dioptra_client.jobs.get_artifact_parameters,
        dioptra_client.jobs.get_status,
        dioptra_client.jobs.get_mlflow_run_id,
    ):
        assert get(job_id).status_code == HTTPStatus.OK

    experiment_id = job_to_delete["experiment"]["id"]
    for get in (
        dioptra_client.experiments.jobs.get_by_id,
        dioptra_client.experiments.jobs.get_status,
        dioptra_client.experiments.jobs.get_mlflow_run_id,
    ):
        assert get(experiment_id, job_id).status_code == HTTPStatus.OK

    assert_retrieving_deleted_resource_snapshots_works(
        dioptra_client.jobs.snapshots,
        job_to_delete["id"],
    )


def test_scoped_job_delete_is_idempotent_and_scoped(
    dioptra_client, auth_account, registered_jobs, registered_experiments
):
    job = registered_jobs["job1"]
    job_id = job["id"]
    experiment_id = job["experiment"]["id"]
    other_experiment_id = next(
        experiment["id"]
        for experiment in registered_experiments.values()
        if experiment["id"] != experiment_id
    )
    assert dioptra_client.jobs.delete_by_id(job_id).status_code == HTTPStatus.OK
    before = dioptra_client.jobs.get_by_id(job_id).json()
    assert before["deleted"] is True

    assert (
        dioptra_client.experiments.jobs.delete_by_id(
            other_experiment_id, job_id
        ).status_code
        == HTTPStatus.NOT_FOUND
    )
    assert (
        dioptra_client.experiments.jobs.delete_by_id(experiment_id, job_id).status_code
        == HTTPStatus.OK
    )
    assert dioptra_client.jobs.delete_by_id(job_id).status_code == HTTPStatus.OK
    assert dioptra_client.jobs.get_by_id(job_id).json() == before
    assert (
        dioptra_client.experiments.jobs.delete_by_id(
            experiment_id, 999999999
        ).status_code
        == HTTPStatus.NOT_FOUND
    )


def test_delete_job_rejects_queue_id(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
) -> None:
    queue_id = registered_queues["queue1"]["id"]

    response = dioptra_client.jobs.delete_by_id(queue_id)

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert dioptra_client.queues.get_by_id(queue_id).status_code == HTTPStatus.OK


def test_job_get_status(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that the status of a job can be retrieved by the user.

    Given an authenticated user and registered jobs, this test validates the following
    sequence of actions:

    - The user is able to retrieve the status of a registered job.
    - The returned job status matches the expected status.
    """
    job_to_check = registered_jobs["job1"]
    status = "queued"
    asserts.assert_job_status_matches_expectations(
        dioptra_client, job_id=job_to_check["id"], expected=status
    )


def test_modify_job_status(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that the status of a job can be modified by the user.

    Given an authenticated user and registered jobs, this test validates the following
    sequence of actions:

    - The user is able to modify the status of a registered job.
    - The returned job status matches the expected new status.
    """
    job_to_change_status = registered_jobs["job1"]
    job_id = job_to_change_status["id"]
    experiment_id = job_to_change_status["experiment"]["id"]
    new_status = "started"
    dioptra_client.experiments.jobs.set_status(
        experiment_id=experiment_id, job_id=job_id, status=new_status
    )
    asserts.assert_job_status_matches_expectations(
        dioptra_client, job_id=job_to_change_status["id"], expected=new_status
    )


def test_modify_job_status_invalid_transition(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    job = registered_jobs["job1"]

    response = dioptra_client.experiments.jobs.set_status(
        experiment_id=job["experiment"]["id"],
        job_id=job["id"],
        status="finished",
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["error"] == "JobInvalidStatusTransitionError"


def test_modify_job_status_reset_rejected_preserves_mlflow_run(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_mlflowrun: dict[str, Any],
) -> None:
    job = registered_jobs["job1"]
    job_id = job["id"]
    experiment_id = job["experiment"]["id"]

    mlflow_response = dioptra_client.jobs.get_mlflow_run_id(job_id=job_id)
    assert mlflow_response.status_code == HTTPStatus.OK
    assert mlflow_response.json()["mlflowRunId"] is not None
    run_id = mlflow_response.json()["mlflowRunId"]

    response = dioptra_client.experiments.jobs.set_status(
        experiment_id=experiment_id,
        job_id=job_id,
        status="reset",
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert dioptra_client.jobs.get_by_id(job_id).json()["status"] == "queued"

    mlflow_response = dioptra_client.jobs.get_mlflow_run_id(job_id=job_id)
    assert mlflow_response.status_code == HTTPStatus.OK
    assert mlflow_response.json()["mlflowRunId"] == run_id


def test_manage_job_snapshots(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    """Test that different snapshots of a job can be retrieved by the user.

    Given an authenticated user and registered jobs, this test validates the following
    sequence of actions:

    - The user modifies a job status
    - The user retrieves information about the original snapshot of the job and gets
      the expected response
    - The user retrieves information about the new snapshot of the job and gets the
      expected response
    - The user retrieves a list of all snapshots of the job and gets the expected
      response
    """
    job_to_change_status = registered_jobs["job1"]
    job_id = job_to_change_status["id"]
    dioptra_client.experiments.jobs.set_status(
        experiment_id=job_to_change_status["experiment"]["id"],
        job_id=job_id,
        status="started",
    )
    modified_job = dioptra_client.jobs.get_by_id(job_id).json()

    # Run routine: resource snapshots tests
    routines.run_resource_snapshots_tests(
        dioptra_client.jobs.snapshots,
        resource_to_rename=job_to_change_status,
        modified_resource=modified_job,
        drop_additional_fields=["artifacts"],
    )


def test_tag_job(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_tags: dict[str, Any],
) -> None:
    """Test that tags can applied to jobs.

    Given an authenticated user, registered jobs, and registered tags this test
    validates the following sequence of actions:

    - The user appends tags to a job
    - The user retrieves information about the tags of the job and gets
      the expected response
    - The user removes a tag from a job
    - The user retrieves information about the tags of the job and gets
      the expected response
    - The user modifies a tag from a job
    - The user retrieves information about the tags of the job and gets
      the expected response
    - The user removes all tags from a job
    - The user attempts to retrieve information about the tags of the job and gets
      the gets the expected response of no tags
    """
    job = registered_jobs["job1"]
    tag_ids = [tag["id"] for tag in registered_tags.values()]

    # Run routine: resource tag tests
    routines.run_resource_tag_tests(
        dioptra_client.jobs.tags,
        job["id"],
        tag_ids=tag_ids,
    )


def test_add_logs(dioptra_client, auth_account, registered_jobs):
    log_records = [
        {
            "severity": "DEBUG",
            "loggerName": "hello_world.tasks",
            "message": "Log message 1",
        },
        {
            "severity": "INFO",
            "loggerName": "goodbye_world.tasks",
            "message": "Log message 2",
        },
        {
            "severity": "WARNING",
            "loggerName": "return_world.tasks",
            "message": "Log message 3",
        },
    ]

    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.append_logs_by_id(job_resource_id, log_records)

    assert resp.status_code == HTTPStatus.OK
    returned_logs = resp.json()

    # The createdOn timestamps on the returned records are unpredictable (the server set
    # them), so just ensure they are there.  Then delete them, so we can do a
    # predictable comparison.
    assert "createdOn" in returned_logs[0]
    assert "createdOn" in returned_logs[1]
    assert "createdOn" in returned_logs[2]

    del returned_logs[0]["createdOn"]
    del returned_logs[1]["createdOn"]
    del returned_logs[2]["createdOn"]

    assert returned_logs == log_records


def test_clean_unsafe_logs(dioptra_client, auth_account, registered_jobs):
    log_records = [
        {
            "severity": "INFO",
            "loggerName": "xss.tasks",
            "message": "<b><img src='' onerror='alert(\\'hax\\')'>I'm not trying to XSS you</b> Log message 1",
        },
        {
            "severity": "INFO",
            "loggerName": "xss.tasks",
            "message": '<a href="https://dioptra.org">Log message 2</a>',
        },
        {
            "severity": "INFO",
            "loggerName": "<script>alert('hello')</script>xss.tasks",
            "message": "Log message 3",
        },
    ]
    expected_log_records = [
        {
            "severity": "INFO",
            "loggerName": "xss.tasks",
            "message": '<b><img src="">I\'m not trying to XSS you</b> Log message 1',
        },
        {
            "severity": "INFO",
            "loggerName": "xss.tasks",
            "message": '<a href="https://dioptra.org" rel="noopener noreferrer">Log message 2</a>',
        },
        {
            "severity": "INFO",
            "loggerName": "xss.tasks",
            "message": "Log message 3",
        },
    ]

    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.append_logs_by_id(job_resource_id, log_records)

    assert resp.status_code == HTTPStatus.OK
    returned_logs = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for returned_log in returned_logs:
        assert "createdOn" in returned_log
        del returned_log["createdOn"]

    assert returned_logs == expected_log_records


def test_get_logs_all(dioptra_client, registered_jobs, registered_job_logs):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(job_resource_id)
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    assert returned_page == {
        "index": 0,
        "isComplete": True,
        "totalNumResults": 5,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=10",
        "data": registered_job_logs,
    }


def test_get_logs_page(dioptra_client, registered_jobs, registered_job_logs):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id,
        1,
        3,
    )
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    assert returned_page == {
        "index": 1,
        "isComplete": False,
        "totalNumResults": 5,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=3",
        "prev": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=3",
        "next": f"/api/v1/jobs/{job_resource_id}/log?index=4&pageLength=3",
        "data": registered_job_logs[1:4],
    }


def test_get_logs_search(dioptra_client, registered_jobs, registered_job_logs):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id,
        search='message:"*Log message 2*"',
    )
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    assert returned_page == {
        "index": 0,
        "isComplete": True,
        "totalNumResults": 1,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=10",
        "data": [registered_job_logs[1]],
    }


def test_get_logs_past_end(dioptra_client, registered_jobs, registered_job_logs):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id,
        999999,
        3,
    )
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    assert returned_page == {
        "index": 999999,
        "isComplete": True,
        "totalNumResults": 5,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=3",
        "prev": f"/api/v1/jobs/{job_resource_id}/log?index=999996&pageLength=3",
        "data": [],
    }


# Behavior when using a negative OFFSET in a query seems to be DB dependent.
# Sqlite treats it the same as offset 0, whereas postgres errors.  So if our
# behavior depends on DB behavior, our behavior is unpredictable.
# def test_get_logs_before_beginning(dioptra_client, registered_jobs, registered_job_logs):


def test_get_logs_zero_page_length(
    dioptra_client, registered_jobs, registered_job_logs
):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id,
        1,
        0,
    )
    assert resp.status_code == HTTPStatus.BAD_REQUEST, resp.json()


def test_get_logs_bad_job_id(dioptra_client, registered_jobs, registered_job_logs):
    resp = dioptra_client.jobs.get_logs_by_id(
        999999,
        1,
        3,
    )

    assert resp.status_code == HTTPStatus.NOT_FOUND


def test_get_logs_for_deleted_job(dioptra_client, registered_jobs, registered_job_logs):
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    response = dioptra_client.jobs.delete_by_id(job_resource_id)
    assert response.status_code == HTTPStatus.OK

    resp = dioptra_client.jobs.get_logs_by_id(job_resource_id)
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    assert resp.status_code == HTTPStatus.OK
    assert returned_page == {
        "index": 0,
        "isComplete": True,
        "totalNumResults": 5,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=10",
        "data": registered_job_logs,
    }


def test_forward_job_logs_using_loggers(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
) -> None:
    # Get the job ID to use for testing log forwarding.
    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    # Create named loggers to verify that different loggers will be forwarded and that
    # the logger name is included in the forwarded log records.
    hello_world_tasks_logger = logging.getLogger("hello_world.tasks")
    goodbye_world_tasks_logger = logging.getLogger("goodbye_world.tasks")
    return_world_tasks_logger = logging.getLogger("return_world.tasks")

    # Declare what is expected to be forwarded to the API for verification. Note that
    # the messages are not identical to what will be returned using get_logs_by_id,
    # because they get rendered using structlog before they're sent to the API.
    expected_log_records = [
        {
            "severity": "DEBUG",
            "loggerName": "hello_world.tasks",
            "message": "Log message 1",
        },
        {
            "severity": "INFO",
            "loggerName": "goodbye_world.tasks",
            "message": "Log message 2",
        },
        {
            "severity": "WARNING",
            "loggerName": "return_world.tasks",
            "message": "Log message 3",
        },
    ]

    # Set the logging level to DEBUG so that all messages are forwarded to the api. This
    # is necessary because the loggers are set to INFO by default, and we want to
    # capture a DEBUG message as well.
    old_logging_level = logging.getLogger().level
    logging.getLogger().setLevel(logging.DEBUG)

    with forward_job_logs_to_api(job_resource_id, client=dioptra_client):
        hello_world_tasks_logger.debug("Log message 1")
        goodbye_world_tasks_logger.info("Log message 2")
        return_world_tasks_logger.warning("Log message 3")

    # Sanity check: This message should not get forwarded because it is outside the
    # context
    goodbye_world_tasks_logger.info("Log message 4")

    # Restore the logging level to what it was before entering the context
    logging.getLogger().setLevel(old_logging_level)

    resp = dioptra_client.jobs.get_logs_by_id(job_resource_id)
    returned_page = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned_page["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    # The messages get rendered using structlog before they're sent, so they look
    # different. We just check that the original message is embedded in the returned
    # one, then delete them for a predictable comparison.
    for returned, expected in zip(returned_page["data"], expected_log_records):
        assert expected["message"] in returned["message"]
        del expected["message"]
        del returned["message"]

    # Note: We expect the total number of records returned is 3, not 4. The "Log message
    # 4" was emitted outside the context manager, so it was not forwarded to the API.
    assert returned_page == {
        "index": 0,
        "isComplete": True,
        "totalNumResults": 3,
        "first": f"/api/v1/jobs/{job_resource_id}/log?index=0&pageLength=10",
        "data": expected_log_records,
    }


def test_get_logs_filtered_by_severity(
    dioptra_client,
    registered_jobs,
    registered_job_logs,
):
    # Test that jobs logs can be filtered by severity

    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id,
        severity=["CRITICAL"],
    )
    returned = resp.json()

    # Validate that createdOn timestamps are present in the logs, then remove them for a
    # predictable comparison.
    for log in returned["data"]:
        assert "createdOn" in log
        del log["createdOn"]

    expected = [log for log in registered_job_logs if log["severity"] == "CRITICAL"]

    assert returned["data"] == expected


@pytest.mark.parametrize(
    "sortBy, descending , expected",
    [
        ("severity", True, ["WARNING", "INFO", "ERROR", "DEBUG", "CRITICAL"]),
        ("severity", False, ["CRITICAL", "DEBUG", "ERROR", "INFO", "WARNING"]),
    ],
)
def test_job_log_sort(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    registered_job_logs,
    sortBy: str,
    descending: bool,
    expected: list[str],
) -> None:
    # Test that jobs logs can be sorted by column, specifically severity.

    job = registered_jobs["job1"]
    job_resource_id = job["id"]

    resp = dioptra_client.jobs.get_logs_by_id(
        job_resource_id, sort_by=sortBy, descending=descending
    )
    returned = resp.json()
    returned_severities = [log["severity"] for log in returned["data"]]

    assert returned_severities == expected


@pytest.mark.parametrize("failure_stage", ["schema", "task_lookup", "artifact_input"])
def test_missing_artifact_task_marks_job_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_stage: str
) -> None:
    """Missing artifact classes must fail the job instead of leaving it started."""
    monkeypatch.chdir(tmp_path)
    context = run_dioptra_job.Context()
    context.mkdirs()
    client = MagicMock()
    logger = MagicMock()
    mlflow = MagicMock()
    monkeypatch.setattr(run_dioptra_job, "_get_client", MagicMock(return_value=client))
    monkeypatch.setattr(run_dioptra_job, "_validate_environment", MagicMock())
    monkeypatch.setattr(run_dioptra_job, "_unpack", MagicMock())
    monkeypatch.setattr(run_dioptra_job, "mlflow", mlflow)
    client.jobs.get_by_id.return_value = {
        "group": {"id": 1},
        "entrypoint": {"id": 2, "snapshotId": 3, "name": "greeting"},
    }
    client.jobs.get_config.return_value = {
        "tasks": {"hello": {"plugin": "greeting.tasks.hello"}},
        "graph": {"greeting_step": {"task": "hello"}},
    }
    client.jobs.get_parameters.return_value = {}
    client.jobs.get_mlflow_run_id.return_value = {
        "mlflowRunId": "00000000-0000-0000-0000-000000000001",
    }

    artifact_parameters = {}
    if failure_stage == "artifact_input":
        client.entrypoints.snapshots.get_artifact_plugins.return_value = []
        package_name = "1_2"
        plugin_dir = context.deserialize_dir / package_name
        artifact_parameters = {
            "greeting_input": {
                "artifact_id": 4,
                "artifact_snapshot_id": 5,
                "artifact_path": "greeting.txt",
                "artifact_task": {
                    "plugin_id": 1,
                    "plugin_snapshot_id": 2,
                    "file_name": "tasks.py",
                    "task_name": "TextArtifactTask_updated",
                    "outputs": [{"name": "contents"}],
                },
            }
        }
    else:
        package_name = f"artifact_failure_{failure_stage}"
        plugin_dir = context.serialize_dir / package_name
        client.entrypoints.snapshots.get_artifact_plugins.return_value = [
            {
                "name": package_name,
                "snapshotId": 2,
                "files": [
                    {
                        "filename": "tasks.py",
                        "tasks": {
                            "artifacts": [{"id": 1, "name": "TextArtifactTask_updated"}]
                        },
                    }
                ],
            }
        ]
        if failure_stage == "task_lookup":
            # Reach the later lookup independently of the earlier schema check.
            monkeypatch.setattr(run_dioptra_job, "_create_engine_schema", MagicMock())

    plugin_dir.mkdir()
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    # Metadata references the renamed task, but the Python code has the old name.
    (plugin_dir / "tasks.py").write_text(
        "class TextArtifactTask:\n    pass\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        run_dioptra_job,
        "_download_artifacts",
        MagicMock(return_value=artifact_parameters),
    )

    with pytest.raises(
        RuntimeError, match="Failed to locate artifact task: TextArtifactTask_updated"
    ):
        run_dioptra_job.main(job_id=26, experiment_id=11, logger=logger)

    assert client.experiments.jobs.set_status.call_args_list == [
        call(experiment_id=11, job_id=26, status="started"),
        call(experiment_id=11, job_id=26, status="failed"),
    ]
    if failure_stage == "artifact_input":
        assert logger.exception.call_args_list == [
            call("=== Run failed ==="),
            call("Job failed."),
        ]
        mlflow.end_run.assert_called_once_with("FAILED")
    else:
        logger.exception.assert_called_once_with("Job failed.")
        mlflow.start_run.assert_not_called()
