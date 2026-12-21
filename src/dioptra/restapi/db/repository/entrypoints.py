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
The entrypoints repository: data operations related to entrypoints
"""

from collections.abc import Iterable, Sequence
from typing import Any, Final, overload

import dioptra.restapi.db.repository.utils as utils
from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    CollectionVisibility,
    GroupTarget,
    RelatedResourcesTarget,
    ResourceTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db.models import (
    EntryPoint,
    EntryPointArtifactPlugin,
    EntryPointPlugin,
    Group,
    Plugin,
    PluginPluginFile,
    Queue,
    Resource,
    Tag,
)
from dioptra.restapi.db.repository.plugins import PluginRepository
from dioptra.restapi.errors import EntityRelationshipDoesNotExistError
from dioptra.restapi.v1.entity_types import EntityType


class EntrypointRepository:
    SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
        "name": lambda x: EntryPoint.name.like(x, escape="/"),
        "description": lambda x: EntryPoint.description.like(x, escape="/"),
        "task_graph": lambda x: EntryPoint.task_graph.like(x, escape="/"),
        "artifact_graph": lambda x: EntryPoint.artifact_graph.like(x, escape="/"),
        "tag": lambda x: EntryPoint.tags.any(Tag.name.like(x, escape="/")),
    }

    # Maps a general sort criterion name to an EntryPoint attribute
    SORTABLE_FIELDS: Final[dict[str, Any]] = {
        "name": EntryPoint.name,
        "createdOn": EntryPoint.created_on,
        "lastModifiedOn": Resource.last_modified_on,
        "description": EntryPoint.description,
    }

    def __init__(self, session: utils.CompatibleSession[utils.S]):
        self.session = session

    @authorize(Action.CREATE, target=GroupTarget("entrypoint"))
    def create(self, entrypoint: EntryPoint):
        """
        Create a new entrypoint resource.  This creates both the resource and
        the initial snapshot.

        Args:
            entrypoint: The entrypoint to create

        Raises:
            EntityExistsError: if the entrypoint resource or snapshot already
                exists, or the entrypoint name collides with another entrypoint
                in the same group
            EntityDoesNotExistError: if any child entrypoint doesn't exist, or
                the group owner or user creator do not exist
            EntityDeletedError: if the entrypoint, its creator, or its group
                owner is deleted, or if all entrypoint children exist but some
                are deleted
            UserNotInGroupError: if the entrypoint creator is not a member of
                the group who will own the resource
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "entrypoint"
        """
        utils.assert_can_create_resource(
            self.session, entrypoint, EntityType.ENTRY_POINT
        )
        utils.assert_resource_name_available(self.session, entrypoint)

        self.session.add(entrypoint)

    @authorize(Action.UPDATE, target=ResourceTarget("entrypoint"))
    def create_snapshot(self, entrypoint: EntryPoint):
        """
        Create a new entrypoint snapshot.

        Args:
            entrypoint: An EntryPoint object with the desired snapshot settings

        Raises:
            EntityDoesNotExistError: if the entrypoint resource, snapshot
                creator user, or any child entrypoint does not exist
            EntityExistsError: if the snapshot already exists, or this new
                snapshot's entrypoint name collides with another entrypoint in
                the same group
            EntityDeletedError: if the entrypoint resource is deleted, snapshot
                creator user is deleted, or if all child resources exist but
                some are deleted
            UserNotInGroupError: if the snapshot creator user is not a member
                of the group who owns the entrypoint
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "entrypoint"
        """
        utils.assert_can_create_snapshot(
            self.session, entrypoint, EntityType.ENTRY_POINT
        )
        utils.assert_snapshot_name_available(self.session, entrypoint)

        # Assume that the new snapshot's created_on timestamp is later than the
        # current latest timestamp?

        self.session.add(entrypoint)

    @overload
    def get(
        self,
        resource_ids: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> EntryPoint | None: ...

    @overload
    def get(
        self,
        resource_ids: Iterable[int],
        deletion_policy: utils.DeletionPolicy,
    ) -> Sequence[EntryPoint]: ...

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get(
        self,
        resource_ids: int | Iterable[int],
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> EntryPoint | Sequence[EntryPoint] | None:
        """
        Get the latest snapshot of the given entrypoint resource(s).

        Args:
            resource_ids: A single or iterable of entrypoint resource IDs
            deletion_policy: Whether to look at deleted entrypoints,
                non-deleted entrypoints, or all entrypoints

        Returns:
            A EntryPoint/list of EntryPoint objects, or None/empty list if
            none were found with the given ID(s)
        """
        return utils.get_latest_snapshots(
            self.session, EntryPoint, resource_ids, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_exact(
        self,
        resource_ids: Sequence[int],
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Sequence[EntryPoint]:
        """
        Get the exact list of snapshots for the given entrypoint resource IDs.

        Use this when a caller requires that every ID in the resource_ids sequence
        returns an EntryPoint object.

        Args:
            resource_ids: An or iterable of entrypoint resource IDs
            deletion_policy: Whether to look at deleted entrypoints,
                non-deleted entrypoints, or all entrypoints

        Returns:
            A list of EntryPoint objects matching the given IDs

        Raises:
            EntityDoesNotExistError: if any of the entrypoints do not exist in the
                database (according to deletion policy)
        """

        return utils.get_exact_latest_snapshots(
            self.session, EntryPoint, resource_ids, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one(
        self,
        resource_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> EntryPoint:
        """
        Get the latest snapshot of the given entrypoint resource; require that
        exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            deletion_policy: Whether to look at deleted entrypoints, non-deleted
                entrypoints, or all entrypoints

        Returns:
            An EntryPoint object

        Raises:
            EntityDoesNotExistError: if the entrypoint does not exist in the
                database (deleted or not)
            EntityExistsError: if the entrypoint exists and is not deleted, but
                policy was to find a deleted entrypoint
            EntityDeletedError: if the entrypoint is deleted, but policy was to
                find a non-deleted entrypoint
        """
        return utils.get_one_latest_snapshot(
            self.session, EntryPoint, resource_id, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one_snapshot(
        self,
        resource_id: int,
        snapshot_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> EntryPoint:
        """
        Get the specific entrypoint snapshot given the resource snapshot ID; require
        that exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            snapshot_id: A resource snapshot ID
            deletion_policy: Whether to look at deleted entrypoints, non-deleted
                entrypoints, or all entrypoints

        Returns:
            An EntryPoint object

        Raises:
            EntityDoesNotExistError: if the entrypoint does not exist in the
                database (deleted or not)
            EntityExistsError: if the entrypoint exists and is not deleted, but
                policy was to find a deleted entrypoint
            EntityDeletedError: if the entrypoint is deleted, but policy was to
                find a non-deleted entrypoint
        """
        return utils.get_one_snapshot(
            self.session, EntryPoint, resource_id, snapshot_id, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_name(
        self,
        name: str,
        group: Group | int,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> EntryPoint | None:
        """
        Get an entrypoint by name.  This returns the latest version (snapshot)
        of the entrypoint.

        Args:
            name: An entrypoint name
            group: A group/group ID, to disambiguate same-named entrypoints
                across groups
            deletion_policy: Whether to look at deleted entrypoints,
                non-deleted entrypoints, or all entrypoints

        Returns:
            An entrypoint, or None if one was not found

        Raises:
            EntityDoesNotExistError: if the given group does not exist
            EntityDeletedError: if the given group is deleted
        """
        return utils.get_snapshot_by_name(
            self.session, EntryPoint, name, group, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("entrypoint"))
    def get_queues(
        self,
        entrypoint: EntryPoint | int,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Sequence[Queue]:
        """
        Get the child queues of the given entrypoint as their latest
        snapshots.  If an EntryPoint object is given, the returned sequence
        may be shorter than len(entrypoint.children) if any of the children
        don't exist, or were filtered out due to deletion policy.

        Args:
            entrypoint: An EntryPoint object or resource_id integer primary key value
            deletion_policy: Whether to look at deleted, non-deleted, or all queues

        Returns:
            The queues

        Raises:
            EntityDoesNotExistError: if parent does not exist
            EntityDeletedError: if parent is deleted
        """

        return utils.get_latest_child_snapshots(
            self.session,
            Queue,
            entrypoint,
            deletion_policy,
            parent_resource_type=EntityType.ENTRY_POINT,
        )

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "queues"))
    def create_queues(
        self,
        entrypoint: EntryPoint,
        queues: Iterable[Queue | Resource | int],
    ) -> Sequence[Queue]:
        """
        Add the given queues as children of the given entrypoint.

        Args:
            entrypoint: An EntryPoint object
            queues: The queues to add as children

        Returns:
            The list of queue children, as latest snapshots.

        Raises:
            EntityDoesNotExistError: if parent or any new child does not exist
            EntityDeletedError: if parent or any new child is deleted
        """
        return utils.create_resource_children(self.session, Queue, entrypoint, queues)

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "queues"))
    def add_queues(
        self,
        entrypoint: EntryPoint | int,
        queues: Iterable[Queue | Resource | int],
    ) -> Sequence[Queue]:
        """
        Add the given queues as children of the given entrypoint.

        Args:
            entrypoint: An EntryPoint object or resource_id integer primary key value
            queues: The queues to add as children

        Returns:
            The complete list of queue children, as latest snapshots (including both
            pre-existing and new children).

        Raises:
            EntityDoesNotExistError: if parent or any new child does not exist
            EntityDeletedError: if parent or any new child is deleted
        """
        snaps = utils.append_resource_children(
            self.session,
            Queue,
            entrypoint,
            queues,
            parent_resource_type=EntityType.ENTRY_POINT,
        )
        return [snap for snap in snaps if isinstance(snap, Queue)]

    @authorize(
        Action.UPDATE,
        target=RelatedResourcesTarget("entrypoint", "queues", "queue", True),
    )
    def set_queues(
        self,
        entrypoint: EntryPoint | int,
        queues: Iterable[Queue | Resource | int],
    ) -> Sequence[Queue]:
        """
        Set the child queues of the given entrypoint.
        This replaces all existing queues with the given resources.

        Args:
            entrypoint: An EntryPoint object or resource_id integer primary key value
            queues: The queues to set as children

        Returns:
            The child queues, as their latest snapshots

        Raises:
            EntityDoesNotExistError: if entrypoint or any queue not exist
            EntityDeletedError: if entrypoint or any queue is deleted
        """

        return utils.set_resource_children(
            self.session,
            Queue,
            entrypoint,
            queues,
            EntityType.QUEUE,
            parent_resource_type=EntityType.ENTRY_POINT,
        )

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "queue"))
    def unlink_queue(
        self,
        entrypoint: EntryPoint | int,
        queue: Queue | int,
    ):
        """
        "Unlink" the given queue resource from the given entrypoint.  This
        only severs the relationship; it does not delete either resource.  If
        there is no parent/child relationship, this is a no-op.

        Args:
            entrypoint: An entrypoint or resource_id integer primary key value
            queue: A queue or resource_id integer primary key value

        Raises:
            EntityDoesNotExistError: if parent or child do not exist
        """
        utils.unlink_child(
            self.session,
            entrypoint,
            queue,
            EntityType.QUEUE,
            parent_resource_type=EntityType.ENTRY_POINT,
        )

    @authorize(
        Action.UPDATE,
        target=RelatedResourcesTarget("entrypoint", child_type="queue", replace=True),
    )
    def unlink_queues(
        self,
        entrypoint: EntryPoint | int,
    ) -> Sequence[int]:
        """
        "Unlink" all queue child resources from the given entrypoint.  This
        only severs the relationship; it does not delete either resource.  If
        there is no parent/child relationship, this is a no-op.

        Args:
            entrypoint: An entrypoint or resource_id integer primary key value

        Raises:
            EntityDoesNotExistError: if parent does not exist
        """
        return utils.unlink_children(
            self.session,
            entrypoint,
            EntityType.QUEUE,
            parent_resource_type=EntityType.ENTRY_POINT,
        )

    @authorize(Action.READ, target=ResourceTarget("entrypoint_id"))
    def get_plugin_files(
        self,
        entrypoint_id: int,
        entrypoint_snapshot_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> list[PluginPluginFile]:
        """Get plugin file associations for an entrypoint snapshot's plugins.

        Args:
            entrypoint_id: The entrypoint resource ID.
            entrypoint_snapshot_id: The entrypoint snapshot ID.
            deletion_policy: Whether to look at deleted entrypoints,
                non-deleted entrypoints, or all entrypoints.

        Returns:
            Plugin-plugin-file associations for the entrypoint's plugins.

        Raises:
            EntityDoesNotExistError: if the entrypoint does not exist in the
                database (deleted or not)
            EntityExistsError: if the entrypoint exists and is not deleted, but
                policy was to find a deleted entrypoint
            EntityDeletedError: if the entrypoint is deleted, but policy was to
                find a non-deleted entrypoint
        """
        entrypoint = self.get_one_snapshot(
            entrypoint_id,
            entrypoint_snapshot_id,
            deletion_policy,
        )

        return PluginRepository(self.session).get_files_for_snapshots(
            [
                link.plugin_resource_snapshot_id
                for link in entrypoint.entry_point_plugins
            ]
        )

    @authorize(Action.READ, target=ResourceTarget("entrypoint_id"))
    def get_artifact_plugin_files(
        self,
        entrypoint_id: int,
        entrypoint_snapshot_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> list[PluginPluginFile]:
        """Get plugin file associations for an entrypoint snapshot's artifact plugins.

        Args:
            entrypoint_id: The entrypoint resource ID.
            entrypoint_snapshot_id: The entrypoint snapshot ID.
            deletion_policy: Whether to look at deleted entrypoints,
                non-deleted entrypoints, or all entrypoints.

        Returns:
            Plugin-plugin-file associations for the entrypoint's artifact plugins.

        Raises:
            EntityDoesNotExistError: if the entrypoint does not exist in the
                database (deleted or not)
            EntityExistsError: if the entrypoint exists and is not deleted, but
                policy was to find a deleted entrypoint
            EntityDeletedError: if the entrypoint is deleted, but policy was to
                find a non-deleted entrypoint
        """
        entrypoint = self.get_one_snapshot(
            entrypoint_id,
            entrypoint_snapshot_id,
            deletion_policy,
        )

        return PluginRepository(self.session).get_files_for_snapshots(
            [
                link.plugin_resource_snapshot_id
                for link in entrypoint.entry_point_artifact_plugins
            ]
        )

    @authorize(Action.READ, target=ResourceTarget("entrypoint_id"))
    @authorize(Action.READ, target=ResourceTarget("plugin_id"))
    def get_one_entrypoint_plugin(
        self,
        entrypoint_id: int,
        plugin_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> EntryPointPlugin:
        """Get an entrypoint task plugin relationship by plugin resource ID."""
        entrypoint = self.get_one(entrypoint_id, deletion_policy)

        for entrypoint_plugin in entrypoint.entry_point_plugins:
            if entrypoint_plugin.plugin.resource_id == plugin_id:
                return entrypoint_plugin

        raise EntityRelationshipDoesNotExistError(
            [EntityType.ENTRY_POINT, EntityType.PLUGIN],
            entrypoint_id=entrypoint_id,
            plugin_id=plugin_id,
        )

    @authorize(Action.READ, target=ResourceTarget("entrypoint_id"))
    @authorize(Action.READ, target=ResourceTarget("artifact_plugin_id"))
    def get_one_entrypoint_artifact_plugin(
        self,
        entrypoint_id: int,
        artifact_plugin_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> EntryPointArtifactPlugin:
        """Get an entrypoint artifact plugin relationship by plugin resource ID."""
        entrypoint = self.get_one(entrypoint_id, deletion_policy)

        for artifact_plugin in entrypoint.entry_point_artifact_plugins:
            if artifact_plugin.plugin.resource_id == artifact_plugin_id:
                return artifact_plugin

        raise EntityRelationshipDoesNotExistError(
            [EntityType.ENTRY_POINT, EntityType.PLUGIN],
            entrypoint_id=entrypoint_id,
            artifact_plugin_id=artifact_plugin_id,
        )

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "plugins"))
    def create_entrypoint_plugins(
        self,
        entrypoint: EntryPoint,
        plugins: Iterable[Plugin | Resource | int],
    ) -> Sequence[Plugin]:
        """Associate task plugins with an entrypoint snapshot."""
        plugin_snaps = utils.get_exact_latest_snapshots(
            self.session, Plugin, plugins, utils.DeletionPolicy.NOT_DELETED
        )
        self.associate_plugin_snapshots(entrypoint, plugins=plugin_snaps)
        return plugin_snaps

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "plugins"))
    def create_entrypoint_artifact_plugins(
        self,
        entrypoint: EntryPoint,
        plugins: Iterable[Plugin | Resource | int],
    ) -> Sequence[Plugin]:
        """Associate artifact plugins with an entrypoint snapshot."""
        plugin_snaps = utils.get_exact_latest_snapshots(
            self.session, Plugin, plugins, utils.DeletionPolicy.NOT_DELETED
        )
        self.associate_plugin_snapshots(entrypoint, artifact_plugins=plugin_snaps)
        return plugin_snaps

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "plugins"))
    @authorize(
        Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "artifact_plugins")
    )
    def associate_plugin_snapshots(
        self,
        entrypoint: EntryPoint,
        plugins: Sequence[Plugin] = (),
        artifact_plugins: Sequence[Plugin] = (),
    ) -> None:
        """Authorize all bindings before attaching the exact selected snapshots."""
        for plugin in plugins:
            self._append_entrypoint_plugin(entrypoint, plugin)
        for plugin in artifact_plugins:
            self._append_entrypoint_artifact_plugin(entrypoint, plugin)

    def _append_entrypoint_plugin(self, entrypoint: EntryPoint, plugin: Plugin) -> None:
        entrypoint_plugin = EntryPointPlugin(entry_point=entrypoint, plugin=plugin)
        if entrypoint_plugin not in entrypoint.entry_point_plugins:
            entrypoint.entry_point_plugins.append(entrypoint_plugin)
        self.session.add(entrypoint_plugin)

    def _append_entrypoint_artifact_plugin(
        self, entrypoint: EntryPoint, plugin: Plugin
    ) -> None:
        artifact_plugin = EntryPointArtifactPlugin(
            entry_point=entrypoint, plugin=plugin
        )
        if artifact_plugin not in entrypoint.entry_point_artifact_plugins:
            entrypoint.entry_point_artifact_plugins.append(artifact_plugin)
        self.session.add(artifact_plugin)

    @authorize(Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "plugins"))
    @authorize(
        Action.UPDATE, target=RelatedResourcesTarget("entrypoint", "artifact_plugins")
    )
    def set_entrypoint_plugins(
        self,
        entrypoint: EntryPoint | int,
        plugins: Iterable[Plugin | Resource | int],
        artifact_plugins: Iterable[Plugin | Resource | int],
    ) -> tuple[Sequence[Plugin], Sequence[Plugin]]:
        """Set task and artifact plugin associations for an entrypoint snapshot."""
        entrypoint = self.get_one(entrypoint, utils.DeletionPolicy.NOT_DELETED)
        plugin_snaps = utils.get_exact_latest_snapshots(
            self.session, Plugin, plugins, utils.DeletionPolicy.NOT_DELETED
        )
        artifact_plugin_snaps = utils.get_exact_latest_snapshots(
            self.session, Plugin, artifact_plugins, utils.DeletionPolicy.NOT_DELETED
        )

        entrypoint.entry_point_plugins = []
        entrypoint.entry_point_artifact_plugins = []
        self.associate_plugin_snapshots(
            entrypoint, plugins=plugin_snaps, artifact_plugins=artifact_plugin_snaps
        )

        return plugin_snaps, artifact_plugin_snaps

    @authorize(Action.READ, target=ResourceTarget("source_entrypoint"))
    @authorize(Action.UPDATE, target=ResourceTarget("target_entrypoint"))
    def copy_entrypoint_plugins(
        self,
        source_entrypoint: EntryPoint,
        target_entrypoint: EntryPoint,
        exclude_plugin_ids: set[int] | None = None,
    ) -> Sequence[Plugin]:
        """Copy task plugin relationships from one entrypoint snapshot to another."""
        exclude_plugin_ids = exclude_plugin_ids or set()
        plugins = [
            entrypoint_plugin.plugin
            for entrypoint_plugin in source_entrypoint.entry_point_plugins
            if entrypoint_plugin.plugin.resource_id not in exclude_plugin_ids
        ]

        utils.assert_resources_exist(
            self.session, plugins, utils.DeletionPolicy.NOT_DELETED
        )
        self.associate_plugin_snapshots(target_entrypoint, plugins=plugins)

        return _unique_plugins(plugins)

    @authorize(Action.READ, target=ResourceTarget("source_entrypoint"))
    @authorize(Action.UPDATE, target=ResourceTarget("target_entrypoint"))
    def copy_entrypoint_artifact_plugins(
        self,
        source_entrypoint: EntryPoint,
        target_entrypoint: EntryPoint,
        exclude_plugin_ids: set[int] | None = None,
    ) -> Sequence[Plugin]:
        """Copy artifact plugin relationships from one entrypoint snapshot to another."""
        exclude_plugin_ids = exclude_plugin_ids or set()
        plugins = [
            artifact_plugin.plugin
            for artifact_plugin in source_entrypoint.entry_point_artifact_plugins
            if artifact_plugin.plugin.resource_id not in exclude_plugin_ids
        ]

        utils.assert_resources_exist(
            self.session, plugins, utils.DeletionPolicy.NOT_DELETED
        )
        self.associate_plugin_snapshots(target_entrypoint, artifact_plugins=plugins)

        return _unique_plugins(plugins)

    @authorize(Action.DELETE, target=ResourceTarget("entrypoint"))
    def delete(self, entrypoint: EntryPoint | int) -> None:
        """
        Delete an entrypoint.  No-op if the entrypoint is already deleted.

        Args:
            entrypoint: A EntryPoint object or resource_id primary key value
                identifying an entrypoint resource

        Raises:
            EntityDoesNotExistError: if the entrypoint does not exist
        """

        utils.delete_resource(self.session, entrypoint, EntityType.ENTRY_POINT)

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
    ) -> tuple[Sequence[EntryPoint], int]:
        """
        Get some entrypoints according to search criteria.

        Args:
            group: Limit entrypoints to those owned by this group; None to not
                limit the search
            filters: Search criteria, see parse_search_text()
            page_start: Zero-based row index where the page should start
            page_length: Maximum number of rows in the page; use <= 0 for
                unlimited length
            sort_by: Sort criterion; must be a key of SORTABLE_FIELDS.  None
                to sort in an implementation-dependent way.
            descending: Whether to sort in descending order; only applicable
                if sort_by is given
            deletion_policy: Whether to look at deleted entrypoints, non-deleted
                entrypoints, or all entrypoints

        Returns:
            A 2-tuple including the page of entrypoints and total count of
            matching entrypoints which exist

        Raises:
            SearchParseError: if filters includes a non-searchable field
            SortParameterValidationError: if sort_by is a non-sortable field
            EntityDoesNotExistError: if the given group does not exist
            EntityDeletedError: if the given group is deleted
        """

        return utils.get_by_filters_paged(
            self.session,
            EntryPoint,
            self.SORTABLE_FIELDS,
            self.SEARCHABLE_FIELDS,
            group,
            filters,
            page_start,
            page_length,
            sort_by,
            descending,
            deletion_policy,
        )


def _unique_plugins(plugins: Iterable[Plugin]) -> list[Plugin]:
    return list({plugin.resource_id: plugin for plugin in plugins}.values())


validate_authorization_declarations(EntrypointRepository)
