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

import datetime
from collections.abc import Sequence
from typing import Any, ClassVar, cast

import structlog
from flask_login import current_user
from injector import NoInject, inject
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.repository.drafts import DraftType
from dioptra.restapi.db.repository.utils import DeletionPolicy
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    DioptraServerError,
    DraftBaseResourceDoesNotExistError,
    DraftDoesNotExistError,
    EntityDoesNotExistError,
    InvalidDraftBaseResourceSnapshotError,
    MalformedDraftResourceError,
)
from dioptra.restapi.service_context import ServiceContextService
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.entity_types import EntityType

LOGGER: BoundLogger = structlog.stdlib.get_logger()


class DraftServiceBase(ServiceContextService):
    """Common persistence context and response projection for migrated draft services."""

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
            draft_id, self.resource_type.db_table_name, current_user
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
            self._uow.drafts_repo.update(draft, payload)
        return draft

    def delete(
        self, draft_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> dict[str, Any]:
        draft = self.get(draft_id, base_resource_id=base_resource_id)
        with self._uow():
            self._uow.drafts_repo.delete(draft)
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
            self._uow.drafts_repo.update(draft, payload["resource_data"], snapshot_id)
        return draft, count

    def delete(
        self, resource_id: int, *, base_resource_id: int | None = None, **kwargs
    ) -> dict[str, Any]:
        draft, _ = self.get(resource_id, base_resource_id=base_resource_id)
        draft_id = draft.draft_resource_id
        with self._uow():
            self._uow.drafts_repo.delete(draft)
        return {"status": "Success", "id": [draft_id]}


class ResourceDraftsService(object):
    """The service methods for managing resource drafts."""

    @inject
    def __init__(
        self,
        resource_type: EntityType,
        uow: UnitOfWork,
        base_resource_type: NoInject[EntityType | None] = None,
    ) -> None:
        """Initialize the draft service.

        All arguments are provided via dependency injection.

        Args:
            group_id_service: A GroupIdService object.
        """
        self._resource_type = resource_type
        self._base_resource_type = base_resource_type
        self._uow = uow

    def get(
        self,
        draft_type: str,
        group_id: int | None,
        base_resource_id: int | None,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> Any:
        """Fetch a list of drafts

        Args:
            draft_type: The type of drafts to retrieve (all, existing, or new)
            group_id: A group ID used to filter results.
            base_resource_id: An additional resource ID used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of drafts to be returned.

        Returns:
            A tuple containing a list of drafts and the total number of drafts.

        Raises:
            BackendDatabaseError: If the database query returns a None when counting
                the number of drafts.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of drafts")

        if draft_type == "existing":
            draft_type_enum = DraftType.MODIFICATION
        elif draft_type == "new":
            draft_type_enum = DraftType.RESOURCE
        else:
            draft_type_enum = DraftType.ANY

        drafts, total_num_drafts = self._uow.drafts_repo.get_by_filters_paged(
            draft_type_enum,
            self._resource_type.db_table_name,
            # probably should not reference a flask detail like this from
            # a service.
            current_user,
            group_id,
            base_resource_id,
            page_index,
            page_length,
            base_resource_type=self._base_resource_type,
        )

        return drafts, total_num_drafts

    def create(
        self,
        base_resource_id: int | None,
        payload: dict[str, Any],
        commit: bool = True,
        **kwargs,
    ) -> models.DraftResource:
        log: BoundLogger = kwargs.get("log") or LOGGER.new()

        # apparently group_id should not be in the payload
        group_id: int | None = payload.pop("group_id", None)

        # Really need objects here, not IDs, to create the DraftResource
        if base_resource_id is None:
            if group_id is None:
                raise MalformedDraftResourceError()
            owner = self._uow.group_repo.get_one(group_id, DeletionPolicy.ANY)
        else:
            base_resource = self._uow.drafts_repo.get_resource(
                base_resource_id, DeletionPolicy.ANY
            )
            if not base_resource:
                raise DraftBaseResourceDoesNotExistError(base_resource_id)

            owner = base_resource.owner

        toplevel_data = {
            "resource_data": payload,
            "resource_id": None,
            "resource_snapshot_id": None,
            "base_resource_id": base_resource_id,
        }

        draft = models.DraftResource(
            self._resource_type.db_table_name,
            toplevel_data,
            owner,
            # probably should not reference a flask detail like this from
            # a service.
            current_user,
        )

        with self._uow(commit):
            self._uow.drafts_repo.create_draft_resource(
                draft,
                expected_base_resource_type=self._base_resource_type,
            )

        log.debug("Draft creation successful", resource_id=draft.draft_resource_id)

        return draft


class ResourceDraftsIdService(object):
    """The service methods for managing a specific resource draft."""

    @inject
    def __init__(
        self,
        resource_type: EntityType,
        uow: UnitOfWork,
    ) -> None:
        """Initialize the draft service.

        All arguments are provided via dependency injection.

        Args:
            resource_type: A resource type
            uow: A UnitOfWork object
        """
        self._resource_type = resource_type
        self._uow = uow

    def get(
        self,
        draft_id: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> models.DraftResource | None:
        """Fetch a draft by its unique id.

        Args:
            draft_id: The unique id of the resource.
            error_if_not_found: If True, raise an error if the resource is not found.
                Defaults to False.

        Returns:
            The draft object if found, otherwise None.

        Raises:
            DraftDoesNotExistError: If the draft is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get draft by id", draft_id=draft_id)

        try:
            draft = self._uow.drafts_repo.get(
                draft_id,
                resource_type=self._resource_type.db_table_name,
                creator=current_user.user_id,
            )
        except TypeError as error:
            log.exception("Draft retrieval failed", draft_resource_id=draft_id)
            raise DioptraServerError(
                "The server could not retrieve the draft. Contact the administrator."
            ) from error

        if draft is None and error_if_not_found:
            raise DraftDoesNotExistError(draft_resource_id=draft_id)

        return draft

    def modify(
        self,
        draft_id: int,
        payload: dict[str, Any],
        error_if_not_found: bool = False,
        commit: bool = True,
        **kwargs,
    ) -> models.DraftResource | None:
        """Modify a Draft

        Args:
            resource_id: The unique id of the resource.
            payload: The contents of the draft.
            error_if_not_found: If True, raise an error if the group is not found.
                Defaults to False.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated draft resource object.

        Raises:
            DraftDoesNotExistError: If the draft is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        draft = self.get(draft_id, error_if_not_found=error_if_not_found, log=log)

        if draft is None:
            return None

        with self._uow(commit):
            current_timestamp = datetime.datetime.now(tz=datetime.timezone.utc)
            # TODO: sanity check the payload?
            draft.payload["resource_data"] = payload
            draft.last_modified_on = current_timestamp

        if commit:
            log.debug("Draft modification successful", draft_resource_id=draft_id)

        return draft

    def delete(self, draft_id: int, **kwargs) -> dict[str, Any]:
        """Delete a draft.

        Args:
            draft_id: The unique id of the draft.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        try:
            with self._uow():
                self._uow.drafts_repo.delete(
                    draft_id,
                    creator=current_user.user_id,
                    resource_type=self._resource_type.db_table_name,
                )
        except TypeError as error:
            log.exception("Draft deletion failed", draft_resource_id=draft_id)
            raise DioptraServerError(
                "The server could not delete the draft. Contact the administrator."
            ) from error
        log.debug("Draft deleted", draft_resource_id=draft_id)

        return {"status": "Success", "id": [draft_id]}


class ResourceIdDraftService(object):
    """The service methods for managing the draft for an existing resource."""

    @inject
    def __init__(
        self,
        resource_type: EntityType,
        uow: UnitOfWork,
        base_resource_type: NoInject[EntityType | None] = None,
    ):
        self._resource_type = resource_type
        self._base_resource_type = base_resource_type
        self._uow = uow

    def get(
        self,
        resource_id: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> tuple[models.DraftResource | None, int]:
        """Fetch a draft by its unique id.

        Args:
            resource_id: The unique id of the draft.
            error_if_not_found: If True, raise an error if the draft is not found.
                Defaults to False.

        Returns:
            The draft object if found, otherwise None.

        Raises:
            DraftDoesNotExistError: If the draft is not found and `error_if_not_found`
                is True.
            BackendDatabaseError: If the database query returns a None when counting
                the number of drafts.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get draft by resource id", resource_id=resource_id)

        draft = self._uow.drafts_repo.get_draft_modification_by_user(
            # probably should not reference a flask detail like this from
            # a service.
            current_user,
            resource_id,
            resource_type=self._resource_type,
        )

        if draft is None and error_if_not_found:
            raise DraftDoesNotExistError(resource_id=resource_id)

        num_other_drafts = self._uow.drafts_repo.get_num_draft_modifications(
            resource_id,
            current_user,
            resource_type=self._resource_type,
        )

        return draft, num_other_drafts

    def create(
        self,
        resource_id: int,
        base_resource_id: int | None,
        payload: dict[str, Any],
        commit: bool = True,
        **kwargs,
    ) -> tuple[models.DraftResource | None, int]:
        """Create a new draft from an existing resource.

        Args:
            resource_id: The ID of the resource this draft modifies.
            payload: The contents of the draft.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created draft object.

        Raises:
            DraftAlreadyExistsError: If a draft already exists for this resource.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        resource = self._uow.drafts_repo.get_resource(
            resource_id,
            DeletionPolicy.ANY,
        )

        if (
            resource is None
            or resource.resource_type != self._resource_type.db_table_name
        ):
            raise EntityDoesNotExistError(
                self._resource_type,
                resource_id=resource_id,
            )

        num_other_drafts = self._uow.drafts_repo.get_num_draft_modifications(
            # probably should not reference a flask detail like this from
            # a service.
            resource,
            current_user,
            resource_type=self._resource_type,
        )

        draft_payload = {
            "resource_data": payload,
            "resource_id": resource_id,
            "resource_snapshot_id": resource.latest_snapshot_id,
            "base_resource_id": base_resource_id,
        }

        draft = models.DraftResource(
            resource_type=self._resource_type.db_table_name,
            target_owner=resource.owner,
            payload=draft_payload,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.drafts_repo.create_draft_modification(
                draft,
                expected_base_resource_type=self._base_resource_type,
            )

        if commit:
            log.debug("Draft creation successful", resource_id=draft.draft_resource_id)

        return draft, num_other_drafts

    def modify(
        self,
        resource_id: int,
        payload: dict[str, Any],
        error_if_not_found: bool = False,
        commit: bool = True,
        **kwargs,
    ) -> tuple[models.DraftResource | None, int]:
        """Modify a draft.

        Args:
            resource_id: The unique id of the resource.
            payload: The contents of the draft.
            error_if_not_found: If True, raise an error if the group is not found.
                Defaults to False.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated draft resource object.

        Raises:
            DraftDoesNotExistError: If the draft is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        draft, num_other_drafts = self.get(
            resource_id, error_if_not_found=error_if_not_found, log=log
        )

        if draft is None:
            return None, num_other_drafts

        if draft.payload["resource_snapshot_id"] > payload["resource_snapshot_id"]:
            raise InvalidDraftBaseResourceSnapshotError(
                "The provided resource snapshot must be greater than or equal to "
                "the base resource snapshot.",
                base_resource_snapshot_id=draft.payload["resource_snapshot_id"],
                provided_resource_snapshot_id=payload["resource_snapshot_id"],
            )

        try:
            with self._uow(commit):
                self._uow.drafts_repo.update(
                    draft,
                    payload["resource_data"],
                    payload["resource_snapshot_id"],
                    creator=current_user.user_id,
                )
        except TypeError as error:
            self._uow.rollback()
            log.exception("Draft modification failed", resource_id=resource_id)
            raise DioptraServerError(
                "The server could not modify the draft. Contact the administrator."
            ) from error
        except Exception:
            self._uow.rollback()
            raise

        if commit:
            log.debug("Draft modification successful", resource_id=resource_id)

        return draft, num_other_drafts

    def delete(self, resource_id: int, **kwargs) -> dict[str, Any]:
        """Delete a draft.

        Args:
            resource_id: The unique id of the resource.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        draft, _ = cast(
            tuple[models.DraftResource, int],
            self.get(resource_id, error_if_not_found=True, log=log),
        )
        draft_id = draft.draft_resource_id
        try:
            with self._uow():
                self._uow.drafts_repo.delete(
                    draft,
                    creator=current_user.user_id,
                    resource_type=self._resource_type.db_table_name,
                )
        except TypeError as error:
            log.exception("Draft deletion failed", resource_id=resource_id)
            raise DioptraServerError(
                "The server could not delete the draft. Contact the administrator."
            ) from error

        log.debug("Draft deleted", resource_id=resource_id)

        return {"status": "Success", "id": [draft_id]}
