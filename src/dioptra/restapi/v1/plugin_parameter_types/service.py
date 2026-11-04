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
"""The server-side functions that perform plugin parameter type endpoint operations."""

from collections.abc import Sequence
from typing import Any

import structlog
from flask_login import current_user
from injector import inject
from structlog.stdlib import BoundLogger

import dioptra.restapi.db.repository.utils as repoutils
from dioptra.restapi.db import models
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    DraftResourceModificationsCommitError,
    InconsistentBuiltinPluginParameterTypesError,
    PluginParameterTypeMatchesBuiltinTypeError,
)
from dioptra.restapi.service_context import ServiceContext, ServiceContextService
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.shared.drafts.service import (
    DraftServiceBase,
    DraftsIdService,
    DraftsService,
    ResourceDraftService,
)
from dioptra.restapi.v1.shared.search_parser import parse_search_text
from dioptra.restapi.v1.workflows.schema import (
    ResourceImportResolveNameConflictsStrategy,
)
from dioptra.task_engine.type_registry import BUILTIN_TYPES

LOGGER: BoundLogger = structlog.stdlib.get_logger()


def _plugin_parameter_type_response_data(
    uow: UnitOfWork, types: Sequence[models.PluginTaskParameterType]
) -> list[utils.PluginParameterTypeDict]:
    """Assemble builder inputs without collapsing snapshots of the same resource."""
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        {type_.resource_id for type_ in types}, current_user
    )
    return [
        utils.PluginParameterTypeDict(
            plugin_task_parameter_type=type_,
            has_draft=type_.resource_id in resource_ids_with_drafts,
        )
        for type_ in types
    ]


class PluginParameterTypeDraftServiceBase(DraftServiceBase):
    """Form-ready parameter type projection shared by the draft endpoints."""

    resource_type = EntityType.PLUGIN_TASK_PARAMETER_TYPE

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        return {
            "name": draft.payload["resource_data"]["name"],
            "description": draft.payload["resource_data"].get("description"),
            "structure": draft.payload["resource_data"].get("structure"),
            "group": utils.build_group_ref(draft.target_owner),
        }


class PluginParameterTypeDraftsService(
    PluginParameterTypeDraftServiceBase, DraftsService
):
    """List and create parameter type drafts."""


class PluginParameterTypeDraftsIdService(
    PluginParameterTypeDraftServiceBase, DraftsIdService
):
    """Read, update, and delete parameter type drafts by draft ID."""


class PluginParameterTypeIdDraftService(
    PluginParameterTypeDraftServiceBase, ResourceDraftService
):
    """Manage the current user's modification draft for a parameter type."""


class PluginParameterTypeDraftCommitService(ServiceContextService):
    """Apply a parameter type draft using the normal resource write services."""

    @inject
    def __init__(
        self,
        context: ServiceContext,
        create_service: "PluginParameterTypeService",
        modify_service: "PluginParameterTypeIdService",
    ) -> None:
        super().__init__(context)
        self._create_service = create_service
        self._modify_service = modify_service

    def commit_draft(
        self, draft: models.DraftResource, **kwargs
    ) -> models.PluginTaskParameterType:
        """Check the saved base and apply the payload; the workflow deletes the draft."""
        data = draft.payload["resource_data"]
        with self._uow():
            resource_id = draft.payload["resource_id"]
            if resource_id is None:
                result = self._create_service.create(
                    name=data["name"],
                    description=data.get("description"),
                    structure=data.get("structure"),
                    group_id=draft.group_id,
                    **kwargs,
                )
            else:
                current = self._uow.type_repo.get_one(
                    resource_id, repoutils.DeletionPolicy.NOT_DELETED
                )
                base = self._uow.type_repo.get_one_snapshot(
                    resource_id,
                    draft.payload["resource_snapshot_id"],
                    repoutils.DeletionPolicy.NOT_DELETED,
                )
                if base.resource_snapshot_id != current.resource_snapshot_id:
                    raise DraftResourceModificationsCommitError(
                        resource_type=draft.resource_type,
                        resource_id=resource_id,
                        draft=draft,
                        base_snapshot=base,
                        curr_snapshot=current,
                    )
                result = self._modify_service.modify(
                    plugin_parameter_type_id=resource_id,
                    name=data["name"],
                    description=data.get("description"),
                    structure=data.get("structure"),
                    group_id=draft.group_id,
                    **kwargs,
                )
        return result["plugin_task_parameter_type"]


class PluginParameterTypeImportService(ServiceContextService):
    """Apply one import definition using the normal resource write services."""

    @inject
    def __init__(
        self,
        context: ServiceContext,
        create_service: "PluginParameterTypeService",
        modify_service: "PluginParameterTypeIdService",
        name_service: "PluginParameterTypeNameService",
    ) -> None:
        super().__init__(context)
        self._create_service = create_service
        self._modify_service = modify_service
        self._name_service = name_service

    def import_resource(
        self,
        definition: dict[str, Any],
        group_id: int,
        conflict_strategy: ResourceImportResolveNameConflictsStrategy,
        **kwargs,
    ) -> models.PluginTaskParameterType:
        """Resolve name conflicts within the enclosing import transaction."""
        with self._uow():
            existing = None
            if conflict_strategy != ResourceImportResolveNameConflictsStrategy.FAIL:
                existing = self._name_service.get(
                    definition["name"], group_id=group_id, **kwargs
                )
            fields = {
                "name": definition["name"],
                "description": definition.get("description"),
                "structure": definition.get("structure"),
                "group_id": group_id,
            }
            if (
                existing
                and conflict_strategy
                == ResourceImportResolveNameConflictsStrategy.UPDATE
            ):
                result = self._modify_service.modify(
                    plugin_parameter_type_id=existing.resource_id, **fields, **kwargs
                )
            else:
                if existing:
                    self._modify_service.delete(existing.resource_id, **kwargs)
                    self._uow.session.flush()
                result = self._create_service.create(**fields, **kwargs)
        return result["plugin_task_parameter_type"]


class PluginParameterTypeSnapshotsService(ServiceContextService):
    """Read parameter type history using the current resource response shape."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.PluginParameterTypeDict], int]:
        """Get history, including deleted resources, or raise if missing."""
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get plugin parameter type snapshots", resource_id=resource_id)
        types, count = self._uow.type_repo.get_snapshots_paged(
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            repoutils.DeletionPolicy.ANY,
        )
        return _plugin_parameter_type_response_data(self._uow, types), count


class PluginParameterTypeSnapshotsIdService(ServiceContextService):
    """Read a parameter type snapshot using the current resource response shape."""

    def get(
        self, resource_id: int, snapshot_id: int, **kwargs
    ) -> utils.PluginParameterTypeDict:
        """Get a snapshot, including deleted resources, or raise if missing."""
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin parameter type snapshot",
            resource_id=resource_id,
            snapshot_id=snapshot_id,
        )
        type_ = self._uow.type_repo.get_one_snapshot(
            resource_id, snapshot_id, repoutils.DeletionPolicy.ANY
        )
        return _plugin_parameter_type_response_data(self._uow, [type_])[0]


class PluginParameterTypeService(ServiceContextService):
    """The service methods for registering and managing plugin parameter types
    by their unique id."""

    def create(
        self,
        name: str,
        structure: dict[str, Any] | None,
        description: str | None,
        group_id: int,
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginParameterTypeDict:
        """Create a new plugin parameter type.

        Args:
            name: The name of the plugin parameter type. The combination of
                name and group_id must be unique. The name also cannot match
                any built-in types.
            structure: Optional JSON-type field for further constraining a
                type's structure.
            description: The description of the plugin parameter type.
            group_id: The group that will own the plugin parameter type.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created plugin parameter type object.

        Raises:
            PluginParameterTypeMatchesBuiltinTypeError: If the plugin parameter
                type name matches a built-in type.
            EntityExistsError: If a plugin parameter type with the given name already
                exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        if name.strip().lower() in BUILTIN_TYPES:
            log.debug(
                "Plugin Parameter Type name matches a built-in type",
                name=name,
                normalized_name=name.strip().lower(),
            )
            raise PluginParameterTypeMatchesBuiltinTypeError

        group = self._uow.group_repo.get_one(
            group_id, repoutils.DeletionPolicy.NOT_DELETED
        )

        resource = models.Resource(
            resource_type=EntityType.PLUGIN_TASK_PARAMETER_TYPE.db_table_name,
            owner=group,
        )
        new_plugin_parameter_type = models.PluginTaskParameterType(
            name=name,
            structure=structure,
            description=description,
            resource=resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.type_repo.create(new_plugin_parameter_type)
            # Draft workflows defer committing, but response assembly needs IDs.
            self._uow.session.flush()

        if commit:
            log.debug(
                "Plugin Parameter Type registration successful",
                plugin_parameter_type_id=new_plugin_parameter_type.resource_id,
                name=new_plugin_parameter_type.name,
            )

        return _plugin_parameter_type_response_data(
            self._uow, [new_plugin_parameter_type]
        )[0]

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
    ) -> tuple[list[utils.PluginParameterTypeDict], int]:
        """Fetch a list of plugin parameter types, optionally filtering by
        search string and paging parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of plugin parameter types to be
                returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of plugin parameter types and the total
            number of plugin parameter types matching the query.

        Raises:
            SearchNotImplementedError: If a search string is provided.
            BackendDatabaseError: If the database query returns a None when
                counting the number of plugin parameter types.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of plugin parameter types")

        search_struct = parse_search_text(search_string)

        types, total_num_types = self._uow.type_repo.get_by_filters_paged(
            group_id,
            search_struct,
            page_index,
            page_length,
            sort_by_string,
            descending,
            repoutils.DeletionPolicy.ANY
            if show_deleted
            else repoutils.DeletionPolicy.NOT_DELETED,
        )

        return _plugin_parameter_type_response_data(self._uow, types), total_num_types


class PluginParameterTypeIdService(ServiceContextService):
    """The service methods for registering and managing plugin parameter type
    by their unique id."""

    def get(
        self,
        plugin_parameter_type_id: int,
        **kwargs,
    ) -> utils.PluginParameterTypeDict:
        """Fetch a plugin parameter type by its unique id.

        Args:
            plugin_parameter_type_id: The unique id of the plugin parameter
                type.

        Returns:
            The plugin parameter type response data, including deleted resources.

        Raises:
            EntityDoesNotExistError: If the plugin parameter type is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin parameter type by id",
            plugin_parameter_type_id=plugin_parameter_type_id,
        )

        plugin_parameter_type = self._uow.type_repo.get_one(
            plugin_parameter_type_id, repoutils.DeletionPolicy.ANY
        )

        return _plugin_parameter_type_response_data(self._uow, [plugin_parameter_type])[
            0
        ]

    def modify(
        self,
        plugin_parameter_type_id: int,
        name: str,
        structure: dict[str, Any] | None,
        description: str | None,
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginParameterTypeDict:
        """Modify a plugin parameter type.

        Args:
            plugin_parameter_type_id: The unique id of the plugin parameter
                type.
            name: The new name of the plugin parameter type.
            structure: Optional JSON-type field for further constraining a
                type's structure.
            description: The new description of the plugin parameter type.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated plugin parameter type object.

        Raises:
            EntityDoesNotExistError: If the plugin parameter type is not found.
            EntityDeletedError: If the plugin parameter type is deleted.
            EntityExistsError: If the plugin parameter type
                name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin_parameter_type = self._uow.type_repo.get_one(
            plugin_parameter_type_id, repoutils.DeletionPolicy.NOT_DELETED
        )

        if name.strip().lower() in BUILTIN_TYPES:
            log.debug(
                "Plugin Parameter Type name matches a built-in type",
                name=name,
                normalized_name=name.strip().lower(),
            )
            raise PluginParameterTypeMatchesBuiltinTypeError

        new_plugin_parameter_type = models.PluginTaskParameterType(
            name=name,
            structure=structure,
            description=description,
            resource=plugin_parameter_type.resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.type_repo.create_snapshot(new_plugin_parameter_type)
            self._uow.session.flush()

        if commit:
            log.debug(
                "Plugin Parameter Type modification successful",
                plugin_parameter_type_id=plugin_parameter_type_id,
                name=name,
                structure=structure,
                description=description,
            )

        return _plugin_parameter_type_response_data(
            self._uow, [new_plugin_parameter_type]
        )[0]

    def delete(
        self, plugin_parameter_type_id: int, commit: bool = True, **kwargs
    ) -> dict[str, Any]:
        """Delete a plugin parameter type.

        Args:
            plugin_parameter_type_id: The unique id of the plugin parameter type.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        with self._uow(commit):
            self._uow.type_repo.delete(plugin_parameter_type_id)

        log.debug(
            "Plugin Parameter Type deleted",
            plugin_parameter_type_id=plugin_parameter_type_id,
        )

        return {
            "status": "Success",
            "id": [plugin_parameter_type_id],
        }


class PluginParameterTypeNameService(ServiceContextService):
    """The service methods for managing plugin parameter types by their name."""

    def get(
        self,
        name: str,
        group_id: int,
        **kwargs,
    ) -> models.PluginTaskParameterType | None:
        """Fetch a plugin parameter type by its name.

        Args:
            name: The name of the plugin parameter type.
            group_id: The the group id of the plugin parameter type.
        Returns:
            The plugin parameter type object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the given group does not exist.
            EntityDeletedError: If the given group is deleted.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin parameter type by name",
            plugin_parameter_type_name=name,
            group_id=group_id,
        )

        plugin_parameter_type = self._uow.type_repo.get_by_name(
            name, group_id, repoutils.DeletionPolicy.NOT_DELETED
        )

        if plugin_parameter_type is None:
            return None

        return plugin_parameter_type


class BuiltinPluginParameterTypeService(ServiceContextService):
    """The service methods for registering the built-in plugin parameter types"""

    def get(
        self,
        group_id: int,
        **kwargs,
    ) -> list[models.PluginTaskParameterType]:
        """Fetch a list of builtin plugin parameter types.

        Args:
            group_id: The group id of the plugin parameter type.
        Returns:
            The plugin parameter type object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the given group does not exist.
            EntityDeletedError: If the given group is deleted.
            InconsistentBuiltinPluginParameterTypesError: If the number of
                builtin types in the database does not match the number of
                builtin types declared in the code.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get builtin plugin parameter types",
            group_id=group_id,
        )

        builtin_types = self._uow.type_repo.get_by_name(
            BUILTIN_TYPES,
            group_id,
            repoutils.DeletionPolicy.NOT_DELETED,
        )

        if len(BUILTIN_TYPES) != len(builtin_types):
            retrieved_names = {param_type.name for param_type in builtin_types}
            missing_names = BUILTIN_TYPES.keys() - retrieved_names
            extra_names = retrieved_names - BUILTIN_TYPES.keys()
            raise InconsistentBuiltinPluginParameterTypesError(
                missing_names=missing_names,
                extra_names=extra_names,
            )

        return list(builtin_types)

    def create_all(
        self,
        user: models.User,
        group: models.Group,
        commit: bool = True,
        **kwargs,
    ) -> list[utils.PluginParameterTypeDict]:
        """Create all built-in plugin parameter types in a given group.

        Args:
            user: The user that is creating the built-in plugin parameter types.
            group: The group that will own the registered built-in plugin parameter
                types.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            A list of the newly registered built-in plugin parameter types.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        new_builtin_parameter_types = []
        with self._uow(commit):
            for builtin_type_name in BUILTIN_TYPES:
                type_ = models.PluginTaskParameterType(
                    None,
                    models.Resource("plugin_task_parameter_type", group),
                    user,
                    builtin_type_name,
                    None,
                )

                self._uow.type_repo.create(type_, {repoutils.ResourceLockType.READONLY})

                new_builtin_parameter_types.append(type_)

        if commit:
            log.debug(
                "Built-in Plugin Parameter Types registration successful",
                builtin_parameter_type_ids=[
                    x.resource_id for x in new_builtin_parameter_types
                ],
            )

        return [
            utils.PluginParameterTypeDict(
                plugin_task_parameter_type=new_builtin_parameter_type, has_draft=False
            )
            for new_builtin_parameter_type in new_builtin_parameter_types
        ]
