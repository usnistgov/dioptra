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
"""
The plugins repository: data operations related to plugins and plugin files
"""

from collections.abc import Callable, Iterable, Sequence
from itertools import chain
from typing import Any, Final, overload

import sqlalchemy as sa
from sqlalchemy.orm import aliased

import dioptra.restapi.db.repository.utils as utils
from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    CollectionVisibility,
    GroupTarget,
    RelatedResourcesTarget,
    ResourceTarget,
    SnapshotTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db import models as m
from dioptra.restapi.db.models import Group, Plugin, PluginFile, Resource, Tag
from dioptra.restapi.db.models.plugins import PluginTaskParameterType
from dioptra.restapi.db.repository.visibility import resource_visibility
from dioptra.restapi.errors import (
    DioptraError,
    EntityDoesNotExistError,
    EntityRelationshipDoesNotExistError,
    InputParameterNotUniqueError,
    PluginTaskDoesNotExistError,
)
from dioptra.restapi.utils import find_non_unique
from dioptra.restapi.v1.entity_types import EntityType


class PluginRepository:
    SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
        "name": lambda x: Plugin.name.like(x, escape="/"),
        "description": lambda x: Plugin.description.like(x, escape="/"),
        "tag": lambda x: Plugin.tags.any(Tag.name.like(x, escape="/")),
    }

    SORTABLE_FIELDS: Final[dict[str, Any]] = {
        "name": Plugin.name,
        "createdOn": Plugin.created_on,
        "lastModifiedOn": Resource.last_modified_on,
        "description": Plugin.description,
    }

    FILE_SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
        "filename": lambda x: PluginFile.filename.like(x, escape="/"),
        "description": lambda x: PluginFile.description.like(x, escape="/"),
        "contents": lambda x: PluginFile.contents.like(x, escape="/"),
        "tag": lambda x: PluginFile.tags.any(Tag.name.like(x, escape="/")),
    }

    FILE_SORTABLE_FIELDS: Final[dict[str, Any]] = {
        "filename": PluginFile.filename,
        "createdOn": PluginFile.created_on,
        "lastModifiedOn": Resource.last_modified_on,
        "description": PluginFile.description,
    }

    def __init__(self, session: utils.CompatibleSession[utils.S]):
        self.session = session

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_snapshot_selection(self, snapshot_id: int) -> sa.Row[tuple[Plugin, int]]:
        """Return a visible plugin snapshot and its resource's latest snapshot ID."""
        selection = self.session.execute(
            sa.select(Plugin, Resource.latest_snapshot_id)
            .join(Resource)
            .where(
                Plugin.resource_snapshot_id == snapshot_id,
                resource_visibility(self.session, Plugin.resource_id),
            )
        ).first()
        if selection is None:
            raise EntityDoesNotExistError(
                EntityType.PLUGIN, plugin_snapshot_id=snapshot_id
            )
        utils.assert_resource_exists(
            self.session, selection[0].resource, utils.DeletionPolicy.NOT_DELETED
        )
        return selection

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_files_for_snapshots(
        self, plugin_snapshot_ids: Iterable[int]
    ) -> list[m.PluginPluginFile]:
        """Return visible file associations for visible plugin snapshots.

        Reject multiple selected snapshots of the same plugin resource.
        """
        plugins = self.session.scalars(
            sa.select(Plugin).where(
                Plugin.resource_snapshot_id.in_(tuple(plugin_snapshot_ids)),
                resource_visibility(self.session, Plugin.resource_id),
            )
        ).all()
        seen = {}
        files = []
        for plugin in plugins:
            if plugin.resource_id in seen:
                raise DioptraError(
                    f"Two plugin snapshot IDs, {plugin.resource_snapshot_id} and "
                    f"{seen[plugin.resource_id]}, point to the same resource ID "
                    f"{plugin.resource_id}. Only one snapshot ID per resource ID is allowed."
                )
            seen[plugin.resource_id] = plugin.resource_snapshot_id
            files.extend(
                self.session.scalars(
                    sa.select(m.PluginPluginFile)
                    .join(
                        PluginFile,
                        PluginFile.resource_snapshot_id
                        == m.PluginPluginFile.plugin_file_resource_snapshot_id,
                    )
                    .where(
                        m.PluginPluginFile.plugin_resource_snapshot_id
                        == plugin.resource_snapshot_id,
                        resource_visibility(self.session, PluginFile.resource_id),
                    )
                ).unique()
            )
        return files

    @authorize(Action.CREATE, target=GroupTarget("plugin"))
    def create(self, plugin: Plugin):
        """
        Create a new plugin resource. This creates both the resource and
        the initial snapshot.

        Args:
            plugin: The plugin to create

        Raises:
            EntityExistsError: if the plugin resource or snapshot already
                exists, or the plugin name collides with another plugin
                in the same group
            EntityDoesNotExistError: if any child plugin file doesn't exist, or
                the group owner or user creator do not exist
            EntityDeletedError: if the plugin, its creator, or its group
                owner is deleted, or if all plugin files exist but some
                are deleted
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "plugin"
        """
        utils.assert_can_create_resource(self.session, plugin, EntityType.PLUGIN)
        utils.assert_resource_name_available(self.session, plugin)

        self.session.add(plugin)

    @authorize(Action.UPDATE, target=ResourceTarget("plugin"))
    def create_snapshot(
        self, plugin: Plugin, plugin_files: Sequence[PluginFile] | None = None
    ) -> None:
        """
        Create a new plugin snapshot with its complete set of file bindings.

        Args:
            plugin: A Plugin object with the desired snapshot settings
            plugin_files: Exact file snapshots to bind. If omitted, preserve the
                latest plugin snapshot's bindings. Pass an empty sequence to
                create a snapshot with no files.

        Raises:
            EntityDoesNotExistError: if the plugin resource or snapshot
                creator user does not exist
            EntityExistsError: if the snapshot already exists, or this new
                snapshot's plugin name collides with another plugin in
                the same group
            EntityDeletedError: if the plugin resource or snapshot creator
                user is deleted
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "plugin"
        """
        utils.assert_can_create_snapshot(self.session, plugin, EntityType.PLUGIN)
        utils.assert_snapshot_name_available(self.session, plugin)

        if plugin_files is None:
            current = self.get_one(
                plugin.resource.resource_id, utils.DeletionPolicy.NOT_DELETED
            )
            plugin_files = list(current.plugin_files)
        self.session.add(plugin)
        for file in plugin_files:
            self.session.add(m.PluginPluginFile(plugin=plugin, plugin_file=file))

    @overload
    def get(
        self,
        resource_ids: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Plugin | None: ...

    @overload
    def get(
        self,
        resource_ids: Iterable[int],
        deletion_policy: utils.DeletionPolicy,
    ) -> Sequence[Plugin]: ...

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get(
        self,
        resource_ids: int | Iterable[int],
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Plugin | Sequence[Plugin] | None:
        """
        Get the latest snapshot of the given plugin resource(s).

        Args:
            resource_ids: A single or iterable of plugin resource IDs
            deletion_policy: Whether to look at deleted plugins,
                non-deleted plugins, or all plugins

        Returns:
            A Plugin/list of Plugin objects, or None/empty list if
            none were found with the given ID(s)
        """
        return utils.get_latest_snapshots(
            self.session, Plugin, resource_ids, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_exact(
        self,
        resource_ids: Sequence[int],
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Sequence[Plugin]:
        """
        Get the latest snapshots of the given plugin resource IDs.

        Args:
            resource_ids: An iterable of plugin resource IDs
            deletion_policy: Whether to look at deleted plugins,
                non-deleted plugins, or all plugins

        Returns:
            A list of Plugin objects matching the given IDs

        Raises:
            EntityDoesNotExistError: if any of the plugins do not exist in the
                database (according to deletion policy)
        """

        return utils.get_exact_latest_snapshots(
            self.session, Plugin, resource_ids, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one(
        self,
        resource_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Plugin:
        """
        Get the latest snapshot of the given plugin resource; require that
        exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            deletion_policy: Whether to look at deleted plugins, non-deleted
                plugins, or all plugins

        Returns:
            A Plugin object

        Raises:
            EntityDoesNotExistError: if the plugin does not exist in the
                database (deleted or not)
            EntityExistsError: if the plugin exists and is not deleted, but
                policy was to find a deleted plugin
            EntityDeletedError: if the plugin is deleted, but policy was to
                find a non-deleted plugin
        """
        return utils.get_one_latest_snapshot(
            self.session, Plugin, resource_id, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one_snapshot(
        self,
        resource_id: int,
        snapshot_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Plugin:
        """
        Get a specific plugin snapshot given the resource snapshot ID; require
        that exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            snapshot_id: A resource snapshot ID
            deletion_policy: Whether to look at deleted plugins, non-deleted
                plugins, or all plugins

        Returns:
            A Plugin object

        Raises:
            EntityDoesNotExistError: if the plugin does not exist in the
                database (deleted or not)
            EntityExistsError: if the plugin exists and is not deleted, but
                policy was to find a deleted plugin
            EntityDeletedError: if the plugin is deleted, but policy was to
                find a non-deleted plugin
        """
        return utils.get_one_snapshot(
            self.session, Plugin, resource_id, snapshot_id, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_name(
        self,
        name: str,
        group: Group | int,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Plugin | None:
        """
        Get the latest snapshot of a plugin by its name and group.

        Args:
            name: The name of the plugin
            group: The group that owns the plugin
            deletion_policy: Whether to look at deleted plugins,
                non-deleted plugins, or all plugins

        Returns:
            A plugin, or None if one was not found

        Raises:
            EntityDoesNotExistError: if the given group does not exist
            EntityDeletedError: if the given group is deleted
        """
        return utils.get_snapshot_by_name(
            self.session, Plugin, name, group, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_filters_paged(
        self,
        group: Group | int | None,
        filters: list[dict],
        page_start: int,
        page_length: int,
        sort_by: str | None,
        descending: bool,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> tuple[Sequence[Plugin], int]:
        """
        Get a page of plugins matching the given filters.

        Args:
            group: The group to filter by, or None to look across groups
            filters: A list of parsed filters to apply
            page_start: The index of the first plugin to be returned
            page_length: The maximum number of plugins to be returned
            sort_by: The name of the attribute to sort by
            descending: If True, sort in descending order
            deletion_policy: Whether to look at deleted plugins,
                non-deleted plugins, or all plugins

        Returns:
            A 2-tuple including the page of plugins and total count of matching
            plugins which exist

        Raises:
            SearchParseError: if filters includes a non-searchable field
            SortParameterValidationError: if sort_by is a non-sortable field
            EntityDoesNotExistError: if the given group does not exist
            EntityDeletedError: if the given group is deleted
        """
        additional_query_terms: list[Callable[[sa.Select], sa.Select]] = []

        return utils.get_by_filters_paged(
            self.session,
            Plugin,
            self.SORTABLE_FIELDS,
            self.SEARCHABLE_FIELDS,
            group,
            filters,
            page_start,
            page_length,
            sort_by,
            descending,
            deletion_policy,
            additional_query_terms=additional_query_terms,
        )

    @authorize(Action.DELETE, target=ResourceTarget("plugin"))
    def delete(self, plugin: Plugin | int):
        """
        Delete a plugin and its current files, preserving historical snapshots.

        Args:
            plugin: A Plugin object or resource_id integer

        Raises:
            EntityDoesNotExistError: if the plugin does not exist
        """
        current = self.get_one(
            plugin if isinstance(plugin, int) else plugin.resource_id,
            utils.DeletionPolicy.ANY,
        )
        for file in current.plugin_files:
            utils.delete_resource(self.session, file, EntityType.PLUGIN_FILE)
        utils.delete_resource(self.session, current, EntityType.PLUGIN)

    def _create_snapshot_with_files(
        self, plugin: Plugin, files: Sequence[PluginFile], creator: m.User
    ) -> Plugin:
        """Create a plugin snapshot retaining metadata with the supplied file bindings."""
        snapshot = Plugin(
            name=plugin.name,
            description=plugin.description,
            resource=plugin.resource,
            creator=creator,
        )
        self.create_snapshot(snapshot, files)
        return snapshot

    def _assert_plugin_file_name_available(
        self,
        plugin_file: PluginFile,
        plugin_id: int,
        exclude_resource_id: int | None = None,
    ) -> None:
        """Check that the plugin file's filename is unique within its parent plugin.

        Args:
            plugin_file: The plugin file to check
            exclude_resource_id: Optional resource ID to exclude from the check
                (used when updating an existing file to allow keeping the same name)
            plugin_id: The parent plugin resource ID
        """
        from dioptra.restapi.errors import EntityExistsError

        utils.assert_resource_exists(
            self.session,
            plugin_id,
            utils.DeletionPolicy.NOT_DELETED,
            resource_type=EntityType.PLUGIN,
        )

        stmt = (
            sa.select(PluginFile.resource_id)
            .join(m.Resource)
            .where(
                PluginFile.filename == plugin_file.filename,
                PluginFile.resource_snapshot_id == m.Resource.latest_snapshot_id,
                _file_belongs_to_plugin(plugin_id),
                m.Resource.is_deleted == False,  # noqa: E712
            )
        )
        if exclude_resource_id is not None:
            stmt = stmt.where(PluginFile.resource_id != exclude_resource_id)

        existing_id = self.session.scalar(stmt)
        if existing_id:
            raise EntityExistsError(
                EntityType.PLUGIN_FILE,
                existing_id,
                filename=plugin_file.filename,
                plugin_id=plugin_id,
            )

    @authorize(Action.UPDATE, target=ResourceTarget("plugin"))
    @authorize(Action.CREATE, target=GroupTarget("plugin_file"))
    def create_file(self, plugin_file: PluginFile, plugin: Plugin | int) -> Plugin:
        """
        Create a new plugin file resource. This creates both the resource and
        the initial snapshot, and a parent snapshot with the complete file set.

        Args:
            plugin_file: The plugin file to create
            plugin: The parent plugin snapshot or resource ID.

        Returns:
            The new parent plugin snapshot.

        Raises:
            EntityExistsError: if the plugin file resource or snapshot already
                exists, or the plugin file name collides with another plugin file
                in the same plugin
            EntityDoesNotExistError: if any child doesn't exist, or
                the group owner or user creator do not exist
            EntityDeletedError: if the plugin file, its creator, or its group
                owner is deleted
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "plugin_file"
        """
        utils.assert_can_create_resource(
            self.session, plugin_file, EntityType.PLUGIN_FILE
        )
        if isinstance(plugin, int):
            plugin = self.get_one(plugin, utils.DeletionPolicy.NOT_DELETED)
        files = list(plugin.plugin_files)
        self._assert_plugin_file_name_available(
            plugin_file, plugin_id=plugin.resource_id
        )

        self.session.add(plugin_file)
        return self._create_snapshot_with_files(
            plugin, [*files, plugin_file], plugin_file.creator
        )

    @authorize(Action.UPDATE, target=ResourceTarget("plugin"))
    @authorize(Action.UPDATE, target=ResourceTarget("plugin_file"))
    def create_file_snapshot(
        self, plugin_file: PluginFile, plugin: Plugin | int
    ) -> Plugin:
        """
        Create a file snapshot and a parent snapshot containing its updated binding.

        Args:
            plugin_file: A PluginFile object with the desired snapshot settings
            plugin: The parent plugin snapshot or resource ID.

        Returns:
            The new parent plugin snapshot.

        Raises:
            EntityDoesNotExistError: if the plugin file resource, snapshot
                creator user does not exist
            EntityExistsError: if the snapshot already exists, or this new
                snapshot's plugin file name collides with another plugin file in
                the same plugin
            EntityDeletedError: if the plugin file resource is deleted, or snapshot
                creator user is deleted
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "plugin_file"
        """
        utils.assert_can_create_snapshot(
            self.session, plugin_file, EntityType.PLUGIN_FILE
        )
        if isinstance(plugin, int):
            plugin = self.get_one(plugin, utils.DeletionPolicy.NOT_DELETED)
        file_id = plugin_file.resource.resource_id
        self.get_one_file(plugin.resource_id, file_id, utils.DeletionPolicy.NOT_DELETED)
        files = [
            plugin_file if existing.resource_id == file_id else existing
            for existing in plugin.plugin_files
        ]
        self._assert_plugin_file_name_available(
            plugin_file,
            exclude_resource_id=plugin_file.resource.resource_id,
            plugin_id=plugin.resource_id,
        )

        self.session.add(plugin_file)
        return self._create_snapshot_with_files(plugin, files, plugin_file.creator)

    @authorize(Action.READ, target=ResourceTarget("plugin_id"))
    @authorize(Action.READ, target=ResourceTarget("plugin_file_id"))
    def get_one_file(
        self,
        plugin_id: int,
        plugin_file_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> PluginFile:
        """
        Get the latest snapshot of the given plugin file resource; require that
        exactly one is found, or raise an exception. The file must be associated
        with the latest snapshot of the given plugin, or a historical snapshot
        for deleted files when the deletion policy allows them.

        Args:
            plugin_id: The parent plugin resource ID
            plugin_file_id: The plugin file resource ID
            deletion_policy: Whether to look at deleted files, non-deleted files,
                or all files

        Returns:
            A PluginFile object

        Raises:
            EntityDoesNotExistError: if the plugin file does not exist in the
                database (deleted or not), or the plugin does not exist in the
                database.
            EntityExistsError: if the plugin file exists and is not deleted, but
                policy was to find a deleted plugin file
            EntityDeletedError: if the plugin file is deleted, but policy was to
                find a non-deleted plugin file
        """
        utils.assert_resource_exists(
            self.session,
            plugin_id,
            utils.DeletionPolicy.NOT_DELETED
            if deletion_policy is utils.DeletionPolicy.NOT_DELETED
            else utils.DeletionPolicy.ANY,
            resource_type=EntityType.PLUGIN,
        )
        file = self.session.scalar(
            sa.select(PluginFile)
            .join(m.Resource)
            .where(
                PluginFile.resource_id == plugin_file_id,
                PluginFile.resource_snapshot_id == m.Resource.latest_snapshot_id,
                _file_belongs_to_plugin(plugin_id, deletion_policy),
            )
        )
        if file is None:
            raise EntityDoesNotExistError(
                EntityType.PLUGIN_FILE, resource_id=plugin_file_id
            )
        utils.assert_resource_exists(
            self.session, file, deletion_policy, resource_type=EntityType.PLUGIN_FILE
        )
        return file

    @authorize(Action.READ, target=ResourceTarget("plugin"))
    def get_by_filters_paged_files(
        self,
        plugin: Plugin | int,
        filters: list[dict],
        page_start: int,
        page_length: int,
        sort_by: str | None,
        descending: bool,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> tuple[Sequence[PluginFile], int]:
        """
        Get a page of plugin files matching the given filters.

        Args:
            plugin: The parent plugin (Plugin object or resource_id)
            filters: A list of parsed filters to apply
            page_start: The index of the first plugin file to be returned
            page_length: The maximum number of plugin files to be returned;
                use <= 0 for unlimited length
            sort_by: The name of the attribute to sort by
            descending: If True, sort in descending order
            deletion_policy: Whether to look at deleted files, non-deleted files,
                or all files

        Returns:
            A 2-tuple including the page of plugin files and total count of
            matching plugin files which exist

        Raises:
            SearchParseError: if filters includes a non-searchable field
            SortParameterValidationError: if sort_by is a non-sortable field
            EntityDoesNotExistError: if the parent plugin does not exist
            EntityDeletedError: if the parent plugin is deleted
        """

        plugin_resource_id = (
            plugin.resource_id if isinstance(plugin, Plugin) else plugin
        )

        utils.assert_resource_exists(
            self.session,
            plugin_resource_id,
            utils.DeletionPolicy.ANY,
            resource_type=EntityType.PLUGIN,
        )

        additional_query_terms = [
            lambda stmt: stmt.where(
                _file_belongs_to_plugin(plugin_resource_id, deletion_policy)
            )
        ]

        return utils.get_by_filters_paged(
            self.session,
            PluginFile,
            self.FILE_SORTABLE_FIELDS,
            self.FILE_SEARCHABLE_FIELDS,
            None,
            filters,
            page_start,
            page_length,
            sort_by,
            descending,
            deletion_policy,
            additional_query_terms=additional_query_terms,
            unique_results=True,
        )

    @authorize(Action.UPDATE, target=ResourceTarget("plugin"))
    @authorize(Action.DELETE, target=ResourceTarget("file"))
    def delete_file(self, plugin: Plugin, file: PluginFile, creator: m.User) -> None:
        """
        Delete a plugin file and create a plugin snapshot with the remaining files.

        Historical plugin snapshots retain their original file bindings.

        Args:
            plugin: The parent plugin snapshot
            file: The PluginFile object to delete
            creator: The user creating the new plugin snapshot

        Raises:
            EntityDoesNotExistError: if the plugin or plugin file does not exist,
                or the file is not a current member of the plugin
            EntityDeletedError: if the plugin or plugin file is deleted
        """
        self.get_one_file(
            plugin.resource_id, file.resource_id, utils.DeletionPolicy.NOT_DELETED
        )
        files = [
            existing
            for existing in plugin.plugin_files
            if existing.resource_id != file.resource_id
        ]
        utils.delete_resource(self.session, file, EntityType.PLUGIN_FILE)
        self._create_snapshot_with_files(plugin, files, creator)

    @authorize(Action.DELETE, target=ResourceTarget("plugin"))
    def delete_files(self, plugin: Plugin, creator: m.User) -> None:
        """
        Delete all plugin files associated with a plugin.

        Create one empty plugin snapshot when the plugin has files and is not
        deleted. Historical snapshots retain their original file bindings.

        Args:
            plugin: The parent plugin snapshot
            creator: The user creating the new plugin snapshot

        Raises:
            EntityDoesNotExistError: if a plugin file does not exist
        """
        for file in plugin.plugin_files:
            utils.delete_resource(self.session, file, EntityType.PLUGIN_FILE)
        if plugin.plugin_files and not plugin.resource.is_deleted:
            self._create_snapshot_with_files(plugin, [], creator)

    @authorize(Action.READ, target=SnapshotTarget("plugin_snapshot_id"))
    @authorize(Action.READ, target=SnapshotTarget("plugin_file_snapshot_id"))
    def get_one_plugin_plugin_file(
        self,
        plugin_snapshot_id: int,
        plugin_file_snapshot_id: int,
    ) -> m.PluginPluginFile:
        """Get the association for this plugin and plugin file snapshot pair.

        Args:
            plugin_snapshot_id: The plugin snapshot ID.
            plugin_file_snapshot_id: The plugin file snapshot ID.

        Returns:
            The PluginPluginFile association.

        Raises:
            EntityRelationshipDoesNotExistError: If the plugin snapshot is not
                associated with the plugin file snapshot.
        """
        stmt = sa.select(m.PluginPluginFile).where(
            m.PluginPluginFile.plugin_file_resource_snapshot_id
            == plugin_file_snapshot_id,
            m.PluginPluginFile.plugin_resource_snapshot_id == plugin_snapshot_id,
        )
        plugin_plugin_file = self.session.scalar(stmt)
        if plugin_plugin_file is None:
            raise EntityRelationshipDoesNotExistError(
                [EntityType.PLUGIN, EntityType.PLUGIN_FILE],
                plugin_snapshot_id=plugin_snapshot_id,
                plugin_file_snapshot_id=plugin_file_snapshot_id,
            )

        return plugin_plugin_file

    @authorize(Action.READ, target=ResourceTarget("file_id"))
    def get_one_task(self, file_id: int, task_id: int) -> m.PluginTask:
        """Get a task belonging to the authorized file resource.

        Args:
            file_id: The owning plugin file resource ID.
            task_id: The task ID.

        Returns:
            The PluginTask.

        Raises:
            PluginTaskDoesNotExistError: If the PluginTask is not found.
        """
        with self.session.no_autoflush:
            task = self.session.scalar(
                sa.select(m.PluginTask)
                .join(
                    m.PluginFile,
                    m.PluginTask.plugin_file_resource_snapshot_id
                    == m.PluginFile.resource_snapshot_id,
                )
                .where(
                    m.PluginTask.task_id == task_id, m.PluginFile.resource_id == file_id
                )
            )

        if task is None:
            raise PluginTaskDoesNotExistError(task_id=task_id)

        return task

    @authorize(Action.READ, target=SnapshotTarget("plugin_snapshot_id"))
    def get_one_plugin_task(
        self, plugin_snapshot_id: int, task_id: int
    ) -> m.PluginTask:
        """Resolve a task through a plugin snapshot, then authorize its file."""
        with self.session.no_autoflush:
            file_id = self.session.scalar(
                sa.select(m.PluginFile.resource_id)
                .join(
                    m.PluginTask,
                    m.PluginTask.plugin_file_resource_snapshot_id
                    == m.PluginFile.resource_snapshot_id,
                )
                .join(
                    m.PluginPluginFile,
                    m.PluginPluginFile.plugin_file_resource_snapshot_id
                    == m.PluginFile.resource_snapshot_id,
                )
                .where(
                    m.PluginTask.task_id == task_id,
                    m.PluginPluginFile.plugin_resource_snapshot_id
                    == plugin_snapshot_id,
                )
            )
        if file_id is None:
            raise PluginTaskDoesNotExistError(task_id=task_id)
        return self.get_one_task(file_id, task_id)

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("plugin_file"))
    def add_plugin_tasks(
        self,
        function_tasks: list[dict[str, Any]],
        artifact_tasks: list[dict[str, Any]],
        plugin_file: m.PluginFile,
        types: list[PluginTaskParameterType],
    ) -> None:
        """Add plugin tasks to a plugin file snapshot.

        Args:
            function_tasks: Function task definitions to add.
            artifact_tasks: Artifact task definitions to add.
            plugin_file: The plugin file snapshot that owns the tasks.
            types: Parameter type snapshots referenced by the task definitions.

        Raises:
            KeyError: If a task references a parameter type that is not present in
                ``types``.
            InputParameterNotUniqueError: If function or artifact task names are
                duplicated within the file.
        """

        duplicates = find_non_unique("name", chain(function_tasks, artifact_tasks))
        if duplicates:
            raise InputParameterNotUniqueError("Plugin Task", task_names=duplicates)

        id_type_map = {type_.resource_id: type_ for type_ in types}

        for task in function_tasks:
            function_task = m.FunctionTask(
                file=plugin_file,
                plugin_task_name=task["name"],
                input_parameters=_construct_input_params(
                    task["input_params"], id_type_map
                ),
                output_parameters=_construct_output_params(
                    task["output_params"], id_type_map
                ),
            )
            self.session.add(function_task)

        for task in artifact_tasks:
            artifact_task = m.ArtifactTask(
                file=plugin_file,
                plugin_task_name=task["name"],
                output_parameters=_construct_output_params(
                    task["output_params"], id_type_map
                ),
            )
            self.session.add(artifact_task)


validate_authorization_declarations(PluginRepository)


def _file_belongs_to_plugin(
    plugin_id: int,
    deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
) -> sa.sql.expression.Exists:
    """Match current bindings, plus deleted-file history when the policy allows.

    Match bound files by resource ID so a retained older snapshot still grants
    membership to the latest file snapshot after overlapping edits.
    Historical associations keep deleted files discoverable. EXISTS avoids
    duplicate rows when a file belongs to multiple snapshots of its plugin.
    Alias the plugin mapper to avoid correlating its inherited snapshot table
    with the outer plugin-file query while retaining ORM visibility criteria.
    """
    parent = aliased(Plugin, flat=True)
    bound_file = PluginFile.__table__.alias("bound_plugin_file")
    parent_resource = aliased(m.Resource)
    membership = parent.resource_snapshot_id == parent_resource.latest_snapshot_id
    if deletion_policy is not utils.DeletionPolicy.NOT_DELETED:
        child_resource = aliased(m.Resource)
        deleted = (
            sa.select(child_resource.resource_id)
            .where(
                child_resource.resource_id == PluginFile.resource_id,
                child_resource.is_deleted,
            )
            .correlate(PluginFile)
            .exists()
        )
        membership = sa.or_(membership, deleted)
    return (
        sa.select(1)
        .select_from(m.PluginPluginFile)
        .join(
            bound_file,
            m.PluginPluginFile.plugin_file_resource_snapshot_id
            == bound_file.c.resource_snapshot_id,
        )
        .join(
            parent,
            m.PluginPluginFile.plugin_resource_snapshot_id
            == parent.resource_snapshot_id,
        )
        .join(parent_resource, parent.resource_id == parent_resource.resource_id)
        .where(
            parent.resource_id == plugin_id,
            membership,
            bound_file.c.resource_id == PluginFile.resource_id,
        )
        .correlate(PluginFile)
        .exists()
    )


def _construct_input_params(
    parameters: list[dict[str, Any]],
    param_type_map: dict[int, m.PluginTaskParameterType],
) -> Iterable[m.PluginTaskInputParameter]:
    return [
        m.PluginTaskInputParameter(
            name=input_param["name"],
            parameter_number=parameter_number,
            parameter_type=param_type_map[input_param["parameter_type_id"]],
            required=input_param["required"],
        )
        for parameter_number, input_param in enumerate(parameters)
    ]


def _construct_output_params(
    parameters: list[dict[str, Any]],
    param_type_map: dict[int, m.PluginTaskParameterType],
) -> Iterable[m.PluginTaskOutputParameter]:
    return [
        m.PluginTaskOutputParameter(
            name=output_param["name"],
            parameter_number=parameter_number,
            parameter_type=param_type_map[output_param["parameter_type_id"]],
        )
        for parameter_number, output_param in enumerate(parameters)
    ]
