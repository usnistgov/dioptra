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
"""The server-side functions that perform plugin endpoint operations."""

from collections.abc import Sequence
from copy import deepcopy
from itertools import chain
from typing import Any

import structlog
from flask_login import current_user
from injector import inject
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.repository.utils.common import DeletionPolicy
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    EntityDoesNotExistError,
)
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


def _plugin_response_data(
    uow: UnitOfWork, plugins: Sequence[models.Plugin]
) -> list[utils.PluginWithFilesDict]:
    """Assemble each selected plugin snapshot with its pinned files and draft status."""
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        {plugin.resource_id for plugin in plugins}, current_user
    )
    return [
        utils.PluginWithFilesDict(
            plugin=plugin,
            plugin_files=plugin.plugin_files,
            has_draft=plugin.resource_id in resource_ids_with_drafts,
        )
        for plugin in plugins
    ]


def _plugin_file_response_data(
    uow: UnitOfWork, plugin: models.Plugin, files: Sequence[models.PluginFile]
) -> list[utils.PluginFileDict]:
    """Assemble file responses with their parent and user-specific draft status."""
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        {file.resource_id for file in files}, current_user
    )
    return [
        utils.PluginFileDict(
            plugin=plugin,
            plugin_file=file,
            has_draft=file.resource_id in resource_ids_with_drafts,
        )
        for file in files
    ]


class PluginDraftServiceBase(DraftServiceBase):
    """Form-ready plugin projection shared by the three draft endpoints."""

    resource_type = EntityType.PLUGIN

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        return {
            "name": draft.payload["resource_data"]["name"],
            "description": draft.payload["resource_data"].get("description"),
            "group": utils.build_group_ref(draft.target_owner),
        }


class PluginDraftsService(PluginDraftServiceBase, DraftsService):
    """List and create plugin drafts."""


class PluginDraftsIdService(PluginDraftServiceBase, DraftsIdService):
    """Read, update, and delete plugin drafts by draft ID."""


class PluginIdDraftService(PluginDraftServiceBase, ResourceDraftService):
    """Manage the current user's modification draft for a plugin."""


class PluginFileDraftServiceBase(DraftServiceBase):
    """Form-ready file content, task references, and parent context for drafts."""

    resource_type = EntityType.PLUGIN_FILE
    base_resource_type = EntityType.PLUGIN

    def get_target_resource(
        self, resource_id: int, base_resource_id: int | None
    ) -> models.Resource:
        parent = self.get_parent_resource(base_resource_id)
        return self._uow.plugin_repo.get_one_file(
            parent.resource_id, resource_id, DeletionPolicy.NOT_DELETED
        ).resource

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        data = draft.payload["resource_data"]
        plugin = self._uow.plugin_repo.get_one(
            draft.payload["base_resource_id"], DeletionPolicy.ANY
        )
        # Projection must not replace the stored write-side IDs with response objects.
        tasks = deepcopy(data.get("tasks") or {})
        parameters = []
        for kind, parameter_fields in (
            ("functions", ("input_params", "output_params")),
            ("artifacts", ("output_params",)),
        ):
            for task in tasks.setdefault(kind, []):
                for field in parameter_fields:
                    parameters.extend(task.setdefault(field, []))
                if kind == "functions":
                    for parameter in task["input_params"]:
                        parameter.setdefault("required", True)
        type_ids = {parameter["parameter_type_id"] for parameter in parameters}
        parameter_types = self._uow.type_repo.get(type_ids, DeletionPolicy.ANY)
        references = {
            parameter_type.resource_id: utils.build_plugin_parameter_type_ref(
                parameter_type
            )
            for parameter_type in parameter_types
        }
        for parameter in parameters:
            type_id = parameter["parameter_type_id"]
            # Missing selections remain identifiable/editable. Omit unknown reference
            # metadata instead of inventing a name or claiming a deletion state.
            parameter["parameter_type"] = references.get(
                type_id,
                {
                    "id": type_id,
                    "url": utils.build_url(f"{utils.PLUGIN_PARAMETER_TYPES}/{type_id}"),
                },
            )
        return {
            "filename": data["filename"],
            "contents": data["contents"],
            "description": data.get("description"),
            "tasks": tasks,
            "plugin": utils.build_plugin_ref(plugin),
            "group": utils.build_group_ref(draft.target_owner),
        }


class PluginFileDraftsService(PluginFileDraftServiceBase, DraftsService):
    """List and create drafts under a plugin."""


class PluginFileDraftsIdService(PluginFileDraftServiceBase, DraftsIdService):
    """Read, update, and delete a file draft within its parent plugin."""


class PluginFileIdDraftService(PluginFileDraftServiceBase, ResourceDraftService):
    """Manage a modification draft for a plugin file."""


class PluginSnapshotsService(ServiceContextService):
    """Read plugin history using the current resource response shape."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.PluginWithFilesDict], int]:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get plugin snapshots", resource_id=resource_id)
        plugins, count = self._uow.plugin_repo.get_snapshots_paged(
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            DeletionPolicy.ANY,
        )
        return _plugin_response_data(self._uow, plugins), count


class PluginSnapshotsIdService(ServiceContextService):
    """Read a specific plugin snapshot, including deleted resources."""

    def get(
        self, resource_id: int, snapshot_id: int, **kwargs
    ) -> utils.PluginWithFilesDict:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin snapshot", resource_id=resource_id, snapshot_id=snapshot_id
        )
        plugin = self._uow.plugin_repo.get_one_snapshot(
            resource_id, snapshot_id, DeletionPolicy.ANY
        )
        return _plugin_response_data(self._uow, [plugin])[0]


class PluginFileSnapshotsService(ServiceContextService):
    """Read file history scoped to historical membership in the parent plugin."""

    def get(
        self,
        parent_resource_id: int,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.PluginFileDict], int]:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin file snapshots",
            plugin_id=parent_resource_id,
            resource_id=resource_id,
        )
        files, count = self._uow.plugin_repo.get_file_snapshots_paged(
            parent_resource_id,
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            DeletionPolicy.ANY,
        )
        plugin = self._uow.plugin_repo.get_one(parent_resource_id, DeletionPolicy.ANY)
        return _plugin_file_response_data(self._uow, plugin, files), count


class PluginFileSnapshotsIdService(ServiceContextService):
    """Read a file snapshot associated with any version of its parent plugin."""

    def get(
        self, parent_resource_id: int, resource_id: int, snapshot_id: int, **kwargs
    ) -> utils.PluginFileDict:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin file snapshot",
            plugin_id=parent_resource_id,
            resource_id=resource_id,
            snapshot_id=snapshot_id,
        )
        file = self._uow.plugin_repo.get_one_file_snapshot(
            parent_resource_id, resource_id, snapshot_id, DeletionPolicy.ANY
        )
        plugin = self._uow.plugin_repo.get_one(parent_resource_id, DeletionPolicy.ANY)
        return _plugin_file_response_data(self._uow, plugin, [file])[0]


class PluginService(ServiceContextService):
    def create(
        self,
        name: str,
        description: str | None,
        group_id: int,
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginWithFilesDict:
        """Create a new plugin.

        Args:
            name: The name of the plugin. The combination of name and group_id must be
                unique.
            description: The description of the plugin.
            group_id: The group that will own the plugin.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created plugin object.

        Raises:
            EntityExistsError: If a plugin with the given name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        group = self._uow.group_repo.get_one(group_id, DeletionPolicy.NOT_DELETED)

        resource = models.Resource(resource_type="plugin", owner=group)
        new_plugin = models.Plugin(
            name=name, description=description, resource=resource, creator=current_user
        )

        with self._uow(commit):
            self._uow.plugin_repo.create(new_plugin)
            self._uow.session.flush()

        log.debug(
            "Plugin registration successful",
            plugin_id=new_plugin.resource_id,
            name=new_plugin.name,
        )

        return _plugin_response_data(self._uow, [new_plugin])[0]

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
    ) -> tuple[list[utils.PluginWithFilesDict], int]:
        """Fetch a list of plugins, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first plugin file to be returned.
            page_length: The maximum number of plugin files to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.
            show_deleted: Boolean indicating whether to include deleted plugins.

        Returns:
            A tuple containing a list of plugin files and the total number of
            plugin files matching the query.

        Raises:
            SearchParseError: If the search string cannot be parsed.
            SortParameterValidationError: If the sort field is invalid.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of plugins")

        search_struct = parse_search_text(search_string) if search_string else []

        deletion_policy = (
            DeletionPolicy.ANY if show_deleted else DeletionPolicy.NOT_DELETED
        )

        plugins, total_num_plugins = self._uow.plugin_repo.get_by_filters_paged(
            group=group_id,
            filters=search_struct,
            page_start=page_index,
            page_length=page_length,
            sort_by=sort_by_string,
            descending=descending,
            deletion_policy=deletion_policy,
        )

        return _plugin_response_data(self._uow, plugins), total_num_plugins


class PluginIdService(object):
    """The service methods for registering and managing plugins by their unique id."""

    @inject
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    def get(self, plugin_id: int, **kwargs) -> utils.PluginWithFilesDict | None:
        """Fetch a plugin by its unique id.

        Args:
            plugin_id: The unique id of the plugin.

        Returns:
            The plugin object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the plugin is not found
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get plugin by id", plugin_id=plugin_id)

        plugin = self._uow.plugin_repo.get(plugin_id, DeletionPolicy.ANY)
        if plugin is None:
            raise EntityDoesNotExistError(EntityType.PLUGIN, plugin_id=plugin_id)

        return _plugin_response_data(self._uow, [plugin])[0]

    def modify(
        self,
        plugin_id: int,
        name: str,
        description: str | None,
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginWithFilesDict | None:
        """Rename a plugin.

        Args:
            plugin_id: The unique id of the plugin.
            name: The new name of the plugin.
            description: The new description of the plugin.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated plugin object.

        Raises:
            EntityDoesNotExistError: If the plugin is not found.
            EntityExistsError: If the plugin name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)
        plugin_files = plugin.plugin_files

        new_plugin = models.Plugin(
            name=name,
            description=description,
            resource=plugin.resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.plugin_repo.create_snapshot(new_plugin)
            self._uow.plugin_repo.associate_plugin_files(new_plugin, plugin_files)
            self._uow.session.flush()

        log.debug(
            "Plugin modification successful",
            plugin_id=plugin_id,
            name=name,
            description=description,
        )

        return _plugin_response_data(self._uow, [new_plugin])[0]

    def delete(self, plugin_id: int, commit: bool = True, **kwargs) -> dict[str, Any]:
        """Delete a plugin.

        Args:
            plugin_id: The unique id of the plugin.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)
        plugin_file_ids = [
            plugin_file.resource_id for plugin_file in plugin.plugin_files
        ]

        with self._uow(commit):
            self._uow.plugin_repo.delete(plugin)

            for plugin_file in plugin.plugin_files:
                self._uow.plugin_repo.delete_file(plugin_file)

        log.debug(
            "Plugin and associated files deleted",
            plugin_id=plugin_id,
            plugin_file_ids=plugin_file_ids,
        )

        return {
            "status": "Success",
            "plugin_id": plugin_id,
            "file_ids": plugin_file_ids,
        }


class PluginIdsService(object):
    """The service methods for registering and managing plugins by their unique id."""

    @inject
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    def get(
        self,
        plugin_ids: list[int],
        **kwargs,
    ) -> list[utils.PluginWithFilesDict]:
        """Fetch plugins by their unique ids.

        Args:
            plugin_ids: The unique ids of the plugins.

        Returns:
            A list of plugin objects.

        Raises:
            EntityDoesNotExistError: If any plugin is not found.
        """

        plugins = self._uow.plugin_repo.get_exact(plugin_ids, DeletionPolicy.ANY)

        resource_ids_with_drafts = self._uow.drafts_repo.has_draft_modifications(
            plugins, current_user
        )

        plugin_dicts = [
            utils.PluginWithFilesDict(
                plugin=plugin,
                plugin_files=plugin.plugin_files,
                has_draft=plugin.resource_id in resource_ids_with_drafts,
            )
            for plugin in plugins
        ]

        return plugin_dicts


class PluginNameService(ServiceContextService):
    """The service methods for managing plugins by their name."""

    def get(self, name: str, group_id: int, **kwargs) -> models.Plugin | None:
        """Fetch a plugin by its name.

        Args:
            name: The name of the plugin.
            group_id: The group id of the plugin.

        Returns:
            The plugin object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the plugin is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get plugin by name", plugin_name=name, group_id=group_id)

        group = self._uow.group_repo.get_one(group_id, DeletionPolicy.NOT_DELETED)
        plugin = self._uow.plugin_repo.get_by_name(
            name, group, DeletionPolicy.NOT_DELETED
        )

        return plugin


class PluginIdFileService(ServiceContextService):
    def create(
        self,
        plugin_id: int,
        filename: str,
        contents: str,
        description: str | None,
        function_tasks: list[dict[str, Any]],
        artifact_tasks: list[dict[str, Any]],
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginFileDict:
        """Creates a new PluginFile object.

        The PluginFile object will belong to the group that owns the plugin associated
        with the PluginFile. The creator will be the current user.

        Args:
            plugin_id: The unique id of the plugin containing the plugin file.
            filename: The name of the plugin file.
            contents: The contents of the plugin file.
            description: The description of the plugin file.
            function_tasks: The function tasks associated with the plugin file.
            artifact_tasks: The artifact tasks associated with the plugin file.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created plugin file object.

        Raises:
            EntityExistsError: If a plugin file with the given filename
                already exists.
        """

        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Create a new plugin file", plugin_id=plugin_id, filename=filename)

        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)

        # a new plugin file creates a new plugin snapshot
        new_plugin = models.Plugin(
            name=plugin.name,
            description=plugin.description,
            resource=plugin.resource,
            creator=current_user,
        )

        resource = models.Resource(
            resource_type=EntityType.PLUGIN_FILE.db_table_name,
            owner=new_plugin.resource.owner,
        )
        new_plugin_file = models.PluginFile(
            filename=filename,
            contents=contents,
            description=description,
            resource=resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.plugin_repo.create_snapshot(new_plugin)
            self._uow.plugin_repo.create_file(new_plugin_file, plugin_id=plugin_id)
            # Association lookup needs IDs even when the parent's files are cached.
            self._uow.session.flush()

            new_plugin_files = list(plugin.plugin_files) + [new_plugin_file]
            self._uow.plugin_repo.associate_plugin_files(new_plugin, new_plugin_files)

            type_ids = _get_referenced_parameter_types(function_tasks, artifact_tasks)
            types = self._uow.type_repo.get_exact(type_ids, DeletionPolicy.NOT_DELETED)
            self._uow.plugin_repo.add_plugin_tasks(
                function_tasks,
                artifact_tasks,
                new_plugin_file,
                list(types),
            )
            self._uow.session.flush()

        log.debug(
            "Plugin file registration successful",
            plugin_file_id=new_plugin_file.resource_id,
            filename=new_plugin_file.filename,
        )

        return _plugin_file_response_data(self._uow, new_plugin, [new_plugin_file])[0]

    def get(
        self,
        plugin_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        show_deleted: bool = False,
        **kwargs,
    ) -> tuple[list[utils.PluginFileDict], int]:
        """Fetch a list of plugin files associated with a plugin, optionally
        filtering by search string and paging parameters.

        Args:
            plugin_id: A plugin ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of plugins to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.
            show_deleted: Boolean indicating whether to include deleted plugin files.

        Returns:
            A tuple containing a list of plugins and the total number of plugins
            matching the query.

        Raises:
            SearchParseError: If the search string cannot be parsed.
            SortParameterValidationError: If the sort field is invalid.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get list of plugin files",
            plugin_id=plugin_id,
            search_string=search_string,
            page_index=page_index,
            page_length=page_length,
        )

        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.ANY)

        search_struct = parse_search_text(search_string) if search_string else []

        log.debug(
            "Get list of plugin files calling repo",
            plugin_id=plugin_id,
            search_string=search_string,
            filters_count=len(search_struct),
        )

        deletion_policy = (
            DeletionPolicy.ANY if show_deleted else DeletionPolicy.NOT_DELETED
        )

        plugin_files, total_num_plugin_files = (
            self._uow.plugin_repo.get_by_filters_paged_files(
                plugin=plugin_id,
                filters=search_struct,
                page_start=page_index,
                page_length=page_length,
                sort_by=sort_by_string,
                descending=descending,
                deletion_policy=deletion_policy,
            )
        )

        return (
            _plugin_file_response_data(self._uow, plugin, plugin_files),
            total_num_plugin_files,
        )

    def delete(self, plugin_id: int, **kwargs) -> dict[str, Any]:
        """Deletes all plugin files associated with a plugin.

        Args:
            plugin_id: The unique id of the plugin.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)
        plugin_file_ids = [file.resource_id for file in plugin.plugin_files]

        with self._uow():
            for plugin_file in plugin.plugin_files:
                self._uow.plugin_repo.delete_file(plugin_file)

        log.debug(
            "Plugin files deleted",
            plugin_id=plugin_id,
            num_plugin_files=len(plugin.plugin_files),
        )

        return {"status": "Success", "id": plugin_file_ids}


class PluginIdSnapshotIdService(ServiceContextService):
    def get(self, plugin_id: int, plugin_snapshot_id: int, **kwargs) -> models.Plugin:
        """Get a plugin by resource ID and snapshot ID.

        Args:
            plugin_id: The plugin resource ID.
            plugin_snapshot_id: The plugin snapshot ID.

        Returns:
            The plugin.

        Raises:
            EntityDoesNotExistError: If the plugin is not found
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "get plugin snapshot",
            resource_id=plugin_id,
            resource_snapshot_id=plugin_snapshot_id,
        )

        return self._uow.plugin_repo.get_one_snapshot(
            plugin_id, plugin_snapshot_id, DeletionPolicy.ANY
        )


class PluginIdFileIdService(ServiceContextService):
    def get(
        self,
        plugin_id: int,
        plugin_file_id: int,
        **kwargs,
    ) -> utils.PluginFileDict | None:
        """Fetch a plugin file by its unique id.

        Args:
            plugin_id: The unique id of the plugin containing the plugin file.
            plugin_file_id: The unique id of the plugin file.

        Returns:
            The plugin file object.

        Raises:
            EntityDoesNotExistError: If the plugin or plugin file is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get plugin file by id", plugin_id=plugin_id, plugin_file_id=plugin_file_id
        )

        plugin_file = self._uow.plugin_repo.get_one_file(
            plugin_id, plugin_file_id, DeletionPolicy.ANY
        )
        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.ANY)

        return _plugin_file_response_data(self._uow, plugin, [plugin_file])[0]

    def modify(
        self,
        plugin_id: int,
        plugin_file_id: int,
        filename: str,
        contents: str,
        description: str,
        function_tasks: list[dict[str, Any]],
        artifact_tasks: list[dict[str, Any]],
        commit: bool = True,
        **kwargs,
    ) -> utils.PluginFileDict | None:
        """Modify a plugin file.

        Args:
            plugin_id: The unique id of the plugin.
            plugin_file_id: The unique id of the plugin file.
            filename: The updated filename of the plugin file.
            contents: The updated contents of the plugin file.
            description: The updated description of the plugin file.
            function_tasks: The updated function tasks associated with the plugin file.
            artifact_tasks: The updated artifact tasks associated with the plugin file.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated plugin file object.

        Raises:
            EntityDoesNotExistError: If the plugin or plugin file is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin_file = self._uow.plugin_repo.get_one_file(
            plugin_id, plugin_file_id, DeletionPolicy.NOT_DELETED
        )
        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)

        # a modification to a plugin file creates a new plugin snapshot
        new_plugin = models.Plugin(
            name=plugin.name,
            description=plugin.description,
            resource=plugin.resource,
            creator=current_user,
        )

        updated_plugin_file = models.PluginFile(
            filename=filename,
            contents=contents,
            description=description,
            resource=plugin_file.resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.plugin_repo.create_snapshot(new_plugin)
            self._uow.plugin_repo.create_file_snapshot(
                updated_plugin_file, plugin_id=plugin_id
            )
            self._uow.session.flush()

            new_plugin_files = {
                plugin_file.resource_id: plugin_file
                for plugin_file in plugin.plugin_files
            }
            new_plugin_files[updated_plugin_file.resource_id] = updated_plugin_file
            self._uow.plugin_repo.associate_plugin_files(
                new_plugin, list(new_plugin_files.values())
            )

            type_ids = _get_referenced_parameter_types(function_tasks, artifact_tasks)
            types = self._uow.type_repo.get_exact(type_ids, DeletionPolicy.NOT_DELETED)
            self._uow.plugin_repo.add_plugin_tasks(
                function_tasks,
                artifact_tasks,
                updated_plugin_file,
                list(types),
            )
            self._uow.session.flush()

        log.debug(
            "Plugin file modification successful",
            plugin_file_id=updated_plugin_file.resource_id,
            filename=updated_plugin_file.filename,
        )

        return _plugin_file_response_data(self._uow, new_plugin, [updated_plugin_file])[
            0
        ]

    def delete(self, plugin_id: int, plugin_file_id: int, **kwargs) -> dict[str, Any]:
        """Deletes a plugin file.

        Args:
            plugin_id: The unique id of the plugin.
            plugin_file_id: The unique id of the plugin file.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        plugin_file = self._uow.plugin_repo.get_one_file(
            plugin_id, plugin_file_id, DeletionPolicy.NOT_DELETED
        )
        plugin = self._uow.plugin_repo.get_one(plugin_id, DeletionPolicy.NOT_DELETED)

        new_plugin = models.Plugin(
            name=plugin.name,
            description=plugin.description,
            resource=plugin.resource,
            creator=current_user,
        )
        new_plugin_files = [
            existing_plugin_file
            for existing_plugin_file in plugin.plugin_files
            if existing_plugin_file.resource_id != plugin_file_id
        ]

        with self._uow():
            self._uow.plugin_repo.create_snapshot(new_plugin)
            self._uow.plugin_repo.associate_plugin_files(new_plugin, new_plugin_files)
            self._uow.plugin_repo.delete_file(plugin_file)

        log.debug("Plugin file deleted", plugin_id=plugin_id)
        return {"status": "Success", "id": [plugin_file_id]}


def _get_referenced_parameter_types(
    function_tasks: list[dict[str, Any]],
    artifact_tasks: list[dict[str, Any]],
) -> list[int]:
    return list(
        dict.fromkeys(
            chain(
                [
                    param["parameter_type_id"]
                    for task in function_tasks
                    for param in chain(task["input_params"], task["output_params"])
                ],
                [
                    param["parameter_type_id"]
                    for task in artifact_tasks
                    for param in task["output_params"]
                ],
            )
        )
    )
