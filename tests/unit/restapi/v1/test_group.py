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
"""Test suite for group operations.

This module contains a set of tests that validate the CRUD operations and additional
functionalities for the group entity. The tests ensure that the groups can be
registered, queried, and renamed as expected through the REST API.
"""

from http import HTTPStatus
from typing import Any

import pytest
from flask.testing import FlaskClient
from freezegun import freeze_time
from werkzeug.test import TestResponse

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.restapi.routes import V1_GROUPS_ROUTE, V1_ROOT

from ..lib import actions, helpers
from ..test_utils import assert_retrieving_resource_works

# -- Actions ---------------------------------------------------------------------------


def test_group_authorization_and_bootstrap(queue_authorization_scenario):
    scenario = queue_authorization_scenario
    outsider = scenario.client_for("outsider")
    path = f"/api/v1/groups/{scenario.ids['private']}"
    assert outsider.get(path).status_code == HTTPStatus.NOT_FOUND
    response = outsider.get("/api/v1/groups/")
    assert response.status_code == HTTPStatus.OK, response.json
    assert scenario.ids["private"] not in {
        group["id"] for group in response.json["data"]
    }
    reader = scenario.client_for("reader")
    assert reader.get(path).status_code == HTTPStatus.OK
    assert reader.put(path, json={"name": "denied"}).status_code == HTTPStatus.FORBIDDEN
    assert reader.delete(path).status_code == HTTPStatus.FORBIDDEN
    owner = scenario.client_for("owner")
    response = owner.post("/api/v1/groups/", json={"name": "new-group"})
    assert response.status_code == HTTPStatus.OK, response.json
    path = f"/api/v1/groups/{response.json['id']}"
    # Public resource writes do not grant group-management authority.
    assert (
        outsider.put(path, json={"name": "denied"}).status_code == HTTPStatus.FORBIDDEN
    )
    assert outsider.delete(path).status_code == HTTPStatus.FORBIDDEN
    assert owner.put(path, json={"name": "renamed"}).status_code == HTTPStatus.OK
    response = owner.delete(path)
    assert response.status_code == HTTPStatus.OK, response.json


def modify_group(
    client: FlaskClient,
    group_id: int,
    new_name: str,
) -> TestResponse:
    """Rename a group using the API.

    Args:
        client: The Flask test client.
        group_id: The id of the group to rename.
        new_name: The new name to assign to the group.

    Returns:
        The response from the API.
    """
    payload: dict[str, Any] = {"name": new_name}

    return client.put(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group_id}",
        json=payload,
        follow_redirects=True,
    )


# -- Assertions ------------------------------------------------------------------------


def assert_group_response_contents_matches_expectations(
    response: dict[str, Any], expected_contents: dict[str, Any]
) -> None:
    """Assert that group response contents is valid.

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
        "name",
        "public",
        "deleted",
        "user",
        "members",
        "createdOn",
        "lastModifiedOn",
    }
    assert set(response.keys()) == expected_keys

    # Validate the non-Ref fields
    assert isinstance(response["id"], int)
    assert isinstance(response["name"], str)
    assert isinstance(response["public"], bool)
    assert isinstance(response["deleted"], bool)
    assert isinstance(response["createdOn"], str)
    assert isinstance(response["lastModifiedOn"], str)

    assert response["name"] == expected_contents["name"]
    if "public" in expected_contents:
        assert response["public"] == expected_contents["public"]

    assert helpers.is_iso_format(response["createdOn"])
    assert helpers.is_iso_format(response["lastModifiedOn"])

    # Validate the UserRef structure
    assert isinstance(response["user"]["id"], int)
    assert isinstance(response["user"]["username"], str)
    assert isinstance(response["user"]["url"], str)
    assert response["user"]["id"] == expected_contents["user_id"]

    # Validate the that each member is a GroupMember
    for member in response["members"]:
        # Validate the UserRef structure for member
        assert isinstance(member["user"]["id"], int)
        assert isinstance(member["user"]["username"], str)
        assert isinstance(member["user"]["url"], str)

        # Validate the GroupRef structure for member
        assert isinstance(member["group"]["id"], int)
        assert isinstance(member["group"]["name"], str)
        assert isinstance(member["group"]["user"]["id"], int)
        assert isinstance(member["group"]["user"]["username"], str)
        assert isinstance(member["group"]["user"]["url"], str)

        # Validate permissions
        assert isinstance(member["permissions"]["owner"], bool)
        assert isinstance(member["permissions"]["admin"], bool)
        assert isinstance(member["permissions"]["read"], bool)
        assert isinstance(member["permissions"]["write"], bool)
        assert isinstance(member["permissions"]["shareRead"], bool)
        assert isinstance(member["permissions"]["shareWrite"], bool)


def assert_retrieving_group_by_id_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    group_id: int,
    expected: dict[str, Any],
) -> None:
    """Assert that retrieving a group by id works.

    Args:
        client: The Flask test client.
        group_id: The id of the group to retrieve.
        expected: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    response = dioptra_client.groups.get_by_id(group_id)
    assert response.status_code == HTTPStatus.OK and response.json() == expected


def assert_retrieving_groups_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    expected: list[dict[str, Any]],
    search: str | None = None,
    paging_info: dict[str, Any] | None = None,
) -> None:
    """Assert that retrieving all groups works.

    Args:
        client: The Flask test client.
        expected: The expected response from the API.
        search: The search string used in query parameters.
        paging_info: The paging information used in query parameters.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """

    assert_retrieving_resource_works(
        dioptra_client=dioptra_client.groups,
        expected=expected,
        search=search,
        paging_info=paging_info,
    )


def assert_registering_existing_group_name_fails(
    client: FlaskClient, name: str
) -> None:
    """Assert that registering a group with an existing name fails.

    Args:
        client: The Flask test client.
        name: The name to assign to the new group.

    Raises:
        AssertionError: If the response status code is not 409.
    """
    response = actions.register_group(client, name=name)
    assert response.status_code == HTTPStatus.CONFLICT


def assert_group_name_matches_expected_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    group_id: int,
    expected_name: str,
) -> None:
    """Assert that the name of a group matches the expected name.

    Args:
        client: The Flask test client.
        group_id: The id of the group to retrieve.
        expected_name: The expected name of the group.

    Raises:
        AssertionError: If the response status code is not 200 or if the name of the
            group does not match the expected name.
    """
    response = dioptra_client.groups.get_by_id(group_id)
    assert (
        response.status_code == HTTPStatus.OK
        and response.json()["name"] == expected_name
    )


def assert_cannot_rename_group_with_existing_name(
    client: FlaskClient,
    group_id: int,
    existing_name: str,
) -> None:
    """Assert that renaming a group with an existing name fails.

    Args:
        client: The Flask test client.
        group_id: The id of the group to rename.
        name: The name of an existing group.

    Raises:
        AssertionError: If the response status code is not 409.
    """
    response = modify_group(
        client=client,
        group_id=group_id,
        new_name=existing_name,
    )
    assert response.status_code == HTTPStatus.CONFLICT


def assert_creator_has_full_permissions(response: dict[str, Any], user_id: int) -> None:
    member = next((m for m in response["members"] if m["user"]["id"] == user_id), None)
    assert member is not None
    assert member["permissions"]["read"] is True
    assert member["permissions"]["write"] is True
    assert member["permissions"]["shareRead"] is True
    assert member["permissions"]["shareWrite"] is True
    assert member["permissions"]["owner"] is True
    assert member["permissions"]["admin"] is True


# -- Tests -----------------------------------------------------------------------------


def test_create_group(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
) -> None:
    """Test that groups can be correctly registered and retrieved using the API.

    Given an authenticated user, this test validates the following sequence of actions:

    - The user registers a group named "new_group".
    - The response is valid matches the expected values given the registration request.
    - The user is able to retrieve information about the group using the group id.

    Notes:
        The group id is generated in the backend during the POST and is returned in the
        response.
    """
    name = "new_group"
    user_id = auth_account["id"]
    group_expected = actions.register_group(client, name=name).get_json()
    assert_group_response_contents_matches_expectations(
        response=group_expected,
        expected_contents={
            "name": name,
            "user_id": user_id,
            "public": True,
        },
    )
    assert_creator_has_full_permissions(group_expected, user_id)
    assert_retrieving_group_by_id_works(
        dioptra_client, group_id=group_expected["id"], expected=group_expected
    )


def test_group_get_all(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_groups: dict[str, Any],
) -> None:
    """Test that all users can be retrieved.

    Given an authenticated user and registered groups, this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all registered groups.
    - The returned list of groups matches the full list of registered groups.
    """
    group_expected_list = list(registered_groups.values())
    assert_retrieving_groups_works(dioptra_client, expected=group_expected_list)


@pytest.mark.parametrize(
    "search,expected_group_names",
    [
        ("name:user1", ["user1"]),
        ("user", ["user1", "user2"]),
        ("user*", ["user1", "user2"]),
        ("name:user", []),
    ],
)
def test_group_search_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_groups: dict[str, Any],
    search: str,
    expected_group_names: list[str],
) -> None:
    """Test that groups can be queried with a search term.

    Given an authenticated user and registered groups, this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all registered groups with a name
      that match the wildcard '*'.
    - The returned list of groups matches the expected matches from the query.
    """
    group_expected_list = [registered_groups[name] for name in expected_group_names]
    assert_retrieving_groups_works(
        dioptra_client,
        expected=group_expected_list,
        search=search,
    )


def test_cannot_register_existing_group_name(
    client: FlaskClient,
    auth_account: dict[str, Any],
) -> None:
    """Test that registering a group with an existing name fails.

    Given an authenticated user and registered groups, this test validates the following
    sequence of actions:

    - The user attempts to register a second group with the same name.
    - The request fails with an appropriate error message and response code.
    """
    existing_group = actions.register_group(client, name="group_for_dupe").get_json()
    assert_registering_existing_group_name_fails(client, name=existing_group["name"])


def test_rename_group(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
) -> None:
    """Test that a group can be renamed.

    Given an authenticated user and registered groups, this test validates the following
    sequence of actions:

    - The user issues a request to change the name of a group.
    - The user retrieves information about the same group and it reflects the name
      change.
    - The user issues a request to change the name of a group to an existing group's
      name.
    - The request fails with an appropriate error message and response code.
    """
    updated_group_name = "updated_name"
    group_to_rename = actions.register_group(client, name="rename_group_1").get_json()
    existing_group = actions.register_group(client, name="rename_group_2").get_json()

    modify_group(client, group_id=group_to_rename["id"], new_name=updated_group_name)
    assert_group_name_matches_expected_name(
        dioptra_client, group_id=group_to_rename["id"], expected_name=updated_group_name
    )
    assert_cannot_rename_group_with_existing_name(
        client,
        group_id=group_to_rename["id"],
        existing_name=existing_group["name"],
    )


@freeze_time("Apr 1st, 2025 6:00am", auto_tick_seconds=1)
def test_cannot_rename_group_owned_by_another_user(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
) -> None:
    group = actions.register_group(client, name="owner_only_rename").get_json()
    other_user = registered_users["user2"]
    login_response = actions.login(
        client, other_user["username"], other_user["password"]
    )
    assert login_response.status_code == HTTPStatus.OK

    response = modify_group(client, group["id"], "unauthorized_name")

    assert response.status_code == HTTPStatus.FORBIDDEN
    get_response = client.get(f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group['id']}")
    assert get_response.status_code == HTTPStatus.OK
    assert get_response.get_json()["name"] == group["name"]


@freeze_time("Apr 1st, 2025 6:00am", auto_tick_seconds=1)
def test_cannot_delete_group_owned_by_another_user(
    client: FlaskClient,
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
) -> None:
    group = actions.register_group(client, name="owner_only_delete").get_json()
    other_user = registered_users["user2"]
    login_response = actions.login(
        client, other_user["username"], other_user["password"]
    )
    assert login_response.status_code == HTTPStatus.OK

    response = client.delete(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group['id']}", follow_redirects=True
    )

    assert response.status_code == HTTPStatus.FORBIDDEN
    get_response = client.get(f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group['id']}")
    assert get_response.status_code == HTTPStatus.OK
    assert get_response.get_json()["deleted"] is False


def test_group_id_one_is_not_immutable(
    client: FlaskClient,
    auth_account: dict[str, Any],
) -> None:
    response = modify_group(
        client,
        group_id=auth_account["default_group_id"],
        new_name="renamed_personal_group",
    )
    assert response.status_code == HTTPStatus.OK


def test_group_show_deleted(
    client: FlaskClient,
    auth_account: dict[str, Any],
) -> None:
    """Test that deleted groups only appear when show_deleted is passed."""
    actions.register_group(client, name="show_deleted_group1")
    actions.register_group(client, name="show_deleted_group2")
    group3 = actions.register_group(client, name="show_deleted_group3").get_json()
    all_group_ids = {
        group["id"]
        for group in client.get(f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/").get_json()["data"]
    }
    expected_without = all_group_ids - {group3["id"]}
    expected_with = all_group_ids

    delete_response = client.delete(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group3['id']}",
        follow_redirects=True,
    )
    assert delete_response.status_code == HTTPStatus.OK

    response_no_show_deleted = client.get(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/",
        follow_redirects=True,
    )
    assert response_no_show_deleted.status_code == HTTPStatus.OK
    ids_no_show_deleted = {
        item["id"] for item in response_no_show_deleted.get_json()["data"]
    }
    assert ids_no_show_deleted == expected_without

    response_with_show_deleted = client.get(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/?showDeleted=true",
        follow_redirects=True,
    )
    assert response_with_show_deleted.status_code == HTTPStatus.OK
    ids_with_show_deleted = {
        item["id"] for item in response_with_show_deleted.get_json()["data"]
    }
    assert ids_with_show_deleted == expected_with


def test_cannot_delete_last_owned_group(
    client: FlaskClient,
    auth_account: dict[str, Any],
) -> None:
    response = client.delete(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{auth_account['default_group_id']}",
        follow_redirects=True,
    )
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.get_json()["error"] == "UserNeedsAnOwnedGroupError"


@pytest.mark.parametrize("public", [False, True])
def test_create_group_with_visibility(
    client: FlaskClient,
    auth_account: dict[str, Any],
    public: bool,
) -> None:
    response = client.post(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/",
        json={"name": "visibility_group", "public": public},
        follow_redirects=True,
    )
    assert response.status_code == HTTPStatus.OK
    group = response.get_json()
    assert group["public"] is public
    assert_creator_has_full_permissions(group, auth_account["id"])

    retrieved = client.get(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{group['id']}",
        follow_redirects=True,
    )
    assert retrieved.status_code == HTTPStatus.OK
    assert retrieved.get_json()["public"] is public
