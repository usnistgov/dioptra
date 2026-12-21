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
"""The server-side functions that perform tag endpoint operations."""

from typing import Any

import structlog
from injector import inject
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.unit_of_work import UnitOfWork

LOGGER: BoundLogger = structlog.stdlib.get_logger()


class ResourceTagsService(object):
    """The service methods for managing a specific resource tag."""

    @inject
    def __init__(
        self,
        resource_type: str,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the resource tags service.

        All arguments are provided via dependency injection.

        Args:
            resource_type: The resource table name.
            unit_of_work: The transaction and repository context.
        """
        self._uow = unit_of_work
        self._resource_type = resource_type

    def get(
        self,
        resource_id: int,
        **kwargs,
    ) -> list[models.Tag]:
        """Fetch tags for a resource by resource id.

        Args:
            resource_id: The unique id of the resource.

        Returns:
            The list of tags if the resource is found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the resource is not found and
                `error_if_not_found` is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get tags by resource id", resource_id=resource_id)

        return self._uow.tag_repo.get_resource_tags(resource_id, self._resource_type)

    def append(
        self,
        resource_id: int,
        tag_ids: list[int],
        error_if_not_found: bool = False,
        commit: bool = True,
        **kwargs,
    ) -> list[models.Tag]:
        """Append one or more Tags

        Args:
            resource_id: The unique id of the resource.
            tag_ids: The list of tag ids to append.
            error_if_not_found: If True, raise an error if the resource is not found.
                Defaults to False.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated tag resource object.

        Raises:
            EntityDoesNotExistError: If the resource is not found and
                `error_if_not_found` is True.
            TagDoesNotExistError: If one or more tags are not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=commit):
            tags = self._uow.tag_repo.set_resource_tags(
                resource_id, self._resource_type, tag_ids, append=True
            )
        if commit:
            log.debug("Tags appended successfully", tag_ids=tag_ids)

        return tags

    def modify(
        self,
        resource_id: int,
        tag_ids: list[int],
        error_if_not_found: bool = False,
        commit: bool = True,
        **kwargs,
    ) -> list[models.Tag]:
        """Append one or more Tags

        Args:
            resource_id: The unique id of the resource.
            tag_ids: The list of tag ids to append.
            error_if_not_found: If True, raise an error if the resource is not found.
                Defaults to False.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated tag resource object.

        Raises:
            EntityDoesNotExistError: If the resource is not found and
                `error_if_not_found` is True.
            EntityDoesNotExistError: If one or more tags are not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=commit):
            tags = self._uow.tag_repo.set_resource_tags(
                resource_id, self._resource_type, tag_ids
            )
        if commit:
            log.debug("Tags updated successfully", tag_ids=tag_ids)

        return tags

    def delete(self, resource_id: int, **kwargs) -> dict[str, Any]:
        """Remove tags from a resource.

        Args:
            resource_id: The unique id of the resource.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow():
            tag_ids = self._uow.tag_repo.remove_resource_tags(
                resource_id, self._resource_type
            )
        log.debug("Tags removed", resource_id=resource_id, tag_ids=tag_ids)

        return {"status": "Success", "id": tag_ids}


class ResourceTagsIdService(object):
    """The service methods for managing a specific resource tag."""

    @inject
    def __init__(
        self,
        resource_type: str,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the resource tags service.

        All arguments are provided via dependency injection.

        Args:
            resource_type: The resource table name.
            unit_of_work: The transaction and repository context.
        """
        self._uow = unit_of_work
        self._resource_type = resource_type

    def delete(self, resource_id: int, tag_id, **kwargs) -> dict[str, Any]:
        """Remove a tag from a resource.

        Args:
            resource_id: The unique id of the resource.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow():
            self._uow.tag_repo.remove_resource_tags(
                resource_id, self._resource_type, tag_id
            )
        log.debug("Tag removed", resource_id=resource_id, tag_id=tag_id)

        return {"status": "Success", "id": [tag_id]}


class ResourceIdService(object):
    """The service methods for accessing a specific resource."""

    @inject
    def __init__(self, resource_type: str, unit_of_work: UnitOfWork):
        self._resource_type = resource_type
        self._uow = unit_of_work

    def get(self, resource_id: int, **kwargs) -> models.Resource:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(f"Retrieving {self._resource_type} resource", resource_id=resource_id)

        return self._uow.tag_repo.get_resource(resource_id, self._resource_type)
