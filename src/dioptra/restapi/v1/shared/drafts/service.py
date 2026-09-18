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
"""The server-side functions that perform draft endpoint operations."""

from collections.abc import Sequence
from typing import Any, ClassVar

from flask_login import current_user

from dioptra.restapi.db import models
from dioptra.restapi.db.repository.drafts import DraftType
from dioptra.restapi.db.repository.utils import DeletionPolicy
from dioptra.restapi.errors import (
    DraftDoesNotExistError,
    EntityDoesNotExistError,
    InvalidDraftBaseResourceSnapshotError,
    MalformedDraftResourceError,
)
from dioptra.restapi.service_context import ServiceContextService
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.entity_types import EntityType


class DraftServiceBase(ServiceContextService):
    """Common persistence context and response projection for draft services."""

    resource_type: ClassVar[EntityType]
    base_resource_type: ClassVar[EntityType | None] = None

    def get_parent_resource(self, base_resource_id: int | None) -> models.Resource:
        """Resolve the expected parent type without hiding archived draft context."""
        if base_resource_id is None or self.base_resource_type is None:
            raise MalformedDraftResourceError()
        parent = self._uow.drafts_repo.get_resource(
            base_resource_id, DeletionPolicy.ANY
        )
        if (
            parent is None
            or parent.resource_type != self.base_resource_type.db_table_name
        ):
            raise EntityDoesNotExistError(
                self.base_resource_type, resource_id=base_resource_id
            )
        return parent

    def check_draft_parent(
        self, draft: models.DraftResource, base_resource_id: int | None
    ) -> None:
        """Require a nested draft to belong to the parent named by the route."""
        if self.base_resource_type is not None:
            if (
                base_resource_id is None
                or draft.payload["base_resource_id"] != base_resource_id
            ):
                raise DraftDoesNotExistError(draft_resource_id=draft.draft_resource_id)
            self.get_parent_resource(base_resource_id)

    def get_target_resource(
        self, resource_id: int, base_resource_id: int | None
    ) -> models.Resource:
        """Resolve the target of a modification draft; nested services also check membership."""
        resource = self._uow.drafts_repo.get_resource(resource_id, DeletionPolicy.ANY)
        if (
            resource is None
            or resource.resource_type != self.resource_type.db_table_name
        ):
            raise EntityDoesNotExistError(self.resource_type, resource_id=resource_id)
        return resource

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        """Project draft content and form context using resource response fields."""
        raise NotImplementedError

    def build_response(
        self, draft: models.DraftResource, num_other_drafts: int | None = None
    ) -> dict[str, Any]:
        return utils.build_draft_envelope(
            draft, self.build_payload(draft), num_other_drafts
        )


class DraftsService(DraftServiceBase):
    """Shared operations for a resource's draft collection."""

    def get(
        self,
        draft_type: str,
        group_id: int | None,
        base_resource_id: int | None,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[Sequence[models.DraftResource], int]:
        kind = {"new": DraftType.RESOURCE, "existing": DraftType.MODIFICATION}.get(
            draft_type, DraftType.ANY
        )
        return self._uow.drafts_repo.get_by_filters_paged(
            kind,
            self.resource_type.db_table_name,
            current_user,
            group_id,
            base_resource_id,
            page_index,
            page_length,
            base_resource_type=self.base_resource_type,
        )

    def create(
        self, base_resource_id: int | None, payload: dict[str, Any], **kwargs
    ) -> models.DraftResource:
        data = payload.copy()
        group_id = data.pop("group_id", None)
        if self.base_resource_type is not None:
            owner = self.get_parent_resource(base_resource_id).owner
        else:
            if group_id is None:
                raise MalformedDraftResourceError()
            owner = self._uow.group_repo.get_one(group_id, DeletionPolicy.NOT_DELETED)
        draft = models.DraftResource(
            self.resource_type.db_table_name,
            {
                "resource_data": data,
                "resource_id": None,
                "resource_snapshot_id": None,
                "base_resource_id": base_resource_id,
            },
            owner,
            current_user,
        )
        with self._uow():
            self._uow.drafts_repo.create_draft_resource(
                draft, expected_base_resource_type=self.base_resource_type
            )
        return draft


class DraftsIdService(DraftServiceBase):
    """Shared operations for a draft identified by its own ID."""

    def get(
        self, draft_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> models.DraftResource:
        draft = self._uow.drafts_repo.get_one(
            draft_id, self.resource_type.db_table_name, creator=current_user
        )
        self.check_draft_parent(draft, base_resource_id)
        return draft

    def modify(
        self,
        draft_id: int,
        payload: dict[str, Any],
        *,
        base_resource_id: int | None = None,
        **kwargs,
    ) -> models.DraftResource:
        draft = self.get(draft_id, base_resource_id=base_resource_id)
        with self._uow():
            self._uow.drafts_repo.update(draft, payload, creator=current_user)
        return draft

    def delete(
        self, draft_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> dict[str, Any]:
        draft = self.get(draft_id, base_resource_id=base_resource_id)
        with self._uow():
            self._uow.drafts_repo.delete(draft, creator=current_user)
        return {"status": "Success", "id": [draft_id]}


class ResourceDraftService(DraftServiceBase):
    """Shared operations for the current user's draft of an existing resource."""

    def get(
        self, resource_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> tuple[models.DraftResource, int]:
        draft = self._uow.drafts_repo.get_draft_modification_by_user(
            current_user, resource_id, resource_type=self.resource_type
        )
        if draft is None:
            raise DraftDoesNotExistError(resource_id=resource_id)
        self.check_draft_parent(draft, base_resource_id)
        count = self._uow.drafts_repo.get_num_draft_modifications(
            resource_id, current_user, resource_type=self.resource_type
        )
        return draft, count

    def create(
        self,
        resource_id: int,
        base_resource_id: int | None,
        payload: dict[str, Any],
        **kwargs,
    ) -> tuple[models.DraftResource, int]:
        resource = self.get_target_resource(resource_id, base_resource_id)
        count = self._uow.drafts_repo.get_num_draft_modifications(
            resource_id, current_user, resource_type=self.resource_type
        )
        draft = models.DraftResource(
            self.resource_type.db_table_name,
            {
                "resource_data": payload,
                "resource_id": resource_id,
                "resource_snapshot_id": resource.latest_snapshot_id,
                "base_resource_id": base_resource_id,
            },
            resource.owner,
            current_user,
        )
        with self._uow():
            self._uow.drafts_repo.create_draft_modification(
                draft, expected_base_resource_type=self.base_resource_type
            )
        return draft, count

    def modify(
        self,
        resource_id: int,
        payload: dict[str, Any],
        *,
        base_resource_id: int | None = None,
        **kwargs,
    ) -> tuple[models.DraftResource, int]:
        draft, count = self.get(resource_id, base_resource_id=base_resource_id)
        snapshot_id = payload["resource_snapshot_id"]
        if snapshot_id < draft.payload["resource_snapshot_id"]:
            raise InvalidDraftBaseResourceSnapshotError(
                "The provided resource snapshot must be greater than or equal to the base resource snapshot.",
                base_resource_snapshot_id=draft.payload["resource_snapshot_id"],
                provided_resource_snapshot_id=snapshot_id,
            )
        with self._uow():
            self._uow.drafts_repo.update(
                draft, payload["resource_data"], snapshot_id, creator=current_user
            )
        return draft, count

    def delete(
        self, resource_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> dict[str, Any]:
        draft, _ = self.get(resource_id, base_resource_id=base_resource_id)
        draft_id = draft.draft_resource_id
        with self._uow():
            self._uow.drafts_repo.delete(draft, creator=current_user)
        return {"status": "Success", "id": [draft_id]}
