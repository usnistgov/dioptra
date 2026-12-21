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
"""Shared utilities for REST API unit tests.

This module contains shared functionality used across test suites for each of the REST
API endpoints.
"""

import datetime
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Container, Iterable, Iterator, Type

from flask import Flask, g
from flask.testing import FlaskClient
from sqlalchemy.orm import Session

import dioptra.restapi.db.models as models
import dioptra.restapi.db.repository.utils as utils
import dioptra.restapi.errors as errors
from dioptra.restapi.db.models import ResourceSnapshot


@dataclass(frozen=True)
class ResourceAuthorizationScenario:
    """Resource-neutral inputs for authenticated API authorization routines.

    Resource suites provide valid create/update payloads and seed their own
    resource type. Clients use independent real request-scoped ORM sessions.
    """

    app: Flask
    route: str
    ids: dict[str, int]
    client_for: Callable[[str], FlaskClient]
    create_payload: Callable[[int, str], dict[str, Any]]
    update_payload: dict[str, Any] | Callable[[int], dict[str, Any]]

    def update_for(self, group_id: int) -> dict[str, Any]:
        payload = self.update_payload
        return deepcopy(payload(group_id) if callable(payload) else payload)


class DraftAuthorizationContext:
    """Shared actors and database observations for draft authorization tests."""

    def __init__(
        self, client: FlaskClient, session: Session, member: models.User
    ) -> None:
        self.client = client
        self.session = session
        self.member = member

    @contextmanager
    def as_member(self) -> Iterator[None]:
        """Temporarily authenticate as another member of the creator's group."""
        with self.client.session_transaction() as session:
            original = dict(session)
            session.clear()
            session["_user_id"] = self.member.get_id()
            session["_fresh"] = True
        # db_session keeps an app context alive across requests, including the
        # Flask-Login user cache. Reload it from the changed session.
        g.pop("_login_user", None)
        try:
            yield
        finally:
            with self.client.session_transaction() as session:
                session.clear()
                session.update(original)
            g.pop("_login_user", None)

    def draft_state(self, draft_id: int) -> dict[str, Any]:
        """Capture persisted draft contents and resource snapshot pointers."""
        self.session.expire_all()
        draft = self.session.get(models.DraftResource, draft_id)
        assert draft is not None
        return {
            "payload": deepcopy(draft.payload),
            "creator": draft.user_id,
            "group": draft.group_id,
            "type": draft.resource_type,
            "counts": tuple(
                self.session.query(model).count()
                for model in (
                    models.Resource,
                    models.ResourceSnapshot,
                    models.DraftResource,
                )
            ),
            "snapshots": dict(
                self.session.query(
                    models.Resource.resource_id, models.Resource.latest_snapshot_id
                ).all()
            ),
        }


def is_iso_format(date_string: str) -> bool:
    try:
        datetime.datetime.fromisoformat(date_string)
        return True

    except ValueError:
        return False


def is_timeout_format(timeout_string: str) -> bool:
    try:
        parsed_timeout_string = timeout_string.split("h")
        assert len(parsed_timeout_string) == 2
        assert parsed_timeout_string[-1] == ""
        assert parsed_timeout_string[0].isnumeric()
        return True

    except ValueError:
        return False


def assert_user_ref_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    assert isinstance(response["user"]["id"], int)
    assert isinstance(response["user"]["username"], str)
    assert isinstance(response["user"]["url"], str)
    assert response["user"]["id"] == expected_contents["user_id"]


def assert_group_ref_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    assert isinstance(response["group"]["id"], int)
    assert isinstance(response["group"]["name"], str)
    assert isinstance(response["group"]["url"], str)
    assert response["group"]["id"] == expected_contents["group_id"]


def assert_tag_ref_contents_matches_expectations(response: dict[str, Any]) -> None:
    for tag in response["tags"]:
        assert isinstance(tag["id"], int)
        assert isinstance(tag["name"], str)
        assert isinstance(tag["url"], str)


def assert_base_resource_ref_contents_matches_expectations(
    resource_type: str,
    response: dict[str, Any],
    expected_contents: dict[str, Any],
) -> None:
    assert isinstance(response[resource_type]["id"], int)
    assert isinstance(response[resource_type]["snapshotId"], int)
    assert isinstance(response[resource_type]["url"], str)
    assert_group_ref_contents_matches_expectations(
        response=response[resource_type], expected_contents=expected_contents
    )


def assert_queue_ref_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    assert isinstance(response["queue"]["name"], str)
    assert_base_resource_ref_contents_matches_expectations(
        resource_type="queue", response=response, expected_contents=expected_contents
    )
    assert response["queue"]["id"] == expected_contents["queue_id"]


def assert_experiment_ref_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    assert isinstance(response["experiment"]["name"], str)
    assert_base_resource_ref_contents_matches_expectations(
        resource_type="experiment",
        response=response,
        expected_contents=expected_contents,
    )
    assert response["experiment"]["id"] == expected_contents["experiment_id"]


def assert_entrypoint_ref_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    assert isinstance(response["entrypoint"]["name"], str)
    assert_base_resource_ref_contents_matches_expectations(
        resource_type="entrypoint",
        response=response,
        expected_contents=expected_contents,
    )
    assert response["entrypoint"]["id"] == expected_contents["entrypoint_id"]


def expected_exception_for_combined_status(
    statuses: Container[utils.ExistenceResult] | Iterable[utils.ExistenceResult],
    policy: utils.DeletionPolicy,
) -> Type[errors.DioptraError] | None:
    """
    Compute what the expected exception would be for an existence check, given
    a set of statuses (ExistenceResult enum values) and a DeletionPolicy value.
    This needs to be kept sync'd with the utils code which actually raises the
    exceptions.  If no exception would be thrown, None is returned.

    Args:
        statuses: A container/iterable of ExistenceResult enum values
        policy: A DeletionPolicy enum value

    Returns:
        None or one of the exception classes EntityDoesNotExistError,
        EntityDeletedError, EntityExistsError.
    """

    if utils.ExistenceResult.DOES_NOT_EXIST in statuses:
        exc = errors.EntityDoesNotExistError
    elif (
        policy is utils.DeletionPolicy.NOT_DELETED
        and utils.ExistenceResult.DELETED in statuses
    ):
        exc = errors.EntityDeletedError
    elif (
        policy is utils.DeletionPolicy.DELETED
        and utils.ExistenceResult.EXISTS in statuses
    ):
        exc = errors.EntityExistsError
    else:
        exc = None

    return exc


def expected_exception_for_not_exists(
    status: utils.ExistenceResult,
    policy: utils.DeletionPolicy,
) -> Type[errors.DioptraError] | None:
    """
    Compute what the expected exception would be for a non-existence check,
    given a status (ExistenceResult enum value) and a DeletionPolicy
    value.  This needs to be kept sync'd with the utils code which actually
    raises the exceptions.  If no exception would be thrown, None is returned.

    Args:
        status: An ExistenceResult enum value
        policy: A DeletionPolicy enum value

    Returns:
        None or one of the exception classes EntityDoesNotExistError,
        EntityDeletedError, EntityExistsError.
    """

    exc = None
    if policy is utils.DeletionPolicy.NOT_DELETED:
        if status is utils.ExistenceResult.EXISTS:
            exc = errors.EntityExistsError

    elif policy is utils.DeletionPolicy.DELETED:
        if status is utils.ExistenceResult.DELETED:
            exc = errors.EntityDeletedError

    else:  # policy is DeletionPolicy.ANY
        if status is utils.ExistenceResult.EXISTS:
            exc = errors.EntityExistsError
        elif status is utils.ExistenceResult.DELETED:
            exc = errors.EntityDeletedError

    return exc


def find_expected_snaps_for_deletion_policy(
    snaps: Iterable[ResourceSnapshot], deletion_policy: utils.DeletionPolicy
) -> list[ResourceSnapshot]:
    """
    This function determines which snaps match up with a given deletion policy,
    which can determine the expected result of a unit test.  Snaps of
    non-existent resources (those with null IDs) are always filtered out.
    """

    if deletion_policy is utils.DeletionPolicy.NOT_DELETED:
        expected_snaps = [
            snap
            for snap in snaps
            if snap.resource.resource_id is not None and not snap.resource.is_deleted
        ]

    elif deletion_policy is utils.DeletionPolicy.DELETED:
        expected_snaps = [
            snap
            for snap in snaps
            if snap.resource.resource_id is not None and snap.resource.is_deleted
        ]

    else:  # DeletionPolicy.ANY
        expected_snaps = [
            snap for snap in snaps if snap.resource.resource_id is not None
        ]

    return expected_snaps
