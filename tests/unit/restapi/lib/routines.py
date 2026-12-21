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
from copy import deepcopy
from http import HTTPStatus
from typing import Any

from dioptra.client.base import CollectionClient, DioptraResponseProtocol
from dioptra.client.drafts import (
    ModifyResourceDraftsSubCollectionClient,
    NewResourceDraftsSubCollectionClient,
)
from dioptra.client.snapshots import SnapshotsSubCollectionClient
from dioptra.client.tags import TagsSubCollectionClient
from dioptra.client.workflows import WorkflowsCollectionClient
from dioptra.restapi.v1.shared.resource_service import ResourceDataAdapterType

from . import asserts, helpers


def run_resource_visibility_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """Exclude private resources from direct reads, pages, and counts."""
    client = scenario.client_for("outsider")
    response = client.get(f"{scenario.route}/")
    assert response.status_code == HTTPStatus.OK, response.json
    assert [item["id"] for item in response.json["data"]] == [scenario.ids["visible"]]
    assert response.json["totalNumResults"] == 1
    page = client.get(f"{scenario.route}/?index=1&pageLength=1")
    assert page.status_code == HTTPStatus.OK, page.json
    assert page.json["data"] == []
    assert page.json["totalNumResults"] == 1
    response = client.get(f"{scenario.route}/{scenario.ids['hidden']}")
    assert response.status_code == HTTPStatus.NOT_FOUND, response.json


def run_snapshot_visibility_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """Protect both snapshot collection and individual snapshot routes."""
    client = scenario.client_for("outsider")
    path = f"{scenario.route}/{scenario.ids['hidden']}/snapshots"
    for url in (path, f"{path}/{scenario.ids['snapshot']}"):
        response = client.get(url)
        assert response.status_code == HTTPStatus.NOT_FOUND, (url, response.json)


def run_resource_authorized_crud_tests(
    scenario: helpers.ResourceAuthorizationScenario,
    group: str,
) -> None:
    """Exercise owner writes or public non-member writes and version history."""
    client = scenario.client_for("owner")
    response = client.post(
        f"{scenario.route}/",
        json=scenario.create_payload(scenario.ids[group], "created"),
    )
    assert response.status_code == HTTPStatus.OK, response.json
    path = f"{scenario.route}/{response.json['id']}"
    response = client.put(path, json=scenario.update_for(scenario.ids[group]))
    assert response.status_code == HTTPStatus.OK, response.json
    response = client.get(f"{path}/snapshots")
    assert response.status_code == HTTPStatus.OK, response.json
    assert len(response.json["data"]) == 2
    response = client.delete(path)
    assert response.status_code == HTTPStatus.OK, response.json


def run_private_creation_denial_test(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """An unrelated user cannot create resources in a private group."""
    response = scenario.client_for("outsider").post(
        f"{scenario.route}/",
        json=scenario.create_payload(scenario.ids["private"], "denied"),
    )
    assert response.status_code == HTTPStatus.NOT_FOUND, response.json


def run_reader_write_denial_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """Readers can read, but failed writes leave state and later requests intact."""
    client = scenario.client_for("reader")
    path = f"{scenario.route}/{scenario.ids['hidden']}"
    before = client.get(path)
    assert before.status_code == HTTPStatus.OK, before.json
    response = client.put(path, json=scenario.update_for(scenario.ids["private"]))
    assert response.status_code == HTTPStatus.FORBIDDEN, response.json
    response = client.delete(path)
    assert response.status_code == HTTPStatus.FORBIDDEN, response.json
    after = client.get(path)
    assert after.status_code == HTTPStatus.OK, after.json
    assert after.json == before.json


def run_request_actor_isolation_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """No actor or identity-map access survives into another user's request."""
    path = f"{scenario.route}/{scenario.ids['hidden']}"
    assert scenario.client_for("owner").get(path).status_code == HTTPStatus.OK
    assert scenario.client_for("outsider").get(path).status_code == HTTPStatus.NOT_FOUND
    assert scenario.app.test_client().get(path).status_code == HTTPStatus.UNAUTHORIZED


def run_private_group_draft_authorization_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """Complement existing draft-owner routines with private-group boundaries."""
    owner = scenario.client_for("owner")
    path = f"{scenario.route}/drafts"
    payload = scenario.create_payload(scenario.ids["private"], "draft")
    response = owner.post(f"{path}/", json=deepcopy(payload))
    assert response.status_code == HTTPStatus.OK, response.json
    draft_path = f"{path}/{response.json['id']}"
    assert owner.get(f"{path}/").status_code == HTTPStatus.OK
    outsider = scenario.client_for("outsider")
    assert outsider.get(draft_path).status_code == HTTPStatus.NOT_FOUND
    response = outsider.get(f"{path}/")
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json["data"] == []
    assert (
        outsider.post(f"{path}/", json=deepcopy(payload)).status_code
        == HTTPStatus.NOT_FOUND
    )
    reader = scenario.client_for("reader")
    assert (
        reader.post(f"{path}/", json=deepcopy(payload)).status_code
        == HTTPStatus.FORBIDDEN
    )
    assert owner.delete(draft_path).status_code == HTTPStatus.OK


def run_tag_relationship_authorization_tests(
    scenario: helpers.ResourceAuthorizationScenario,
) -> None:
    """Protect resource mutations and require visibility of selected tags."""
    path = f"{scenario.route}/{scenario.ids['hidden']}/tags"
    owner = scenario.client_for("owner")
    response = owner.post(path, json={"ids": [scenario.ids["private_tag"]]})
    assert response.status_code == HTTPStatus.OK, response.json
    assert scenario.client_for("outsider").get(path).status_code == HTTPStatus.NOT_FOUND
    assert (
        scenario.client_for("reader").delete(path).status_code == HTTPStatus.FORBIDDEN
    )
    assert (
        owner.post(path, json={"ids": [scenario.ids["public_tag"]]}).status_code
        == HTTPStatus.OK
    )
    public_path = f"{scenario.route}/{scenario.ids['visible']}/tags"
    assert (
        scenario.client_for("outsider").post(
            public_path, json={"ids": [scenario.ids["private_tag"]]}
        ).status_code
        == HTTPStatus.NOT_FOUND
    )
    assert owner.delete(path).status_code == HTTPStatus.OK


def run_draft_authorization_tests(
    authorization: helpers.DraftAuthorizationContext,
    draft_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    workflow_client: WorkflowsCollectionClient[DioptraResponseProtocol],
    *parent_ids: str | int,
    draft_id: int,
    wrong_type_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
) -> dict[str, Any]:
    """Reject a fellow group member and a creator using the wrong resource route."""
    with authorization.as_member():
        foreign_delete = asserts.assert_draft_request_rejected(
            authorization,
            draft_id,
            lambda: draft_client.delete(*parent_ids, draft_id=draft_id),
        )
        foreign_commit = asserts.assert_draft_request_rejected(
            authorization, draft_id, lambda: workflow_client.commit_draft(draft_id)
        )
    asserts.assert_draft_request_rejected(
        authorization,
        draft_id,
        lambda: wrong_type_client.delete(draft_id=draft_id),
    )
    return {"delete": foreign_delete, "commit": foreign_commit}


def run_missing_draft_tests(
    authorization: helpers.DraftAuthorizationContext,
    draft_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    workflow_client: WorkflowsCollectionClient[DioptraResponseProtocol],
    *parent_ids: str | int,
    draft_id: int,
    foreign: dict[str, Any],
) -> None:
    """Repeat the foreign-user requests after the creator consumes the same ID."""
    with authorization.as_member():
        asserts.assert_missing_draft_matches_foreign(
            lambda: draft_client.delete(*parent_ids, draft_id=draft_id),
            foreign["delete"],
        )
        asserts.assert_missing_draft_matches_foreign(
            lambda: workflow_client.commit_draft(draft_id), foreign["commit"]
        )


def run_new_resource_drafts_tests(
    resource_client: CollectionClient[DioptraResponseProtocol],
    draft_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    workflow_client: WorkflowsCollectionClient[DioptraResponseProtocol],
    *resource_ids: str | int,
    drafts: dict[str, Any],
    draft1_mod: dict[str, Any],
    draft1_expected: dict[str, Any],
    draft2_expected: dict[str, Any],
    draft1_mod_expected: dict[str, Any],
    authorization: helpers.DraftAuthorizationContext,
    wrong_type_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    group_id: int | None = None,
) -> None:
    # Creation operation tests
    draft1_response = draft_client.create(
        *resource_ids, group_id=group_id, **drafts["draft1"]
    ).json()
    asserts.assert_draft_response_contents_matches_expectations(
        draft1_response, draft1_expected
    )
    asserts.assert_retrieving_draft_by_id_works(
        draft_client,
        *resource_ids,
        draft_id=draft1_response["id"],
        expected=draft1_response,
    )

    draft2_response = draft_client.create(
        *resource_ids, group_id=group_id, **drafts["draft2"]
    ).json()
    asserts.assert_draft_response_contents_matches_expectations(
        draft2_response, draft2_expected
    )
    asserts.assert_retrieving_draft_by_id_works(
        draft_client,
        *resource_ids,
        draft_id=draft2_response["id"],
        expected=draft2_response,
    )
    asserts.assert_retrieving_drafts_works(
        draft_client,
        *resource_ids,
        expected=[draft1_response, draft2_response],
    )

    # Modify operation tests
    response = draft_client.modify(
        *resource_ids, draft_id=draft1_response["id"], **draft1_mod
    ).json()
    asserts.assert_draft_response_contents_matches_expectations(
        response, draft1_mod_expected
    )

    # Delete operation tests

    foreign = run_draft_authorization_tests(
        authorization,
        draft_client,
        workflow_client,
        *resource_ids,
        draft_id=draft1_response["id"],
        wrong_type_client=wrong_type_client,
    )
    delete_response = draft_client.delete(*resource_ids, draft_id=draft1_response["id"])
    assert delete_response.status_code == HTTPStatus.OK
    asserts.assert_new_draft_is_not_found(
        draft_client, *resource_ids, draft_id=draft1_response["id"]
    )

    # Commit operation tests
    run_missing_draft_tests(
        authorization,
        draft_client,
        workflow_client,
        *resource_ids,
        draft_id=draft1_response["id"],
        foreign=foreign,
    )
    foreign = run_draft_authorization_tests(
        authorization,
        draft_client,
        workflow_client,
        *resource_ids,
        draft_id=draft2_response["id"],
        wrong_type_client=wrong_type_client,
    )
    response = workflow_client.commit_draft(draft2_response["id"])
    assert response.status_code == HTTPStatus.OK
    commit_response = response.json()
    asserts.assert_new_draft_is_not_found(
        draft_client, *resource_ids, draft_id=draft2_response["id"]
    )
    resource_response = resource_client.get_by_id(*commit_response["id"]).json()
    asserts.assert_resource_contents_match_expectations(
        resource_response, draft2_expected["payload"]
    )
    run_missing_draft_tests(
        authorization,
        draft_client,
        workflow_client,
        *resource_ids,
        draft_id=draft2_response["id"],
        foreign=foreign,
    )


def run_existing_resource_drafts_tests(
    resource_client: CollectionClient[DioptraResponseProtocol],
    draft_client: ModifyResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    workflow_client: WorkflowsCollectionClient[DioptraResponseProtocol],
    *resource_ids: str | int,
    draft: dict[str, Any],
    draft_mod: dict[str, Any],
    draft_expected: dict[str, Any],
    draft_mod_expected: dict[str, Any],
    authorization: helpers.DraftAuthorizationContext,
    draft_id_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    wrong_type_client: NewResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    resource_data_adapters: ResourceDataAdapterType | None = None,
) -> None:
    # Creation operation tests
    response = draft_client.create(*resource_ids, **draft).json()
    asserts.assert_draft_response_contents_matches_expectations(
        response, draft_expected
    )
    asserts.assert_retrieving_draft_by_resource_id_works(
        draft_client, *resource_ids, expected=response
    )
    asserts.assert_creating_another_existing_draft_fails(
        draft_client, *resource_ids, payload=draft
    )

    # Modify operation tests
    response = draft_client.modify(
        *resource_ids, resource_snapshot_id=response["resourceSnapshot"], **draft_mod
    ).json()
    asserts.assert_draft_response_contents_matches_expectations(
        response, draft_mod_expected
    )

    # Delete operation tests
    draft_id = response["id"]
    foreign = run_draft_authorization_tests(
        authorization,
        draft_id_client,
        workflow_client,
        *resource_ids[:-1],
        draft_id=draft_id,
        wrong_type_client=wrong_type_client,
    )
    delete_response = draft_client.delete(*resource_ids)
    assert delete_response.status_code == HTTPStatus.OK
    asserts.assert_existing_draft_is_not_found(draft_client, *resource_ids)
    run_missing_draft_tests(
        authorization,
        draft_id_client,
        workflow_client,
        *resource_ids[:-1],
        draft_id=draft_id,
        foreign=foreign,
    )

    # Commit operation tests
    # This sequence tests the case where a resource that has draft modifications is
    # modified (i.e. a new snapshot is created) before the draft is committed. In this
    # case, the commit should fail until the snapshot ID of the draft is updated to
    # indicate that the user is aware of the changes.
    draft_response = draft_client.create(*resource_ids, **draft).json()

    resource_response = resource_client.modify_by_id(
        *resource_ids,
        **(
            draft_mod
            if resource_data_adapters is None
            else resource_data_adapters(draft_mod)
        ),
    ).json()
    foreign = run_draft_authorization_tests(
        authorization,
        draft_id_client,
        workflow_client,
        *resource_ids[:-1],
        draft_id=draft_response["id"],
        wrong_type_client=wrong_type_client,
    )
    before = authorization.draft_state(draft_response["id"])
    conflict_response = workflow_client.commit_draft(draft_response["id"])
    assert conflict_response.status_code == HTTPStatus.BAD_REQUEST
    commit_response = conflict_response.json()
    assert commit_response["detail"]["draft"] == before["payload"]["resource_data"]
    assert authorization.draft_state(draft_response["id"]) == before
    draft_response = draft_client.modify(
        *resource_ids,
        resource_snapshot_id=commit_response["detail"]["curr_snapshot_id"],
        **draft,
    ).json()
    response = workflow_client.commit_draft(draft_response["id"])
    assert response.status_code == HTTPStatus.OK
    commit_response = response.json()
    asserts.assert_existing_draft_is_not_found(draft_client, *resource_ids)
    resource_response = resource_client.get_by_id(*commit_response["id"]).json()
    asserts.assert_resource_contents_match_expectations(
        resource_response, draft_expected["payload"]
    )
    run_missing_draft_tests(
        authorization,
        draft_id_client,
        workflow_client,
        *resource_ids[:-1],
        draft_id=draft_response["id"],
        foreign=foreign,
    )
    run_group_member_draft_commit_tests(
        authorization,
        resource_client,
        draft_client,
        workflow_client,
        *resource_ids,
        draft=draft_mod,
        expected=draft_mod_expected["payload"],
    )


def run_group_member_draft_commit_tests(
    authorization: helpers.DraftAuthorizationContext,
    resource_client: CollectionClient[DioptraResponseProtocol],
    draft_client: ModifyResourceDraftsSubCollectionClient[DioptraResponseProtocol],
    workflow_client: WorkflowsCollectionClient[DioptraResponseProtocol],
    *resource_ids: str | int,
    draft: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """A group member may create and consume their own modification draft."""
    import dioptra.restapi.db.models as models

    with authorization.as_member():
        response = draft_client.create(*resource_ids, **draft)
        assert response.status_code == HTTPStatus.OK
        draft_id = response.json()["id"]
        before = authorization.draft_state(draft_id)
        assert before["creator"] == authorization.member.user_id
        response = workflow_client.commit_draft(draft_id)
        assert response.status_code == HTTPStatus.OK
        asserts.assert_existing_draft_is_not_found(draft_client, *resource_ids)
        resource_response = resource_client.get_by_id(*resource_ids).json()
        asserts.assert_resource_contents_match_expectations(resource_response, expected)
        authorization.session.expire_all()
        assert authorization.session.get(models.DraftResource, draft_id) is None
        snapshot = authorization.session.get(
            models.ResourceSnapshot, resource_response["snapshot"]
        )
        assert snapshot is not None
        assert snapshot.user_id == authorization.member.user_id
        assert snapshot.resource.group_id == before["group"]


def run_resource_snapshots_tests(
    client: SnapshotsSubCollectionClient[DioptraResponseProtocol],
    *resource_ids: str | int,
    resource_to_rename: dict[str, Any],
    modified_resource: dict[str, Any],
    drop_additional_fields: list[str] | None = None,
):
    # Remove hasDraft field that isn't present on the snapshot responses
    modified_resource.pop("hasDraft")
    resource_to_rename.pop("hasDraft")

    # If exclude_additional_fields is provided, remove those fields from the expected
    # responses
    if drop_additional_fields:
        for field in drop_additional_fields:
            modified_resource.pop(field)
            resource_to_rename.pop(field)

    # Modify the first resource snapshot fields since a second snapshot was created
    resource_to_rename["latestSnapshot"] = False
    resource_to_rename["lastModifiedOn"] = modified_resource["lastModifiedOn"]

    # Validate retrieval of first snapshot
    asserts.assert_retrieving_snapshot_by_id_works(
        client,
        *resource_ids,
        resource_to_rename["id"],
        snapshot_id=resource_to_rename["snapshot"],
        expected=resource_to_rename,
    )

    # Validate retrieval of second snapshot
    asserts.assert_retrieving_snapshot_by_id_works(
        client,
        *resource_ids,
        modified_resource["id"],
        snapshot_id=modified_resource["snapshot"],
        expected=modified_resource,
    )

    # Validate retrieval of all snapshots
    asserts.assert_retrieving_snapshots_works(
        client,
        *resource_ids,
        resource_to_rename["id"],
        expected=[resource_to_rename, modified_resource],
    )


def run_resource_tag_tests(
    client: TagsSubCollectionClient[DioptraResponseProtocol],
    *resource_ids: str | int,
    tag_ids: list[int],
) -> None:
    # Append operation tests
    response = client.append(*resource_ids, ids=[tag_ids[0], tag_ids[1]])
    asserts.assert_tags_response_contents_matches_expectations(
        response.json(), [tag_ids[0], tag_ids[1]]
    )
    response = client.append(*resource_ids, ids=[tag_ids[1], tag_ids[2]])
    asserts.assert_tags_response_contents_matches_expectations(
        response.json(), [tag_ids[0], tag_ids[1], tag_ids[2]]
    )

    # Remove operation tests
    client.remove(*resource_ids, tag_id=tag_ids[1])
    response = client.get(*resource_ids)
    asserts.assert_tags_response_contents_matches_expectations(
        response.json(), [tag_ids[0], tag_ids[2]]
    )

    # Modify operation tests
    response = client.modify(*resource_ids, ids=[tag_ids[1], tag_ids[2]])
    asserts.assert_tags_response_contents_matches_expectations(
        response.json(), [tag_ids[1], tag_ids[2]]
    )

    # Delete operation tests
    client.remove_all(*resource_ids)
    response = client.get(*resource_ids)
    asserts.assert_tags_response_contents_matches_expectations(response.json(), [])


def run_show_deleted_tests(
    client: CollectionClient[DioptraResponseProtocol],
    *,
    delete_id: int,
    expected_ids_without_show_deleted: set[int],
    expected_ids_with_show_deleted: set[int],
) -> None:
    client.delete_by_id(delete_id)

    # Verify deleted resources are hidden
    response_no_show_deleted = client.get()
    assert response_no_show_deleted.status_code == HTTPStatus.OK
    ids_no_show_deleted = {
        item["id"] for item in response_no_show_deleted.json()["data"]
    }
    assert ids_no_show_deleted == expected_ids_without_show_deleted

    # Verify that passing show_deleted == True includes the deleted resource
    response_with_show_deleted = client.get(show_deleted=True)
    assert response_with_show_deleted.status_code == HTTPStatus.OK
    ids_with_show_deleted = {
        item["id"] for item in response_with_show_deleted.json()["data"]
    }

    assert ids_with_show_deleted == expected_ids_with_show_deleted
