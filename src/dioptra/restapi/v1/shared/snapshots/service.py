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
"""The server-side functions that perform snapshots sub endpoint operations."""

from typing import Any, Type

import structlog
from injector import inject
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.v1.entity_types import EntityType

LOGGER: BoundLogger = structlog.stdlib.get_logger()


class ResourceSnapshotsService(object):
    @inject
    def __init__(
        self,
        resource_model: Type[models.ResourceSnapshot],
        resource_type: EntityType,
        searchable_fields: dict[str, Any],
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the draft service.

        Args:
            resource_model:
            resource_type:
            searchable_fields:
        """
        self.resource_model = resource_model
        self._resource_type = resource_type
        self._searchable_fields = searchable_fields
        self._uow = unit_of_work

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> tuple[list[dict[str, Any]], int] | None:
        """Fetch a list of snapshots of a resource.

        Args:
            resource_id: The unique id of the resource.
            search_string: A search string used to filter results.
            page_index: The index of the first snapshot to be returned.
            page_length: The maximum number of snapshots to be returned.
            error_if_not_found: If True, raise an error if the resource is not found.
                Defaults to False.

        Returns:
            The list of resource snapshots of the resource object if found, otherwise
                None.

        Raises:
            EntityDoesNotExistError: If the resource is not found and
                `error_if_not_found` is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get resource snapshots by id", resource_id=resource_id)

        result = self._uow.snapshot_repo.get_by_filters_paged(
            resource_id,
            self.resource_model,
            self._resource_type,
            self._searchable_fields,
            search_string,
            page_index,
            page_length,
            error_if_not_found,
        )
        if result is None:
            return None
        rows, total_num_snapshots = result
        snapshots = [
            {self._resource_type.db_table_name: snapshot, "has_draft": None}
            for snapshot in rows
        ]

        return snapshots, total_num_snapshots


class ResourceSnapshotsIdService(object):
    @inject
    def __init__(
        self,
        resource_model: Type[models.ResourceSnapshot],
        resource_type: EntityType,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the draft service.

        Args:
            resource_model: model
            resource_type: type
        """
        self.resource_model = resource_model
        self._resource_type = resource_type
        self._uow = unit_of_work

    def get(
        self,
        resource_id: int,
        snapshot_id: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> dict[str, Any] | None:
        """Fetch a specific snapshot of a resource.

        Args:
            resource_id: The unique id of the resource.
            snapshot_id: A search string used to filter results.
            error_if_not_found: If True, raise an error if the resource is not found.
                Defaults to False.

        Returns:
            The requested snapshot the resource object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the resource is not found and
                `error_if_not_found` is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get resource snapshot by id", resource_id=resource_id)

        snapshot = self._uow.snapshot_repo.get_one(
            resource_id,
            snapshot_id,
            self.resource_model,
            self._resource_type,
            error_if_not_found,
        )
        if snapshot is None:
            return None

        return {self._resource_type.db_table_name: snapshot, "has_draft": None}
