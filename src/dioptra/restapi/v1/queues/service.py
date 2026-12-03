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
"""The server-side functions that perform queue endpoint operations."""

from collections.abc import Sequence
from typing import Any

import structlog
from flask_login import current_user
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.repository.utils import DeletionPolicy
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.service_context import ServiceContextService
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.shared.drafts.service import (
    DraftServiceBase,
    DraftsIdService,
    DraftsService,
    ResourceDraftService,
)
from dioptra.restapi.v1.shared.search_parser import parse_search_text

LOGGER: BoundLogger = structlog.stdlib.get_logger()


def _queue_response_data(
    uow: UnitOfWork, queues: Sequence[models.Queue]
) -> list[utils.QueueDict]:
    """Assemble builder inputs without collapsing snapshots of the same resource."""
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        {queue.resource_id for queue in queues}, current_user
    )
    return [
        utils.QueueDict(
            queue=queue, has_draft=queue.resource_id in resource_ids_with_drafts
        )
        for queue in queues
    ]


class QueueDraftServiceBase(DraftServiceBase):
    """Form-ready queue draft projection shared by the three draft endpoints."""

    resource_type = EntityType.QUEUE

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        return {
            "name": draft.payload["resource_data"]["name"],
            "description": draft.payload["resource_data"].get("description"),
            "group": utils.build_group_ref(draft.target_owner),
        }


class QueueDraftsService(QueueDraftServiceBase, DraftsService):
    """List and create queue drafts."""


class QueueDraftsIdService(QueueDraftServiceBase, DraftsIdService):
    """Read, update, and delete queue drafts by draft ID."""


class QueueIdDraftService(QueueDraftServiceBase, ResourceDraftService):
    """Manage the current user's modification draft for a queue."""


class QueueSnapshotsService(ServiceContextService):
    """Read queue history using the same response inputs as current queues."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.QueueDict], int]:
        """Get queue history, including deleted resources, or raise if missing."""
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get queue snapshots", resource_id=resource_id)
        queues, count = self._uow.queue_repo.get_snapshots_paged(
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            DeletionPolicy.ANY,
        )
        return _queue_response_data(self._uow, queues), count


class QueueSnapshotsIdService(ServiceContextService):
    """Read a specific queue snapshot using the current queue response shape."""

    def get(self, resource_id: int, snapshot_id: int, **kwargs) -> utils.QueueDict:
        """Get a queue snapshot, including deleted resources, or raise if missing."""
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get queue snapshot", resource_id=resource_id, snapshot_id=snapshot_id
        )
        queue = self._uow.queue_repo.get_one_snapshot(
            resource_id, snapshot_id, DeletionPolicy.ANY
        )
        return _queue_response_data(self._uow, [queue])[0]


class QueueService(ServiceContextService):
    """The service methods for registering and managing queues by their unique id."""

    def create(
        self,
        name: str,
        description: str,
        group_id: int,
        commit: bool = True,
        **kwargs,
    ) -> utils.QueueDict:
        """Create a new queue.

        Args:
            name: The name of the queue. The combination of name and group_id must be
                unique.
            description: The description of the queue.
            group_id: The group that will own the queue.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created queue object.

        Raises:
            EntityExistsError: If a queue with the given name already exists.
            EntityDoesNotExistError: If the group with the provided ID does not exist.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        group = self._uow.group_repo.get_one(group_id, DeletionPolicy.NOT_DELETED)

        resource = models.Resource(
            resource_type=EntityType.QUEUE.db_table_name, owner=group
        )
        new_queue = models.Queue(
            name=name, description=description, resource=resource, creator=current_user
        )

        with self._uow(commit):
            self._uow.queue_repo.create(new_queue)
            # Draft workflows defer committing, but response assembly needs IDs.
            self._uow.session.flush()
        log.debug(
            "Queue registration successful",
            queue_id=new_queue.resource_id,
            name=new_queue.name,
        )

        return _queue_response_data(self._uow, [new_queue])[0]

    def get(
        self,
        group_id: int | None,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        show_deleted: bool = False,
        **kwargs,
    ) -> tuple[list[utils.QueueDict], int]:
        """Fetch a list of queues, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of queues to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of queues and the total number of queues matching
            the query.

        Raises:
            BackendDatabaseError: If the database query returns a None when counting
                the number of queues.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of queues")

        search_struct = parse_search_text(search_string)

        queues, total_num_queues = self._uow.queue_repo.get_by_filters_paged(
            group_id,
            search_struct,
            page_index,
            page_length,
            sort_by_string,
            descending,
            DeletionPolicy.ANY if show_deleted else DeletionPolicy.NOT_DELETED,
        )

        return _queue_response_data(self._uow, queues), total_num_queues


class QueueIdService(ServiceContextService):
    """The service methods for registering and managing queues by their unique id."""

    def get(
        self,
        queue_id: int,
        **kwargs,
    ) -> utils.QueueDict:
        """Fetch a queue by its unique id.

        Args:
            queue_id: The unique id of the queue.

        Returns:
            The queue response data, including deleted queues.

        Raises:
            EntityDoesNotExistError: If the queue is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get queue by id", queue_id=queue_id)

        queue = self._uow.queue_repo.get_one(queue_id, DeletionPolicy.ANY)

        return _queue_response_data(self._uow, [queue])[0]

    def modify(
        self,
        queue_id: int,
        name: str,
        description: str,
        commit: bool = True,
        **kwargs,
    ) -> utils.QueueDict:
        """Modify a queue.

        Args:
            queue_id: The unique id of the queue.
            name: The new name of the queue.
            description: The new description of the queue.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated queue object.

        Raises:
            EntityDoesNotExistError: If the queue is missing.
            EntityDeletedError: If the queue is deleted.
            EntityExistsError: If the queue name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        queue = self._uow.queue_repo.get_one(queue_id, DeletionPolicy.NOT_DELETED)

        new_queue = models.Queue(
            name=name,
            description=description,
            resource=queue.resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.queue_repo.create_snapshot(new_queue)
            self._uow.session.flush()

        log.debug(
            "Queue modification successful",
            queue_id=queue_id,
            name=name,
            description=description,
        )

        return _queue_response_data(self._uow, [new_queue])[0]

    def delete(self, queue_id: int, **kwargs) -> dict[str, Any]:
        """Delete a queue.

        Args:
            queue_id: The unique id of the queue.

        Returns:
            A dictionary reporting the status of the request.

        Raises:
            ResourceNotFoundError: If the queue is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow():
            # No-op if already deleted
            self._uow.queue_repo.unlink_entrypoints(queue_id)
            self._uow.queue_repo.delete(queue_id)

        log.debug("Queue deleted", queue_id=queue_id)

        return {"status": "Success", "queue_id": queue_id}
