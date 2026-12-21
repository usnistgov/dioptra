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
"""Test suite for user operations.

This module contains a set of tests that validate the CRUD operations and additional
functionalities for the user entity. The tests ensure that the users can be registered,
modified, and deleted as expected through the REST API.
"""

import datetime
from http import HTTPStatus
from typing import Any

import pytest
from flask.testing import FlaskClient
from freezegun import freeze_time
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DBSession

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.restapi.db import models
from dioptra.restapi.db.models import User
from dioptra.restapi.db.repository.types import TypeRepository
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.routes import (
    V1_AUTH_ROUTE,
    V1_GROUPS_ROUTE,
    V1_ROOT,
    V1_USERS_ROUTE,
)

from ..lib import actions, helpers
from ..test_utils import assert_retrieving_resource_works


def test_registration_builtin_failure_rolls_back_account(
    anonymous_client, monkeypatch, db_session
):
    create_all = TypeRepository.create_builtins
    account_models = (
        models.User,
        models.Group,
        models.GroupMember,
        models.GroupManager,
        models.Resource,
        models.ResourceSnapshot,
        models.PluginTaskParameterType,
        models.ResourceLock,
    )
    before = {
        model: db_session.scalar(select(func.count()).select_from(model))
        for model in account_models
    }

    def fail_after_builtins(self, *args, **kwargs):
        create_all(self, *args, **kwargs)
        self.session.flush()
        raise RuntimeError("builtins failed")

    monkeypatch.setattr(TypeRepository, "create_builtins", fail_after_builtins)
    with pytest.raises(RuntimeError, match="builtins failed"):
        anonymous_client.post(
            "/api/v1/users/",
            json={
                "username": "failed_bootstrap",
                "password": "password",
                "confirmPassword": "password",
            },
        )
    assert (
        db_session.scalar(select(User).where(User.username == "failed_bootstrap"))
        is None
    )
    assert (
        db_session.scalar(
            select(models.Group).where(models.Group.name == "failed_bootstrap")
        )
        is None
    )
    for model, count in before.items():
        assert db_session.scalar(select(func.count()).select_from(model)) == count


# -- Assertions ----------------------------------------------------------------


def assert_user_response_contents_matches_expectations(
    response: dict[str, Any],
    expected_contents: dict[str, Any],
    current_user: bool = False,
) -> None:
    """Assert that user response contents is valid.

    Args:
        response: The actual response from the API.
        expected_contents: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response or if the response contents is not
            valid.
    """

    expected_keys = {
        "username",
        "id",
    }
    if current_user:
        expected_keys.update(
            {
                "groups",
                "createdOn",
                "lastModifiedOn",
                "lastLoginOn",
                "passwordExpiresOn",
            }
        )
    assert set(response.keys()) == expected_keys

    # Validate non-Ref fields
    assert isinstance(response["username"], str)
    assert isinstance(response["id"], int)

    assert response["username"] == expected_contents["username"]

    if current_user:
        assert isinstance(response["createdOn"], str)
        assert isinstance(response["lastModifiedOn"], str)
        assert isinstance(response["lastLoginOn"], (str, type(None)))
        assert isinstance(response["passwordExpiresOn"], str)

        assert helpers.is_iso_format(response["createdOn"])
        assert helpers.is_iso_format(response["lastModifiedOn"])
        if response["lastLoginOn"] is not None:
            assert helpers.is_iso_format(response["lastLoginOn"])
        assert helpers.is_iso_format(response["passwordExpiresOn"])

        # Validate the GroupRef structure
        assert isinstance(response["groups"][0]["id"], int)
        assert isinstance(response["groups"][0]["name"], str)
        assert isinstance(response["groups"][0]["user"]["id"], int)
        assert isinstance(response["groups"][0]["user"]["username"], str)
        assert isinstance(response["groups"][0]["user"]["url"], str)
        assert isinstance(response["groups"][0]["url"], str)


def assert_retrieving_user_by_id_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    user_id: int,
    expected: dict[str, Any],
) -> None:
    """Assert that retrieving a user by id works.

    Args:
        dioptra_client: The Dioptra client.
        user_id: The id of the user to retrieve.
        expected: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    response = dioptra_client.users.get_by_id(user_id)
    assert response.status_code == HTTPStatus.OK and response.json() == expected


def assert_retrieving_current_user_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    expected: dict[str, Any],
) -> None:
    """Assert that retrieving the current user works.

    Args:
        dioptra_client: The Dioptra client.
        expected: The expected response from the API.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    response = dioptra_client.users.get_current()
    to_ignore = ["lastLoginOn", "lastModifiedOn"]
    response_info_filtered = {
        k: v for k, v in response.json().items() if k not in to_ignore
    }
    expected_filtered = {k: v for k, v in expected.items() if k not in to_ignore}
    assert (
        response.status_code == HTTPStatus.OK
        and response_info_filtered == expected_filtered
    )


def assert_retrieving_users_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    expected: list[dict[str, Any]],
    search: str | None = None,
    paging_info: dict[str, int] | None = None,
) -> None:
    """Assert that retrieving all users works.

    Args:
        dioptra_client: The Dioptra client.
        expected: The expected response from the API.
        search: The search string used in query parameters.
        paging_info: The paging information used in query parameters.

    Raises:
        AssertionError: If the response status code is not 200 or if the API response
            does not match the expected response.
    """
    assert_retrieving_resource_works(
        dioptra_client=dioptra_client.users,
        expected=expected,
        search=search,
        paging_info=paging_info,
    )


def assert_registering_existing_username_fails(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    existing_username: str,
) -> None:
    """Assert that registering a user with an existing username fails.

    Args:
        dioptra_client: The Dioptra client.
        username: The username to assign to the new user.

    Raises:
        AssertionError: If the response status code is not 409.
    """
    password = "supersecurepassword"
    response = dioptra_client.users.create(
        username=existing_username, password=password
    )
    assert response.status_code == HTTPStatus.CONFLICT
    body = response.json()
    assert body["error"] == "EntityExistsError"
    assert "existing_id" not in body["detail"]
    assert body["detail"]["entity_attributes"] == {"username": existing_username}


def assert_user_username_matches_expected_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    user_id: int,
    expected_name: str,
) -> None:
    """Assert that the name of a user matches the expected name.

    Args:
        dioptra_client: The Dioptra client.
        user_id: The id of the user to retrieve.
        expected_name: The expected name of the user.

    Raises:
        AssertionError: If the response status code is not 200 or if the name of the
            user does not match the expected name.
    """
    response = dioptra_client.users.get_by_id(user_id)
    assert (
        response.status_code == HTTPStatus.OK
        and response.json()["name"] == expected_name
    )


def assert_current_user_username_matches_expected_name(
    dioptra_client: DioptraClient[DioptraResponseProtocol], expected_name: str
) -> None:
    """Assert that the name of the current user matches the expected name.

    Args:
        dioptra_client: The Dioptra client.
        expected_name: The expected name of the user.

    Raises:
        AssertionError: If the response status code is not 200 or if the name of the
            user does not match the expected name.
    """
    response = dioptra_client.users.get_current()
    assert (
        response.status_code == HTTPStatus.OK
        and response.json()["name"] == expected_name
    )


def assert_user_is_not_found(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    user_id: int,
) -> None:
    """Assert that a user is not found.

    Args:
        dioptra_client: The Dioptra client.
        user_id: The id of the user to retrieve.

    Raises:
        AssertionError: If the response status code is not 404.
    """
    response = dioptra_client.users.get_by_id(user_id)
    assert response.status_code == HTTPStatus.NOT_FOUND


def assert_login_works(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    username: str,
    password: str,
):
    """Assert that logging in using a username and password works.

    Args:
        dioptra_client: The Dioptra client.
        username: The username of the user to be logged in.
        password: The password of the user to be logged in.

    Raises:
        AssertionError: If the response status code is not 200.
    """
    assert dioptra_client.auth.login(username, password).status_code == HTTPStatus.OK


def assert_user_does_not_exist(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    username: str,
    password: str,
):
    """Assert that the user does not exist.

    Args:
        dioptra_client: The Dioptra client.
        username: The username of the user to be logged in.
        password: The password of the user to be logged in.

    Raises:
        AssertionError: If the response status code is not 404.
    """
    response = dioptra_client.auth.login(username, password)
    assert response.status_code == HTTPStatus.UNAUTHORIZED


def assert_login_is_unauthorized(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    username: str,
    password: str,
):
    """Assert that logging in using a username and password is unauthorized.

    Args:
        dioptra_client: The Dioptra client.
        username: The username of the user to be logged in.
        password: The password of the user to be logged in.

    Raises:
        AssertionError: If the response status code is not 401.
    """
    response = dioptra_client.auth.login(username, password)
    assert response.status_code == HTTPStatus.UNAUTHORIZED


def assert_new_password_cannot_be_existing(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    password: str,
    user_id: str | None = None,
):
    """Assert that changing a user (current or otherwise) password to the
    existing password fails.

    Args:
        client (FlaskClient): The Flask test client.
        password (str): The existing password of the user.
        user_id (str, optional): The user id. If this is not passed,
        we assume we are the current user. Defaults to None.

    Raises:
        AssertionError: If the response status code is not 403.
    """
    # Means we are the current user.
    if user_id is None:
        response = dioptra_client.users.change_current_user_password(password, password)
        assert response.status_code == HTTPStatus.FORBIDDEN
    else:
        response = dioptra_client.users.change_password_by_id(
            user_id, password, password
        )
        assert response.status_code == HTTPStatus.FORBIDDEN


# -- Tests -------------------------------------------------------------


def test_create_user(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    db_session: DBSession,
) -> None:
    """Test that we can create a user and its response is expected.

    This test validates the following sequence of actions:

    - Register a new user using the username and password.
    - Assert that the response matches what we expect to see, i.e. CurrentUser
    schema information.
    - Login with the user that we just created.
    - Assert that retrieving the current user works.
    - Finally, assert that we can retrieve the current user by ID and it matches
    our expectations.
    """
    username = "user"
    password = "supersecurepassword"

    # Posting a user returns CurrentUserSchema.
    user_response = dioptra_client.users.create(username, password).json()
    assert "id" in user_response, user_response
    assert_user_response_contents_matches_expectations(
        response=user_response,
        expected_contents={
            "username": username,
        },
        current_user=True,
    )

    personal_group = user_response["groups"][0]
    assert personal_group["name"] == username
    assert personal_group["user"]["id"] == user_response["id"]
    assert personal_group["user"]["username"] == username
    assert client.get("/api/v1/users/current").status_code == HTTPStatus.UNAUTHORIZED
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(models.PluginTaskParameterType)
            .join(models.Resource)
            .where(models.Resource.group_id == personal_group["id"])
        )
        > 0
    )

    dioptra_client.auth.login(username, password)
    assert_retrieving_current_user_works(dioptra_client, expected=user_response)

    group_response = client.get(
        f"/{V1_ROOT}/{V1_GROUPS_ROUTE}/{personal_group['id']}"
    ).get_json()
    assert group_response["public"] is True
    assert group_response["user"]["id"] == user_response["id"]
    assert len(group_response["members"]) == 1
    creator_permissions = group_response["members"][0]["permissions"]
    assert creator_permissions == {
        "read": True,
        "write": True,
        "shareRead": True,
        "shareWrite": True,
        "owner": True,
        "admin": True,
    }

    # Getting a user by id returns UserSchema.
    user_expected = {k: v for k, v in user_response.items() if k in ["username", "id"]}
    assert_retrieving_user_by_id_works(
        dioptra_client, user_expected["id"], user_expected
    )


def test_existing_email_is_preserved_and_not_exposed(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    db_session: DBSession,
) -> None:
    user = db_session.get(User, auth_account["id"])
    user.email_address = "legacy@example.org"
    db_session.commit()

    response = dioptra_client.users.get_current()
    assert response.status_code == HTTPStatus.OK
    assert "email" not in response.json()
    assert "email" not in dioptra_client.users.get_current().json()
    assert "email" not in dioptra_client.users.get_by_id(user.user_id).json()
    assert all(
        "email" not in entry for entry in dioptra_client.users.get().json()["data"]
    )
    db_session.refresh(user)
    assert user.email_address == "legacy@example.org"


def test_email_is_not_an_account_input(
    client: FlaskClient,
) -> None:
    payload = {
        "username": "new_name",
        "email": "removed@example.org",
        "password": "password",
        "confirmPassword": "password",
    }

    response = client.post("/api/v1/users/", json=payload)

    assert response.status_code == HTTPStatus.BAD_REQUEST


def test_email_is_not_searchable(
    dioptra_client: DioptraClient[DioptraResponseProtocol], auth_account: dict[str, Any]
) -> None:
    response = dioptra_client.users.get(search="email:legacy*")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_user_get_all(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
) -> None:
    """Test that all users can be retrieved.

    Given an authenticated user and registered users, this test validates the following
    sequence of actions:

    - Three users are registered, "user1", "user2", "user3".
    - The user is able to retrieve a list of all registered users.
    - The returned list of users matches the full list of registered users.
    """
    user_expected_list = [
        {"username": user["username"], "id": user["id"]}
        for user in list(registered_users.values())
    ]
    assert_retrieving_users_works(dioptra_client, expected=user_expected_list)


@freeze_time("Apr 1st, 2025 6:00am", auto_tick_seconds=1)
def test_current_user_includes_other_users_public_groups(
    authenticated_client: FlaskClient,
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
) -> None:
    client = authenticated_client
    user2 = registered_users["user2"]
    login_response = actions.login(client, user2["username"], user2["password"])
    assert login_response.status_code == HTTPStatus.OK

    created_group = actions.register_group(client, name="user2_public_group")
    assert created_group.status_code == HTTPStatus.OK
    created_group_id = created_group.get_json()["id"]

    login_response = actions.login(
        client, auth_account["username"], auth_account["password"]
    )
    assert login_response.status_code == HTTPStatus.OK

    current_user_response = client.get(f"/{V1_ROOT}/{V1_USERS_ROUTE}/current")
    assert current_user_response.status_code == HTTPStatus.OK

    current_user_groups = current_user_response.get_json()["groups"]
    group_ids = {group["id"] for group in current_user_groups}
    assert created_group_id in group_ids
    created_group_ref = next(
        group for group in current_user_groups if group["id"] == created_group_id
    )
    assert created_group_ref["user"]["id"] == user2["id"]
    assert created_group_ref["user"]["username"] == user2["username"]


def test_user_search_query(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
) -> None:
    """Test that users can be found using a search query.

    Given an authenticated user and registered users, this test validates the following
    sequence of actions:

    - The user is able to retrieve a list of all users that match the query.
    - The returned list of users matches the expected matches from the query.
    """
    user_expected_list = [
        {"username": user["username"], "id": user["id"]}
        for user in list(registered_users.values())[:2]
    ]
    assert_retrieving_users_works(
        dioptra_client, expected=user_expected_list, search="username:*user*"
    )
    assert_retrieving_users_works(
        dioptra_client, expected=user_expected_list, search="username:'*user*'"
    )
    assert_retrieving_users_works(
        dioptra_client, expected=user_expected_list, search='username:"user?"'
    )
    assert_retrieving_users_works(
        dioptra_client, expected=[], search=r"username:\*user*"
    )


def test_cannot_register_existing_username(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_users: dict[str, Any],
) -> None:
    """Test that duplicate registration fails without exposing the account ID.

    Given an unauthenticated client and registered users, this test validates the following
    sequence of actions:

    - One user is registered, "user1".
    - A new user is registered with the same username as user1.
    - The request fails with an appropriate error message and response code.
    """
    existing_user = registered_users["user1"]
    assert_registering_existing_username_fails(
        dioptra_client,
        existing_username=existing_user["username"],
    )


@pytest.mark.parametrize("new_username", ["new_name", "user2"])
def test_current_user_cannot_be_renamed(
    client: FlaskClient,
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    new_username: str,
) -> None:
    """Reject renaming to either an unused or an existing username."""
    original = dioptra_client.users.get_current().json()

    response = client.put("/api/v1/users/current", json={"username": new_username})

    assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED
    current = dioptra_client.users.get_current()
    assert current.status_code == HTTPStatus.OK
    assert current.json() == original
    user = dioptra_client.users.get_by_id(auth_account["id"])
    assert user.json()["username"] == auth_account["username"]
    assert_registering_existing_username_fails(
        dioptra_client, existing_username=auth_account["username"]
    )


@freeze_time("Apr 1st, 2025 6:00am", auto_tick_seconds=1)
def test_deleted_username_cannot_be_reused(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
) -> None:
    """Deleting an account keeps its username reserved."""
    response = dioptra_client.users.delete_current_user(auth_account["password"])
    assert response.status_code == HTTPStatus.OK

    assert_registering_existing_username_fails(
        dioptra_client, existing_username=auth_account["username"]
    )


def test_user_authorization_failure(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    registered_users: dict[str, Any],
) -> None:
    """Test that a user providing an incorrect password cannot log in.

    Given an authenticated user, this test validates the following sequence of actions:

    - The current attempts to login with an incorrect password.
    - The user cannot log in.
    """
    username = registered_users["user2"]["username"]
    password = registered_users["user2"]["password"] + "incorrect"
    assert_login_is_unauthorized(dioptra_client, username=username, password=password)


def test_login_failures_have_identical_responses(
    client: FlaskClient,
    db_session: DBSession,
    registered_users: dict[str, Any],
    actor_session,
) -> None:
    """Invalid credentials must not disclose account existence or password expiry."""
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    for name, account in registered_users.items():
        user = db_session.get(User, account["id"])
        assert user is not None
        user.password_expire_on = now + datetime.timedelta(
            days=-1 if name == "user2" else 1
        )
    db_session.commit()
    with actor_session(registered_users["user3"]["id"]) as session:
        user = session.get(User, registered_users["user3"]["id"])
        UnitOfWork().user_repo.delete(user)
        session.commit()

    active_user = registered_users["user1"]
    expired_user = registered_users["user2"]
    deleted_user = registered_users["user3"]
    credentials = {
        "unknown user": ("unknown-login-user", "incorrect-password"),
        "incorrect password": (
            active_user["username"],
            active_user["password"] + "incorrect",
        ),
        "expired password": (expired_user["username"], expired_user["password"]),
        "deleted user": (deleted_user["username"], deleted_user["password"]),
    }
    expected_body = {
        "error": "UserAuthenticationError",
        "message": "Unauthorized - Invalid username or password.",
        "detail": {},
        "originating_path": f"/{V1_ROOT}/{V1_AUTH_ROUTE}/login?",
    }

    for case, (username, password) in credentials.items():
        response = actions.login(client, username=username, password=password)
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case
        assert response.get_json() == expected_body, case


def test_delete_current_user(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
) -> None:
    """Test that deleting the current user works.

    Given an authenticated user, this test validates the following sequence of actions:

    - The current user deletes itself using its password.
    - The user can no longer log in.
    """
    username = auth_account["username"]
    password = auth_account["password"]
    response = dioptra_client.users.delete_current_user(password)
    assert response.status_code == HTTPStatus.OK, response.json()
    assert_user_does_not_exist(dioptra_client, username=username, password=password)


def test_change_current_user_password(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
):
    """Test that changing the current user password works.

    Given an authenticated user, this test validates the following sequence of actions:

    - The current user changes its password, and it does not fail.
    - The current user is able to login with the new password.
    """
    username = auth_account["username"]
    old_password = auth_account["password"]
    new_password = "new_password"
    dioptra_client.users.change_current_user_password(old_password, new_password)
    assert_login_works(dioptra_client, username=username, password=new_password)


def test_change_user_password(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_users: dict[str, Any],
):
    """Test that changing a user password works.

    Given an authenticated user, this test validates the following sequence of actions:

    - Using its ID, a user's password is changed, and it does not fail.
    - This user is then able to login with the new password.
    """
    user_id = registered_users["user2"]["id"]
    username = registered_users["user2"]["username"]
    old_password = registered_users["user2"]["password"]
    new_password = "new_password"
    denied = dioptra_client.users.change_password_by_id(
        user_id, old_password, new_password
    )
    assert denied.status_code == HTTPStatus.FORBIDDEN, denied.json()
    assert_login_works(dioptra_client, username=username, password=old_password)
    changed = dioptra_client.users.change_password_by_id(
        user_id, old_password, new_password
    )
    assert changed.status_code == HTTPStatus.OK, changed.json()
    assert_login_works(dioptra_client, username=username, password=new_password)


def test_new_password_cannot_be_existing(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
):
    """Test that changing a password and setting the new password as the
    old password fails.

    Given an authenticated user, this test validates the following sequence of actions:

    - The current user tries to set its new password which is the same as its existing
    password and this action fails.
    - The same password as the existing password for a user with an ID is attempted
    to be set and this action fails.
    """
    user_id = auth_account["id"]
    password = auth_account["password"]
    # test via /users/current
    assert_new_password_cannot_be_existing(dioptra_client, password)
    # test via /users/{user_id}
    assert_new_password_cannot_be_existing(dioptra_client, password, user_id)
