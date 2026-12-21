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
from flask_login import current_user
from injector import inject
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    EntityDoesNotExistError,
)
from dioptra.restapi.v1.entity_types import EntityType

LOGGER: BoundLogger = structlog.stdlib.get_logger()


class TagService(object):
    """The service methods for registering and managing tags by their unique id."""

    @inject
    def __init__(
        self,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the tag service.

        All arguments are provided via dependency injection.

        Args:
            unit_of_work: The transaction and repository context.
        """
        self._uow = unit_of_work

    def create(
        self,
        name: str,
        group_id: int,
        commit: bool = True,
        **kwargs,
    ) -> models.Tag:
        """Create a new tag.

        Args:
            name: The name of the tag. The combination of name and group_id must be
                unique.
            description: The description of the tag.
            group_id: The group that will own the tag.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created tag object.

        Raises:
            EntityExistsError: If a tag with the given name already exists.
            EntityDoesNotExistError: If the group with the provided ID does not exist.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=commit):
            new_tag = self._uow.tag_repo.create(name, group_id, current_user)
        if commit:
            log.debug(
                "Tag creation successful", tag_id=new_tag.tag_id, name=new_tag.name
            )

        return new_tag

    def get(
        self,
        group_id: int | None,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        **kwargs,
    ) -> tuple[list[models.Tag], int]:
        """Fetch a list of tags, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of tags to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of tags and the total number of tags matching
            the query.

        Raises:
            BackendDatabaseError: If the database query returns a None when counting
                the number of tags.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of tags")

        return self._uow.tag_repo.get_by_filters_paged(
            group_id, search_string, page_index, page_length, sort_by_string, descending
        )


class TagIdService(object):
    """The service methods for registering and managing tags by their unique id."""

    @inject
    def __init__(
        self,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the tag id service.

        All arguments are provided via dependency injection.

        Args:
            unit_of_work: A UnitOfWork object.
        """
        self._uow = unit_of_work

    def get(
        self,
        tag_id: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> models.Tag | None:
        """Fetch a tag by its unique id.

        Args:
            tag_id: The unique id of the tag.
            error_if_not_found: If True, raise an error if the tag is not found.
                Defaults to False.

        Returns:
            The tag object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the tag is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get tag by id", tag_id=tag_id)

        try:
            return self._uow.tag_repo.get_one(tag_id)
        except EntityDoesNotExistError:
            if error_if_not_found:
                raise
            return None

    def modify(
        self,
        tag_id: int,
        name: str,
        error_if_not_found: bool = False,
        commit: bool = True,
        **kwargs,
    ) -> models.Tag | None:
        """Modify a tag.

        Args:
            tag_id: The unique id of the tag.
            name: The new name of the tag.
            description: The new description of the tag.
            error_if_not_found: If True, raise an error if the group is not found.
                Defaults to False.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated tag object.

        Raises:
            EntityDoesNotExistError: If the tag is not found and `error_if_not_found`
                is True.
            EntityExistsError: If the tag name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        tag = self.get(tag_id, error_if_not_found=error_if_not_found, log=log)

        if tag is None:
            return None

        with self._uow(commit=commit):
            tag = self._uow.tag_repo.update(tag_id, name)
        if commit:
            log.debug(
                "Tag modification successful",
                tag_id=tag_id,
                name=name,
            )

        return tag

    def delete(
        self,
        tag_id: int,
        **kwargs,
    ) -> dict[str, Any]:
        """Delete a tag by its unique id.

        Args:
            tag_id: The unique id of the tag.

        Returns:
            The tag object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the tag is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get tag by id", tag_id=tag_id)

        with self._uow():
            self._uow.tag_repo.delete(tag_id)
        log.debug("Tag deleted", tag_id=tag_id)

        return {"status": "Success", "id": [tag_id]}


class TagIdResourcesService(object):
    """The service methods for retrieving resources with a given Tag."""

    @inject
    def __init__(
        self,
        unit_of_work: UnitOfWork,
    ) -> None:
        """Initialize the tag id service.

        All arguments are provided via dependency injection.

        Args:
            unit_of_work: The transaction and repository context.
        """
        self._uow = unit_of_work

    def get(
        self,
        tag_id: int,
        resource_type: str | None,
        page_index: int,
        page_length: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> tuple[list[models.Resource], int] | None:
        """Fetch a list of resources with the Tag.

        Args:
            tag_id: The unique id of the tag.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of tags to be returned.
            error_if_not_found: If True, raise an error if the tag is not found.
                Defaults to False.

        Returns:
            The tag object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the tag is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get tag by id", tag_id=tag_id)

        try:
            return self._uow.tag_repo.get_resources(
                tag_id, resource_type, page_index, page_length
            )
        except EntityDoesNotExistError:
            if error_if_not_found:
                raise
            return None


class TagNameService(object):
    """The service methods for managing tags by their name."""

    @inject
    def __init__(self, unit_of_work: UnitOfWork):
        self._uow = unit_of_work

    def get(
        self,
        name: str,
        group_id: int,
        error_if_not_found: bool = False,
        **kwargs,
    ) -> models.Tag | None:
        """Fetch a tag by its name.

        Args:
            name: The name of the tag.
            group_id: The the group id of the tag.
            error_if_not_found: If True, raise an error if the tag is not found.
                Defaults to False.

        Returns:
            The tag object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the tag is not found and `error_if_not_found`
                is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get tag by name", tag_name=name, group_id=group_id)

        tag = self._uow.tag_repo.get_by_name(name, group_id)

        if tag is None:
            if error_if_not_found:
                raise EntityDoesNotExistError(
                    EntityType.TAG, name=name, group_id=group_id
                )

            return None

        return tag
