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
"""Fixtures representing resources needed for test suites"""

import importlib
import json
import os
import tarfile
import textwrap
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast
from unittest.mock import Mock

import mlflow
import pytest
import requests
import tomli as toml
from flask.testing import FlaskClient
from freezegun import freeze_time
from mlflow.tracking import MlflowClient
from pytest import MonkeyPatch
from sqlalchemy import select

from dioptra.client import (
    DioptraFile,
    select_one_or_more_files,
)
from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.restapi.authorization.authorizer import bind_authorizer
from dioptra.restapi.db import db, models
from dioptra.restapi.db.repository.groups import GroupRepository
from dioptra.restapi.db.repository.queues import QueueRepository
from dioptra.restapi.routes import (
    V1_GROUPS_ROUTE,
    V1_PLUGIN_PARAMETER_TYPES_ROUTE,
    V1_ROOT,
)
from dioptra.restapi.v1.shared import job_run_store
from dioptra.restapi.v1.shared.io_file_service import IOFileService
from dioptra.sdk.utilities.paths import set_cwd

from ..lib import actions, helpers, mock_mlflow, mock_rq
from ..lib.db import setup_ontology


@pytest.fixture(autouse=True)
def api_clock():
    """Keep dated fixture credentials valid; expiry tests may override the clock."""
    with freeze_time("Apr 2nd, 2025 12:00pm", auto_tick_seconds=1):
        yield


@pytest.fixture
def authenticated_client(client, auth_account):
    """The shared client after an explicit, successful credential login."""
    return client


@pytest.fixture
def authorization_scenario_factory(app_factory):
    """Build isolated authenticated scenarios for explicitly migrated resources.

    ``seed_resource(session, user, group, name)`` returns a persisted-resource
    snapshot after adding it through the resource's repository. The factory owns
    schema setup, actors, group grants, tags, session cookies, and cleanup.
    """
    apps = []

    def build(*, route, seed_resource, create_payload, update_payload):
        app = app_factory("dev")
        apps.append(app)
        with app.app_context():
            db.create_all()
            setup_ontology(db.session())
            owner = models.User("api_owner", "password")
            outsider = models.User("api_outsider", "password")
            reader = models.User("api_reader", "password")
            writer = models.User("api_worker", "password")
            groups = GroupRepository(db.session)
            private = models.Group("private", owner, public=False)
            public = models.Group("public", outsider, public=True)
            reader_group = models.Group("reader", reader, public=True)
            db.session.info["trusted_setup"] = True
            for group in (private, public, reader_group):
                groups.create(group)
            db.session.info.pop("trusted_setup")
            private.members.append(
                models.GroupMember(
                    user=reader,
                    read=True,
                    write=False,
                    share_read=False,
                    share_write=False,
                )
            )
            private.members.append(models.GroupMember(True, True, False, False, writer))
            db.session.commit()
            ids = {
                "private": private.group_id,
                "public": public.group_id,
            }
            actor_ids = {"owner": owner.user_id, "outsider": outsider.user_id}
            logins = {
                name: user.get_id()
                for name, user in (
                    ("owner", owner),
                    ("outsider", outsider),
                    ("reader", reader),
                    ("worker", writer),
                )
            }
            db.session.remove()
            # Only identities/private grants above need direct fixture setup.
            # Resource and tag creation use fresh sessions with ordinary authority.
            for actor, group_key, resource_key, name in (
                ("owner", "private", "hidden", "secret"),
                ("outsider", "public", "visible", "public"),
            ):
                bind_authorizer(db.session(), actor_ids[actor])
                user = db.session.get(models.User, actor_ids[actor])
                group = db.session.get(models.Group, ids[group_key])
                resource = seed_resource(db.session, user, group, name)
                tag = models.Tag(f"{group_key}_tag", group, user)
                db.session.add(tag)
                db.session.commit()
                ids[resource_key] = resource.resource_id
                ids[f"{group_key}_tag"] = tag.tag_id
                if resource_key == "hidden":
                    ids["snapshot"] = resource.resource_snapshot_id
                db.session.remove()

        def client_for(name):
            client = app.test_client()
            with client.session_transaction() as session:
                session["_user_id"] = logins[name]
                session["_fresh"] = True
            return client

        return helpers.ResourceAuthorizationScenario(
            app=app,
            route=route.rstrip("/"),
            ids=ids,
            client_for=client_for,
            create_payload=create_payload,
            update_payload=update_payload,
        )

    try:
        yield build
    finally:
        for app in reversed(apps):
            with app.app_context():
                db.session.remove()
                db.drop_all()


@pytest.fixture
def queue_authorization_scenario(authorization_scenario_factory):
    """Opt queues into the shared authorization contract with valid queue data."""

    def seed_resource(session, user, group, name):
        queue = models.Queue(name, models.Resource("queue", group), user, name)
        QueueRepository(session).create(queue)
        return queue

    return authorization_scenario_factory(
        route="/api/v1/queues",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
        },
        update_payload={"name": "updated", "description": "updated"},
    )


@pytest.fixture
def job_authorization_scenario(authorization_scenario_factory):
    def seed_resource(session, user, group, name):
        job = _seed_authorization_job(session, user, group, name)
        session.add(
            models.JobMetric(
                "accuracy", 0.5, None, 0, datetime.now(timezone.utc), job.resource
            )
        )
        session.add(models.JobLog("INFO", "worker", "private output", job.resource))
        return job

    return authorization_scenario_factory(
        route="/api/v1/jobs",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {},
        update_payload={},
    )


def _seed_authorization_job(session, user, group, name):
    experiment = models.Experiment(
        name, models.Resource("experiment", group), user, name
    )
    queue = models.Queue(name, models.Resource("queue", group), user, name)
    entry = models.EntryPoint(
        name,
        models.Resource("entry_point", group),
        user,
        name,
        "",
        "",
        [],
        [],
    )
    job = models.Job(name, models.Resource("job", group), user, "24h", "queued")
    job.entry_point_job = models.EntryPointJob(job.resource, entry, [], [])
    job.experiment_job = models.ExperimentJob(job.resource, experiment)
    job.queue_job = models.QueueJob(job.resource, queue)
    session.add(job)
    session.flush()
    session.add(models.JobMlflowRun(job.resource_id, f"{job.resource_id:032x}"))
    return job


@pytest.fixture
def artifact_authorization_scenario(authorization_scenario_factory):
    jobs = {}

    def register_fixture_output(session, user, group, name, job_id):
        job = session.scalar(select(models.Job).where(models.Job.resource_id == job_id))
        prefix = models.ArtifactStoragePrefix(f"0/{job.resource_id:032x}/artifacts")
        artifact = models.Artifact(
            name, models.Resource("artifact", group), user, False, 4
        )
        job.children.append(artifact.resource)
        session.add(artifact)
        session.flush()
        session.add(prefix)
        session.flush()
        artifact.location = models.ArtifactLocation(
            prefix.storage_prefix_id, f"{name}.txt"
        )
        session.flush()
        jobs[group.group_id] = job.resource_id
        return artifact

    def seed_resource(session, user, group, name):
        job = _seed_authorization_job(session, user, group, name)
        session.flush()
        return register_fixture_output(session, user, group, name, job.resource_id)

    return authorization_scenario_factory(
        route="/api/v1/artifacts",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "group": group_id,
            "job": jobs[group_id],
            "artifactPath": f"{name}.txt",
            "description": name,
        },
        update_payload={"description": "updated"},
    )


@pytest.fixture
def model_authorization_scenario(authorization_scenario_factory):
    def seed_resource(session, user, group, name):
        resource = models.MlModel(name, models.Resource("ml_model", group), user, name)
        session.add(resource)
        return resource

    return authorization_scenario_factory(
        route="/api/v1/models",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
        },
        update_payload={"name": "updated", "description": "updated"},
    )


@pytest.fixture
def plugin_authorization_scenario(authorization_scenario_factory):
    def seed_resource(session, user, group, name):
        resource = models.Plugin(name, models.Resource("plugin", group), user, name)
        session.add(resource)
        return resource

    return authorization_scenario_factory(
        route="/api/v1/plugins",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
        },
        update_payload={"name": "updated", "description": "updated"},
    )


@pytest.fixture
def type_authorization_scenario(authorization_scenario_factory):
    def seed_resource(session, user, group, name):
        resource = models.PluginTaskParameterType(
            name, models.Resource("plugin_task_parameter_type", group), user, name, {}
        )
        session.add(resource)
        return resource

    return authorization_scenario_factory(
        route="/api/v1/pluginParameterTypes",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
            "structure": {},
        },
        update_payload={"name": "updated", "description": "updated", "structure": {}},
    )


@pytest.fixture
def experiment_authorization_scenario(authorization_scenario_factory):
    def seed_resource(session, user, group, name):
        resource = models.Experiment(
            name, models.Resource("experiment", group), user, name
        )
        session.add(resource)
        return resource

    return authorization_scenario_factory(
        route="/api/v1/experiments",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
        },
        update_payload={"name": "updated", "description": "updated"},
    )


@pytest.fixture
def entrypoint_authorization_scenario(authorization_scenario_factory):
    plugins = {}
    snapshots = {}
    graph = "run:\n  noop: {}\n"

    def seed_resource(session, user, group, name):
        plugin = models.Plugin(name, models.Resource("plugin", group), user, name)
        file = models.PluginFile(
            name, models.Resource("plugin_file", group), user, "noop.py", ""
        )
        file.tasks.append(models.FunctionTask("noop", file, [], []))
        plugin.plugin_plugin_files.append(models.PluginPluginFile(plugin, file))
        session.add(plugin)
        session.flush()
        plugins[group.group_id] = plugin.resource_id
        snapshots[group.group_id] = plugin.resource_snapshot_id
        resource = models.EntryPoint(
            name,
            models.Resource("entry_point", group),
            user,
            name,
            graph,
            "",
            [],
            [],
        )
        resource.entry_point_plugins.append(models.EntryPointPlugin(resource, plugin))
        session.add(resource)
        return resource

    scenario = authorization_scenario_factory(
        route="/api/v1/entrypoints",
        seed_resource=seed_resource,
        create_payload=lambda group_id, name: {
            "name": name,
            "description": "description",
            "group": group_id,
            "taskGraph": graph,
            "artifactGraph": "",
            "parameters": [],
            "artifactParameters": [],
            "plugins": [plugins[group_id]],
        },
        update_payload=lambda group_id: {
            "name": "updated",
            "description": "updated",
            "taskGraph": graph,
            "artifactGraph": "",
            "parameters": [],
            "artifactParameters": [],
            "pluginSnapshotIds": [snapshots[group_id]],
            "artifactPluginSnapshotIds": [],
        },
    )
    return scenario


@pytest.fixture
def draft_authorization(
    client, auth_account, fake_data, db_session
) -> helpers.DraftAuthorizationContext:
    """Enforce authentication and add another member of the draft owner's group."""
    import dioptra.restapi.db.models as models

    shared = fake_data.account()
    db_session.add_all([shared.user, shared.group])
    group = db_session.get(models.Group, auth_account["default_group_id"])
    assert group is not None
    group.members.append(models.GroupMember(True, True, True, True, shared.user))
    db_session.commit()
    return helpers.DraftAuthorizationContext(client, db_session, shared.user)


@pytest.fixture
def io_file_service(dependency_injector) -> IOFileService:
    return dependency_injector.get(IOFileService)


@pytest.fixture
@freeze_time("Apr 1st, 2025 5:00am", auto_tick_seconds=1)
def registered_users(client: FlaskClient) -> dict[str, Any]:
    password = "supersecurepassword"
    user1_response = actions.register_user(client, "user1", password).get_json()
    user2_response = actions.register_user(client, "user2", password).get_json()
    user3_response = actions.register_user(client, "name", password).get_json()
    users_info = {
        "user1": user1_response,
        "user2": user2_response,
        "user3": user3_response,
    }

    for _, user_info in users_info.items():
        user_info["password"] = password
        personal_group = next(
            group
            for group in user_info["groups"]
            if group["name"] == user_info["username"]
        )
        user_info["default_group_id"] = personal_group["id"]

    return users_info


@pytest.fixture
@freeze_time("Apr 1st, 2025 5:30am", auto_tick_seconds=1)
def auth_account(
    client: FlaskClient,
    registered_users: dict[str, Any],  # noqa: F811
) -> dict[str, Any]:
    user_info = cast(dict[str, Any], registered_users["user1"])
    login_response = actions.login(
        client, username=user_info["username"], password=user_info["password"]
    )
    if login_response.status_code != HTTPStatus.OK:
        raise ValueError("User login failed.")
    return user_info


@pytest.fixture
@freeze_time("Apr 1st, 2025", auto_tick_seconds=1)
def registered_tags(
    client: FlaskClient, auth_account: dict[str, Any]
) -> dict[str, Any]:
    tag1_response = actions.register_tag(
        client,
        name="tag_one",
        group_id=auth_account["default_group_id"],
    ).get_json()
    tag2_response = actions.register_tag(
        client,
        name="tag_two",
        group_id=auth_account["default_group_id"],
    ).get_json()
    tag3_response = actions.register_tag(
        client,
        name="name",
        group_id=auth_account["default_group_id"],
    ).get_json()
    return {
        "tag1": tag1_response,
        "tag2": tag2_response,
        "tag3": tag3_response,
    }


@pytest.fixture
def artifact_info() -> dict[str, dict[str, str]]:
    """Provide two job outputs under one run and a repeated path under another run."""
    return {
        "artifact1": {
            "job_name": "job1",
            "name": "model v1.artifact",
            "description": "Model artifact.",
        },
        "artifact2": {
            "job_name": "job1",
            "name": "cnn.artifact",
            "description": "Trained conv net model artifact.",
        },
        "artifact3": {
            "job_name": "job2",
            "name": "model.artifact",
            "description": "Another model",
        },
        "artifact4": {
            "job_name": "job3",
            "name": "model v1.artifact",
            "description": "Fine-tuned model.",
        },
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 3:00pm", auto_tick_seconds=1)
def mlflow_artifact_paths(
    mockup_mlflow: MlflowClient,
    registered_mlflowrun: dict[str, Any],
    artifact_info: dict[str, dict[str, str]],
) -> dict[str, str]:
    """Publish the fixture artifacts to their jobs' bound runs.

    Args:
        mockup_mlflow: Test tracking client that records uploads.
        registered_mlflowrun: Current run metadata for each job.
        artifact_info: File names, job names and descriptions for fixture artifacts.

    Returns:
        The published run-relative path for each fixture artifact.
    """
    artifact_paths = {}
    for name, artifact in artifact_info.items():
        run_id = registered_mlflowrun[artifact["job_name"]]["mlflowRunId"]
        mlflow.start_run(run_id)
        mlflow.log_artifact(
            artifact_path=None,
            local_path=artifact["name"],
        )
        artifact_paths[name] = artifact["name"]
        mlflow.end_run()
    return artifact_paths


@pytest.fixture
@freeze_time("Apr 1st, 2025 4:00pm", auto_tick_seconds=1)
def registered_artifacts(
    client: FlaskClient,
    mockup_mlflow: MlflowClient,
    auth_account: dict[str, Any],
    registered_jobs: dict[str, Any],
    artifact_info: dict[str, dict[str, str]],
    mlflow_artifact_paths: dict[str, str],
) -> dict[str, Any]:
    """Register the uploaded fixture files and return their responses by fixture name.

    Args:
        client: Authenticated Flask client.
        mockup_mlflow: Tracking service double used by the fixture.
        auth_account: User and group for the registrations.
        registered_jobs: Jobs that produced the uploaded files.
        artifact_info: Fixture descriptions and producer names.
        mlflow_artifact_paths: Uploaded paths in the producing runs.

    Returns:
        Registration responses for the requested artifacts.
    """
    group_id = auth_account["groups"][0]["id"]
    result = {}
    for name, artifact in artifact_info.items():
        response = actions.register_artifact(
            client,
            artifact_path=mlflow_artifact_paths[name],
            description=artifact["description"],
            job_id=registered_jobs[artifact["job_name"]]["id"],
            group_id=group_id,
        )
        assert response.status_code == HTTPStatus.OK
        result[name] = response.get_json()
    return result


@pytest.fixture
@freeze_time("Apr 1st, 2025 5:00pm", auto_tick_seconds=1)
def registered_models(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_artifacts: dict[str, Any],
) -> dict[str, Any]:
    group_id = auth_account["groups"][0]["id"]
    model1_response = actions.register_model(
        client,
        name="my_tensorflow_model",
        description="Trained model",
        group_id=group_id,
    ).get_json()
    model2_response = actions.register_model(
        client,
        name="model2",
        description="Trained model",
        group_id=group_id,
    ).get_json()
    model3_response = actions.register_model(
        client,
        name="model3",
        description="",
        group_id=group_id,
    ).get_json()

    # actions.register_model_version(
    #     client,
    #     model_id=model1_response["id"],
    #     artifact_id=registered_artifacts["artifact1"]["id"],
    #     description="initial version",
    # ).get_json()
    # actions.register_model_version(
    #     client,
    #     model_id=model2_response["id"],
    #     artifact_id=registered_artifacts["artifact2"]["id"],
    #     description="initial version",
    # ).get_json()
    # actions.register_model_version(
    #     client,
    #     model_id=model3_response["id"],
    #     artifact_id=registered_artifacts["artifact3"]["id"],
    # ).get_json()
    # actions.register_model_version(
    #     client,
    #     model_id=model1_response["id"],
    #     artifact_id=registered_artifacts["artifact4"]["id"],
    #     description="new version",
    # ).get_json()

    # return {
    #     "model1": actions.get_model(client, model1_response["id"]).get_json(),
    #     "model2": actions.get_model(client, model2_response["id"]).get_json(),
    #     "model3": actions.get_model(client, model3_response["id"]).get_json(),
    # }

    return {
        "model1": model1_response,
        "model2": model2_response,
        "model3": model3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 6:00pm", auto_tick_seconds=1)
def registered_model_versions(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_models: dict[str, Any],
    registered_artifacts: dict[str, Any],
) -> dict[str, Any]:
    version1_response = actions.register_model_version(
        client,
        model_id=registered_models["model1"]["id"],
        artifact_id=registered_artifacts["artifact1"]["id"],
        description="initial version",
    ).get_json()
    version2_response = actions.register_model_version(
        client,
        model_id=registered_models["model2"]["id"],
        artifact_id=registered_artifacts["artifact2"]["id"],
        description="initial version",
    ).get_json()
    version3_response = actions.register_model_version(
        client,
        model_id=registered_models["model3"]["id"],
        artifact_id=registered_artifacts["artifact3"]["id"],
        description="initial version",
    ).get_json()
    version4_response = actions.register_model_version(
        client,
        model_id=registered_models["model2"]["id"],
        artifact_id=registered_artifacts["artifact4"]["id"],
        description="Not retrieved.",
    ).get_json()
    version5_response = actions.register_model_version(
        client,
        model_id=registered_models["model1"]["id"],
        artifact_id=registered_artifacts["artifact4"]["id"],
        description="new version",
    ).get_json()

    return {
        "version1": version1_response,
        "version2": version2_response,
        "version3": version3_response,
        "version4": version4_response,
        "version5": version5_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 8:00am", auto_tick_seconds=1)
def registered_plugins(
    client: FlaskClient, auth_account: dict[str, Any]
) -> dict[str, Any]:
    plugin1_response = actions.register_plugin(
        client,
        name="plugin_one",
        description="The first plugin.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    plugin2_response = actions.register_plugin(
        client,
        name="plugin_two",
        description="The second plugin.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    plugin3_response = actions.register_plugin(
        client,
        name="plugin_three",
        description="Not retrieved.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    return {
        "plugin1": plugin1_response,
        "plugin2": plugin2_response,
        "plugin3": plugin3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 8:30am", auto_tick_seconds=1)
def registered_plugin_with_files(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:

    plugin_response = actions.register_plugin(
        client,
        name="plugin",
        description="The plugin with files.",
        group_id=auth_account["default_group_id"],
    ).get_json()

    contents = textwrap.dedent(
        """from dioptra import pyplugs

        @pyplugs.register
        def hello_world(name: str) -> str:
            return f"Hello, {name}!"
        """
    )

    hello_world_task = {
        "name": "hello_world",
        "inputParams": [
            {
                "name": "name",
                "parameterType": registered_plugin_parameter_types["string"]["id"],
            }
        ],
        "outputParams": [
            {
                "name": "hello_world_message",
                "parameterType": registered_plugin_parameter_types["string"]["id"],
            }
        ],
    }

    plugin_file1_response = actions.register_plugin_file(
        client,
        plugin_id=plugin_response["id"],
        filename="plugin_file_one.py",
        description="The first plugin file.",
        function_tasks=[hello_world_task],
        contents=contents,
    ).get_json()

    plugin_file2_response = actions.register_plugin_file(
        client,
        plugin_id=plugin_response["id"],
        filename="plugin_file_two.py",
        description="The second plugin file.",
        function_tasks=[hello_world_task],
        contents=contents,
    ).get_json()
    plugin_file3_response = actions.register_plugin_file(
        client,
        plugin_id=plugin_response["id"],
        filename="plugin_file_three.py",
        description="Not Retrieved.",
        function_tasks=[hello_world_task],
        contents=contents,
    ).get_json()

    return {
        "plugin": plugin_response,
        "plugin_file1": plugin_file1_response,
        "plugin_file2": plugin_file2_response,
        "plugin_file3": plugin_file3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 9:00am", auto_tick_seconds=1)
def registered_plugin_with_file_and_tasks(
    client: FlaskClient,
    auth_account: dict[str, Any],
) -> dict[str, Any]:
    plugin_response = actions.register_plugin(
        client,
        name="plugin",
        description="The plugin with files.",
        group_id=auth_account["default_group_id"],
    ).get_json()
    contents = textwrap.dedent(
        """from dioptra import pyplugs

        @pyplugs.register
        def hello_world(name: str) -> str:
            return f"Hello, {name}!"


        @pyplugs.register
        def add_one(x: int) -> int:
            return x + 1
        """
    )
    string_type_response = actions.register_plugin_parameter_type(
        client,
        name="string",
        group_id=auth_account["default_group_id"],
        structure=None,
        description="The plugin parameter string type.",
    ).get_json()
    integer_type_response = actions.register_plugin_parameter_type(
        client,
        name="integer",
        group_id=auth_account["default_group_id"],
        structure=None,
        description="The plugin parameter integer type.",
    ).get_json()
    hello_world_task = {
        "name": "hello_world",
        "inputParams": [{"name": "name", "parameterType": string_type_response["id"]}],
        "outputParams": [
            {
                "name": "hello_world_message",
                "parameterType": string_type_response["id"],
            }
        ],
    }
    add_one_task = {
        "name": "add_one",
        "inputParams": [{"name": "x", "parameterType": integer_type_response["id"]}],
        "outputParams": [
            {
                "name": "value",
                "parameterType": integer_type_response["id"],
            }
        ],
    }
    plugin_task_list = [hello_world_task, add_one_task]
    plugin_file_response = actions.register_plugin_file(
        client,
        plugin_id=plugin_response["id"],
        description="The plugin file with tasks.",
        filename="plugin_file.py",
        contents=contents,
        function_tasks=plugin_task_list,
    ).get_json()
    return {
        "plugin": plugin_response,
        "plugin_file": plugin_file_response,
        "string_parameter_type": string_type_response,
        "integer_parameter_type": integer_type_response,
        "tasks": plugin_task_list,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 9:40am", auto_tick_seconds=1)
def registered_artifact_plugins(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    plugin_response = actions.register_plugin(
        client,
        name="artifact_plugin",
        description="An artifact plugin with files.",
        group_id=auth_account["default_group_id"],
    ).get_json()
    contents = textwrap.dedent(
        """from dioptra.sdk.api.artifact import ArtifactTaskInterface
        from pathlib import Path

        class TestArtifactTask(ArtifactTaskInterface):
            @staticmethod
            def serialize(
                working_dir: Path, name: str, contents: str, **kwargs
            ) -> Path:
                result = Path(working_dir, name)
                result.write_text(contents, encoding="UTF-8", newline="")
                return result

            @staticmethod
            def deserialize(working_dir: Path, path: str, **kwargs) -> str:
                return Path(working_dir, path).read_text()

            @staticmethod
            def validation() -> dict[str, Any] | None:
                return None

            @staticmethod
            def name() -> str:
                return "test_artifact"
        """
    )
    test_artifact_task = {
        "name": "TestArtifactTask",
        "outputParams": [
            {
                "name": "contents",
                "parameterType": registered_plugin_parameter_types["string"]["id"],
            }
        ],
    }
    artifact_task_list = [test_artifact_task]
    plugin_file_response = actions.register_plugin_file(
        client,
        plugin_id=plugin_response["id"],
        description="The artifact plugin file with tasks.",
        filename="artifact_file.py",
        contents=contents,
        artifact_tasks=artifact_task_list,
    ).get_json()
    return {
        "artifact_plugin": {
            "plugin_id": plugin_response["id"],
            "plugin_file": plugin_file_response,
        }
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 10:00am", auto_tick_seconds=1)
def registered_queues(
    client: FlaskClient, auth_account: dict[str, Any]
) -> dict[str, Any]:
    queue1_response = actions.register_queue(
        client,
        name="tensorflow_cpu",
        description="The first queue.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    queue2_response = actions.register_queue(
        client,
        name="tensorflow_gpu",
        description="The second queue.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    queue3_response = actions.register_queue(
        client,
        name="pytorch_cpu",
        description="Not retrieved.",
        group_id=auth_account["groups"][0]["id"],
    ).get_json()
    return {
        "queue1": queue1_response,
        "queue2": queue2_response,
        "queue3": queue3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 7:00am", auto_tick_seconds=1)
def registered_groups(
    client: FlaskClient, auth_account: dict[str, Any]
) -> dict[str, Any]:
    response = client.get(f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/").get_json()
    return {group["name"]: group for group in response["data"]}


@pytest.fixture
@freeze_time("Apr 1st, 2025 9:30am", auto_tick_seconds=1)
def registered_plugin_parameter_types(
    client: FlaskClient, auth_account: dict[str, Any]
) -> dict[str, Any]:
    built_in_types = {"any", "number", "integer", "string", "boolean", "null"}
    response = client.get(
        f"/{V1_ROOT}/{V1_PLUGIN_PARAMETER_TYPES_ROUTE}",
        follow_redirects=True,
        query_string={
            "groupId": auth_account["default_group_id"],
            "pageLength": 10,
        },
    )
    assert response.status_code == 200, response.get_json()
    response = response.get_json()
    built_in_types_dict = {
        param_type["name"]: param_type
        for param_type in response["data"]
        if param_type["name"] in built_in_types
    }
    plugin_param_type1_response = actions.register_plugin_parameter_type(
        client,
        name="image_shape",
        group_id=auth_account["groups"][0]["id"],
        structure={"list": "integer"},
        description="The dimensions of an image",
    ).get_json()
    plugin_param_type2_response = actions.register_plugin_parameter_type(
        client,
        name="model_output",
        group_id=auth_account["groups"][0]["id"],
        structure={"list": "number"},
        description="The softmax scores from a model",
    ).get_json()
    plugin_param_type3_response = actions.register_plugin_parameter_type(
        client,
        name="model",
        group_id=auth_account["groups"][0]["id"],
        structure={},
        description="Opaque type for an ml model",
    ).get_json()
    return {
        **built_in_types_dict,
        "plugin_param_type1": plugin_param_type1_response,
        "plugin_param_type2": plugin_param_type2_response,
        "plugin_param_type3": plugin_param_type3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 12:00pm", auto_tick_seconds=1)
def registered_experiments(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_entrypoints: dict[str, Any],
) -> dict[str, Any]:
    entrypoint_ids = [
        entrypoint["id"] for entrypoint in registered_entrypoints.values()
    ]
    experiment1_response = actions.register_experiment(
        client,
        name="experiment1",
        group_id=auth_account["default_group_id"],
        description="test description",
        entrypoint_ids=entrypoint_ids,
    ).get_json()
    experiment2_response = actions.register_experiment(
        client,
        name="experiment2",
        group_id=auth_account["default_group_id"],
        description="test description",
        entrypoint_ids=entrypoint_ids,
    ).get_json()
    experiment3_response = actions.register_experiment(
        client,
        name="experiment3",
        group_id=auth_account["default_group_id"],
        description="test description",
        entrypoint_ids=entrypoint_ids,
    ).get_json()
    return {
        "experiment1": experiment1_response,
        "experiment2": experiment2_response,
        "experiment3": experiment3_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 11:00am", auto_tick_seconds=1)
def registered_entrypoints(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_with_files: dict[str, Any],
) -> dict[str, Any]:
    task_graph = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: $entrypoint_param_1
        """
    )
    task_graph_no_params = textwrap.dedent(
        """# my entrypoint graph
        message:
          hello_world: world
        """
    )

    parameters = [
        {
            "name": "entrypoint_param_1",
            "defaultValue": "default",
            "parameterType": "string",
        },
        {
            "name": "entrypoint_param_2",
            "defaultValue": "1.0",
            "parameterType": "float",
        },
        {
            "name": "entrypoint_param_3",
            "defaultValue": "/path",
            "parameterType": "string",
        },
        {
            "name": "entrypoint_param_4",
            "defaultValue": "1",
            "parameterType": "integer",
        },
        {
            "name": "entrypoint_param_5",
            "defaultValue": '["a", "b", {"c": 1}]',
            "parameterType": "list",
        },
    ]
    plugin_ids = [registered_plugin_with_files["plugin"]["id"]]
    queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    entrypoint1_response = actions.register_entrypoint(
        client,
        name="entrypoint_one",
        description="The first entrypoint.",
        group_id=auth_account["groups"][0]["id"],
        task_graph=task_graph,
        parameters=parameters,
        plugin_ids=plugin_ids,
        queue_ids=queue_ids,
    ).get_json()
    entrypoint2_response = actions.register_entrypoint(
        client,
        name="entrypoint_two",
        description="The second entrypoint.",
        group_id=auth_account["groups"][0]["id"],
        task_graph=task_graph,
        parameters=parameters,
        plugin_ids=plugin_ids,
        queue_ids=queue_ids,
    ).get_json()
    entrypoint3_response = actions.register_entrypoint(
        client,
        name="entrypoint_three",
        description="Not retrieved.",
        group_id=auth_account["groups"][0]["id"],
        task_graph=task_graph,
        parameters=parameters,
        plugin_ids=plugin_ids,
        queue_ids=queue_ids,
    ).get_json()
    entrypoint_no_params = actions.register_entrypoint(
        client,
        name="entrypoint_no_params",
        description="No params Entry-Point.",
        group_id=auth_account["groups"][0]["id"],
        task_graph=task_graph_no_params,
        parameters=[],
        plugin_ids=plugin_ids,
        queue_ids=queue_ids,
    ).get_json()
    return {
        "entrypoint1": entrypoint1_response,
        "entrypoint2": entrypoint2_response,
        "entrypoint3": entrypoint3_response,
        "entrypoint_no_params": entrypoint_no_params,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 1:00pm", auto_tick_seconds=1)
def registered_jobs(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_experiments: dict[str, Any],
    registered_entrypoints: dict[str, Any],
    monkeypatch: MonkeyPatch,
) -> dict[str, Any]:
    # Inline import necessary to prevent circular import
    import dioptra.restapi.v1.shared.rq_service as rq_service

    monkeypatch.setattr(rq_service, "RQQueue", mock_rq.MockRQQueue)

    queue_id = registered_queues["queue1"]["id"]
    experiment_id = registered_experiments["experiment1"]["id"]
    entrypoint_id = registered_entrypoints["entrypoint1"]["id"]
    values = {
        registered_entrypoints["entrypoint1"]["parameters"][0]["name"]: "new_value",
    }
    timeout = "24h"
    job1_response = actions.register_job(
        client=client,
        queue_id=queue_id,
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        description="The first job.",
        values=values,
        timeout=timeout,
    ).get_json()
    job2_response = actions.register_job(
        client=client,
        queue_id=queue_id,
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        description="The second job.",
        values=values,
        timeout=timeout,
    ).get_json()
    job3_response = actions.register_job(
        client=client,
        queue_id=queue_id,
        experiment_id=experiment_id,
        entrypoint_id=entrypoint_id,
        description="Not retrieved.",
        values=values,
        timeout=timeout,
    ).get_json()
    return {
        "job1": job1_response,
        "job2": job2_response,
        "job3": job3_response,
    }


@pytest.fixture
def registered_mlflowrun(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_jobs: dict[str, Any],
) -> dict[str, Any]:
    """Retrieve the MLflow bindings allocated during ordinary job submission.

    Args:
        dioptra_client: API client for the fixture application.
        registered_jobs: Submitted jobs keyed by their fixture names.

    Returns:
        The run responses keyed by job fixture name.
    """
    return {
        name: dioptra_client.jobs.get_mlflow_run_id(job["id"]).json()
        for name, job in registered_jobs.items()
    }


@pytest.fixture
def resources_tar_file() -> DioptraFile:
    path = Path(__file__).absolute().parent / "workflows" / "resource_import_files"
    with set_cwd(path):
        with NamedTemporaryFile(suffix=".tar.gz", delete=False) as f:
            with tarfile.open(fileobj=f, mode="w:gz") as tar:
                tar.add("dioptra.toml")
                tar.add("plugins", recursive=True)
                tar.add("entrypoints", recursive=True)

        yield select_one_or_more_files([f.name])[0]

        os.unlink(f.name)


@pytest.fixture
def repository_http(monkeypatch):
    downloader = importlib.import_module(
        "dioptra.restapi.v1.workflows.lib.download_repository_archive"
    )
    with requests.Session() as session:
        monkeypatch.setattr(session, "get", Mock())
        monkeypatch.setattr(downloader, "Session", lambda: session)
        yield session


@pytest.fixture
def repository_response():
    def make_response(body=b"", *, status=200, headers=None):
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers or {})
        response.raw = BytesIO(
            body if isinstance(body, bytes) else json.dumps(body).encode()
        )
        return response

    return make_response


@pytest.fixture
def resource_import_source(request, repository_http, repository_response):
    """Encode content for the explicitly requested source and return its hash."""
    with ExitStack() as stack:

        def build(contents):
            source = request.param
            if source == "files":
                files = [
                    DioptraFile(name, stack.enter_context(BytesIO(data)), None)
                    for name, data in contents.items()
                ]
                hash = sha256()
                for name in sorted(contents, key=Path):
                    hash.update(contents[name])
                return files, hash.hexdigest()

            prefix = "snapshot/" if source in {"github", "gitlab"} else ""
            output = stack.enter_context(BytesIO())
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name, data in contents.items():
                    member = tarfile.TarInfo(prefix + name)
                    member.size = len(data)
                    archive.addfile(member, BytesIO(data))
            archive_bytes = output.getvalue()
            output.seek(0)
            if source == "tar.gz":
                return DioptraFile("resources.tar.gz", output, None), sha256(
                    archive_bytes
                ).hexdigest()

            commit = "a" * 40
            if source == "github":
                url = "https://github.com/owner/project.git#feature/import"
                base = "https://api.github.com/repos/owner/project"
                responses = {
                    base: repository_response({"private": False}),
                    base + "/commits/feature%2Fimport": repository_response(
                        {"sha": commit}
                    ),
                    base + "/tarball/" + commit: repository_response(archive_bytes),
                }
            else:
                url = "https://gitlab.com/group/subgroup/project"
                base = "https://gitlab.com/api/v4/projects/group%2Fsubgroup%2Fproject"
                responses = {
                    base: repository_response(
                        {"visibility": "public", "default_branch": "main"}
                    ),
                    base + "/repository/commits/main": repository_response(
                        {"id": commit}
                    ),
                    base
                    + "/repository/archive.tar.gz?sha="
                    + commit
                    + "&include_lfs_blobs=false": repository_response(archive_bytes),
                }
            repository_http.get.side_effect = lambda url, **kwargs: responses[url]
            return url, commit

        yield build


@pytest.fixture
def resources_import_config() -> dict[str, Any]:
    path = Path(__file__).absolute().parent / "workflows" / "resource_import_files"
    with set_cwd(path):
        with open(path / "dioptra.toml", "rb") as f:
            return toml.load(f)


@pytest.fixture
def mockup_mlflow(monkeypatch: MonkeyPatch) -> mock_mlflow.MockMlflowClient:
    monkeypatch.setattr(mlflow, "create_experiment", mock_mlflow.create_experiment)
    monkeypatch.setattr(mlflow, "start_run", mock_mlflow.start_run)
    monkeypatch.setattr(mlflow, "end_run", mock_mlflow.end_run)
    monkeypatch.setattr(mlflow, "set_tag", mock_mlflow.set_tag)
    monkeypatch.setattr(mlflow, "log_dict", mock_mlflow.log_dict)
    monkeypatch.setattr(mlflow, "log_params", mock_mlflow.log_params)
    monkeypatch.setattr(mlflow, "log_artifact", mock_mlflow.log_artifact)
    monkeypatch.setattr(mlflow, "get_artifact_uri", mock_mlflow.get_artifact_uri)

    monkeypatch.setattr(
        job_run_store,
        "get_mlflow_artifact_repository",
        mock_mlflow.get_artifact_repository,
    )
    return mock_mlflow.MockMlflowClient()


swap_plugins = {
    "plugin1": {"filename": "plugin1.py", "tasks": {"task1": ["arg1"]}},
    "plugin9": {
        "filename": "plugin9.py",
        "tasks": {
            "task2": ["arg2", "arg3"],
            "task4": ["arg5"],
        },
    },
    "plugin13": {
        "filename": "plugin13.py",
        "tasks": {
            "task10": ["arg3", "arg4"],
        },
    },
}

swap_entrypoints = {
    "swap_test.yml": {
        "name": "swap_test",
        "params": ["global1", "global3", "global6", "global9", "global12"],
    },
    "no_swap_test.yml": {
        "name": "no_swap_test",
        "params": ["global1", "global6", "global12"],
    },
}


@pytest.fixture
@freeze_time("Apr 1st, 2025 11:00am", auto_tick_seconds=1)
def registered_multi_task_plugin(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> int:
    """Create a plugin with multiple tasks for testing swaps validation.

    Returns:
        The plugin ID.
    """
    registered_plugin = actions.register_plugin(
        client,
        group_id=auth_account["default_group_id"],
        name="swap_test_plugin",
        description="A plugin exposing four tasks.",
    ).get_json()

    filename = "tasks.py"
    description = "The task plugin file exposing four tasks."
    contents = textwrap.dedent(
        """from dioptra import pyplugs

        @pyplugs.register
        def task_one(name: str) -> str:
            return f'Task One says hello to {name}!'

        @pyplugs.register
        def task_two(name: str) -> str:
            return f'Task Two greets {name}!'

        @pyplugs.register
        def task_three(name: str) -> str:
            return f'Task Three welcomes {name}!'

        @pyplugs.register
        def task_int(name: str) -> int:
            return len(name)
        """
    )

    string_parameter_type = registered_plugin_parameter_types["string"]
    integer_parameter_type = registered_plugin_parameter_types["integer"]

    tasks = [
        {
            "name": "task_one",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                }
            ],
            "outputParams": [
                {
                    "name": "greeting",
                    "parameterType": string_parameter_type["id"],
                }
            ],
        },
        {
            "name": "task_two",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                }
            ],
            "outputParams": [
                {
                    "name": "greeting",
                    "parameterType": string_parameter_type["id"],
                }
            ],
        },
        {
            "name": "task_three",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                }
            ],
            "outputParams": [
                {
                    "name": "greeting",
                    "parameterType": string_parameter_type["id"],
                }
            ],
        },
        {
            "name": "task_int",
            "inputParams": [
                {
                    "name": "name",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                }
            ],
            "outputParams": [
                {
                    "name": "value",
                    "parameterType": integer_parameter_type["id"],
                }
            ],
        },
    ]

    actions.register_plugin_file(
        client,
        plugin_id=registered_plugin["id"],
        filename=filename,
        description=description,
        contents=contents,
        function_tasks=tasks,
        artifact_tasks=None,
    )

    return registered_plugin["id"]


@pytest.fixture
@freeze_time("Apr 1st, 2025 11:00am", auto_tick_seconds=1)
def registered_swap_plugins(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    output = {}

    string_type_response = registered_plugin_parameter_types["string"]

    for plugin_name in swap_plugins:
        plugin_response = actions.register_plugin(
            client,
            name=plugin_name,
            description=f"{plugin_name} description",
            group_id=auth_account["groups"][0]["id"],
        ).get_json()

        plugin_tasks = swap_plugins[plugin_name]["tasks"]

        tasks = [
            {
                "name": t,
                "inputParams": [
                    {"name": arg, "parameterType": string_type_response["id"]}
                    for arg in plugin_tasks[t]
                ],
                "outputParams": [
                    {"name": "out", "parameterType": string_type_response["id"]}
                ],
            }
            for t in plugin_tasks
        ]

        plugin_filename = swap_plugins[plugin_name]["filename"]

        plugin_file_contents = ""

        plugin_file_response = actions.register_plugin_file(
            client,
            plugin_id=plugin_response["id"],
            description="The plugin file with tasks.",
            filename=plugin_filename,
            contents=plugin_file_contents,
            function_tasks=tasks,
        ).get_json()

        output[plugin_name] = plugin_response
    return output


@pytest.fixture
@freeze_time("Apr 1st, 2025 11:00am", auto_tick_seconds=1)
def registered_swap_entrypoints(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_swap_plugins: dict[str, Any],
    registered_queues: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    output = {}
    queue_ids = [queue["id"] for queue in list(registered_queues.values())]
    for fname in swap_entrypoints:
        entrypoint = swap_entrypoints[fname]

        with (Path(__file__).absolute().parent / "entrypoint_swaps" / fname).open(
            "r"
        ) as f:
            task_graph = f.read()

        parameters = [
            {"name": p, "defaultValue": "default", "parameterType": "string"}
            for p in entrypoint["params"]
        ]

        plugin_ids = [plugin["id"] for plugin in list(registered_swap_plugins.values())]

        response = actions.register_entrypoint(
            client,
            name=entrypoint["name"],
            description="A swap entrypoint.",
            group_id=auth_account["groups"][0]["id"],
            task_graph=task_graph,
            parameters=parameters,
            plugin_ids=plugin_ids,
            queue_ids=queue_ids,
        ).get_json()

        output[entrypoint["name"]] = response
    return output


@pytest.fixture
@freeze_time("Apr 1st, 2025 12:00pm", auto_tick_seconds=1)
def registered_swap_experiments(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_swap_entrypoints: dict[str, Any],
) -> dict[str, Any]:
    entrypoint_ids = [
        entrypoint["id"] for entrypoint in registered_swap_entrypoints.values()
    ]
    experiment1_response = actions.register_experiment(
        client,
        name="swap_experiment1",
        group_id=auth_account["default_group_id"],
        description="test description",
        entrypoint_ids=entrypoint_ids,
    ).get_json()
    return {
        "experiment1": experiment1_response,
    }


@pytest.fixture
@freeze_time("Apr 1st, 2025 9:00am", auto_tick_seconds=1)
def registered_swaps_validation_plugin(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    """Fixture for creating a plugin with tasks for swaps validation testing.

    Returns a dictionary containing:
    - plugin: The registered plugin
    - plugin_snapshot_id: The latest snapshot ID of the plugin
    - tasks: The task definitions
    """
    group_id = auth_account["default_group_id"]
    string_parameter_type = registered_plugin_parameter_types["string"]

    registered_plugin = actions.register_plugin(
        client,
        name="swaps_validation_plugin",
        description="Plugin for testing swaps validation.",
        group_id=group_id,
    ).get_json()

    filename = "tasks.py"
    description = "The task plugin file for swaps testing."
    contents = textwrap.dedent(
        """"from dioptra import pyplugs

        @pyplugs.register
        def task1(input_param: str) -> str:
            return f"task1 result: {input_param}"

        @pyplugs.register
        def task2(input_param: str) -> str:
            return f"task2 result: {input_param}"

        @pyplugs.register
        def task3(input_param: str) -> str:
            return f"task3 result: {input_param}"

        @pyplugs.register
        def task4(input_param: str) -> str:
            return f"task4 result: {input_param}"
        """
    )
    tasks = [
        {
            "name": "task1",
            "inputParams": [
                {
                    "name": "input_param",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "output",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
        {
            "name": "task2",
            "inputParams": [
                {
                    "name": "input_param",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "output",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
        {
            "name": "task3",
            "inputParams": [
                {
                    "name": "input_param",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "output",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
        {
            "name": "task4",
            "inputParams": [
                {
                    "name": "input_param",
                    "parameterType": string_parameter_type["id"],
                    "required": True,
                },
            ],
            "outputParams": [
                {
                    "name": "output",
                    "parameterType": string_parameter_type["id"],
                },
            ],
        },
    ]
    actions.register_plugin_file(
        client,
        plugin_id=registered_plugin["id"],
        filename=filename,
        description=description,
        contents=contents,
        function_tasks=tasks,
        artifact_tasks=None,
    )

    return {
        "plugin": registered_plugin,
        "plugin_id": registered_plugin["id"],
        "tasks": tasks,
        "string_parameter_type": string_parameter_type,
    }
