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
The artifact repository: data operations related to artifacts
"""

from collections.abc import Iterable, Sequence
from typing import Any, Final, overload

from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

import dioptra.restapi.db.repository.utils as utils
from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    CollectionVisibility,
    GroupTarget,
    ResourceTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db.models import (
    Artifact,
    ArtifactLocation,
    ArtifactStoragePrefix,
    Group,
    Job,
    Resource,
    Tag,
)
from dioptra.restapi.db.models.plugins import (
    ArtifactTask,
    PluginTaskOutputParameter,
    PluginTaskParameterType,
)
from dioptra.restapi.db.repository.visibility import resource_visibility
from dioptra.restapi.errors import (
    DioptraError,
    EntityExistsError,
    JobMlflowRunNotSetError,
)
from dioptra.restapi.v1.entity_types import EntityType


class ArtifactRepository:
    SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
        "artifactPath": lambda x: Artifact.location.has(
            ArtifactLocation.relative_path.like(x, escape="/")
        ),
        "description": lambda x: Artifact.description.like(x, escape="/"),
        "tag": lambda x: Artifact.tags.any(Tag.name.like(x, escape="/")),
    }

    # Maps a general sort criterion name to a Artifact attribute
    SORTABLE_FIELDS: Final[dict[str, Any]] = {
        "id": Resource.resource_id,
        "artifactPath": ArtifactLocation.relative_path,
        "createdOn": Artifact.created_on,
        "lastModifiedOn": Resource.last_modified_on,
        "description": Artifact.description,
        "job": Artifact.job_id,
    }

    def __init__(self, session: utils.CompatibleSession[utils.S]):
        self.session = session

    @authorize(Action.UPDATE, target=ResourceTarget("job_id"))
    @authorize(Action.CREATE, target=GroupTarget("group_id"))
    def prepare_registration(self, job_id: int, group_id: int) -> Job:
        """Authorize the producing job before inspecting external storage."""
        job = utils.get_one_latest_snapshot(
            self.session, Job, job_id, utils.DeletionPolicy.NOT_DELETED
        )
        if group_id != job.resource.group_id:
            raise DioptraError("Artifact group must match the job's owning group.")
        if job.mlflow_run is None:
            raise JobMlflowRunNotSetError
        return job

    @authorize(Action.UPDATE, target=ResourceTarget("job"))
    @authorize(Action.CREATE, target=GroupTarget("artifact"))
    def create(
        self,
        artifact: Artifact,
        *,
        job: Job,
        storage_prefix: str,
        artifact_path: str,
    ) -> None:
        """
        Create a new artifact resource.  This creates both the resource and the
        initial snapshot.

        Args:
            artifact: The artifact to create
            job: The authorized job producing the artifact. Associate the artifact
                with this job and require the same owning group.
            storage_prefix: Producing run's directory relative to the artifact base.
            artifact_path: Canonical path within the producing run.

        Raises:
            EntityExistsError: if the artifact resource or snapshot already
                exists, or the artifact name collides with another artifact in the
                same group
            EntityDoesNotExistError: if the group owner or user creator does
                not exist
            EntityDeletedError: if the artifact, its creator, or its group owner
                is deleted
            DioptraError: if the artifact's group differs from the job's group
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "artifact"
        """

        # Consistency rules:
        # - Active artifacts must have unique storage locations
        # - Artifact snapshots must be of artifact resources
        # - Job-scoped artifacts must belong to their job's group.
        utils.assert_can_create_resource(self.session, artifact, EntityType.ARTIFACT)
        utils.assert_resource_exists(
            self.session,
            job,
            utils.DeletionPolicy.NOT_DELETED,
            resource_type=EntityType.JOB,
        )
        if artifact.resource.owner.group_id != job.resource.group_id:
            raise DioptraError("Artifact group must match the job's owning group.")

        self.session.add(artifact)
        if artifact.resource not in job.children:
            job.children.append(artifact.resource)
        # Begin the registration write before checking the storage location.
        self.session.flush()
        prefix = self._get_or_create_storage_prefix(storage_prefix)
        self._check_duplicate_artifact(prefix.storage_prefix_id, artifact_path)
        artifact.location = ArtifactLocation(
            storage_prefix_id=prefix.storage_prefix_id, relative_path=artifact_path
        )
        self.session.flush()

    @authorize(Action.UPDATE, target=ResourceTarget("artifact"))
    def create_snapshot(self, artifact: Artifact) -> None:
        """
        Create a new artifact snapshot.

        Args:
            artifact: A Artifact object with the desired snapshot settings

        Raises:
            EntityDoesNotExistError: if the artifact resource or snapshot creator
                user does not exist
            EntityExistsError: if the snapshot already exists, or this new
                snapshot's artifact name collides with another artifact in the same
                group
            EntityDeletedError: if the artifact or snapshot creator user are
                deleted
            MismatchedResourceTypeError: if the snapshot or resource's type is
                not "artifact"
        """
        # Consistency rules:
        # - Artifact snapshots share their resource's immutable storage location
        # - Artifact snapshots must be of artifact resources
        # - Snapshot timestamps must be monotonically increasing(?)

        utils.assert_can_create_snapshot(self.session, artifact, EntityType.ARTIFACT)

        # Assume that the new snapshot's created_on timestamp is later than the
        # current latest timestamp?

        self.session.add(artifact)

    def _get_or_create_storage_prefix(
        self, relative_prefix: str
    ) -> ArtifactStoragePrefix:
        """Find or create the run directory shared by registrations."""
        query = (
            select(ArtifactStoragePrefix)
            .where(ArtifactStoragePrefix.relative_prefix == relative_prefix)
            .with_for_update()
        )
        prefix = self.session.scalar(query)
        if prefix is not None:
            return prefix
        try:
            with self.session.begin_nested():
                prefix = ArtifactStoragePrefix(relative_prefix=relative_prefix)
                self.session.add(prefix)
                self.session.flush()
        except IntegrityError:
            existing = self.session.scalar(query)
            if existing is None:
                raise
            return existing
        return prefix

    def _check_duplicate_artifact(
        self, storage_prefix_id: int, artifact_path: str
    ) -> None:
        """Reject a second active artifact at the same storage location."""
        duplicate_id = self.session.scalar(
            select(ArtifactLocation.artifact_resource_id)
            .join(Resource)
            .where(
                ArtifactLocation.storage_prefix_id == storage_prefix_id,
                ArtifactLocation.relative_path == artifact_path,
                Resource.is_deleted.is_(False),
            )
            .limit(1)
        )
        if duplicate_id is not None:
            raise EntityExistsError(
                EntityType.ARTIFACT, duplicate_id, artifact_path=artifact_path
            )

    @authorize(Action.DELETE, target=ResourceTarget("artifact"))
    def delete(self, artifact: Artifact | int) -> None:
        """
        Delete a artifact.  No-op if the artifact is already deleted.

        Args:
            artifact: A Artifact object or resource_id primary key value identifying
                a artifact resource

        Raises:
            EntityDoesNotExistError: if the artifact does not exist
        """

        utils.delete_resource(self.session, artifact, EntityType.ARTIFACT)

    @overload
    def get(
        self,
        resource_ids: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Artifact | None: ...

    @overload
    def get(
        self,
        resource_ids: Iterable[int],
        deletion_policy: utils.DeletionPolicy,
    ) -> Sequence[Artifact]: ...

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get(
        self,
        resource_ids: int | Iterable[int],
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> Artifact | Sequence[Artifact] | None:
        """
        Get the latest snapshot of the given artifact resource.

        Args:
            resource_ids: A single or iterable of artifact resource IDs
            deletion_policy: Whether to look at deleted artifacts, non-deleted
                artifacts, or all artifacts

        Returns:
            A Artifact/list of Artifact objects, or None/empty list if none were
            found with the given ID(s)
        """

        return utils.get_latest_snapshots(
            self.session, Artifact, resource_ids, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_job(
        self, *job_ids: int, deletion_policy: utils.DeletionPolicy
    ) -> Sequence[Artifact]:
        """
        Get the latest Artifact snapshots associated with the given Job ID(s).

        Args:
            job_ids: One or more Job resource IDs.
            deletion_policy: Whether to look at deleted artifacts, non-deleted
                artifacts, or all artifacts

        Returns:
            A list of Artifact objects, or empty list if none were found with the given
            Job ID.
        """
        return utils.get_latest_snapshots_where(
            self.session,
            Artifact,
            Artifact.job_id.in_(job_ids),
            resource_visibility(self.session, Artifact.job_id),
            deletion_policy=deletion_policy,
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one(
        self,
        resource_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Artifact:
        """
        Get the latest snapshot of the given artifact resource; require that
        exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            deletion_policy: Whether to look at deleted artifacts, non-deleted
                artifacts, or all artifacts

        Returns:
            A Artifact object

        Raises:
            EntityDoesNotExistError: if the artifact does not exist in the
                database (deleted or not)
            EntityExistsError: if the artifact exists and is not deleted, but
                policy was to find a deleted artifact
            EntityDeletedError: if the artifact is deleted, but policy was to find
                a non-deleted artifact
        """
        return utils.get_one_latest_snapshot(
            self.session, Artifact, resource_id, deletion_policy
        )

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one_snapshot(
        self,
        resource_id: int,
        snapshot_id: int,
        deletion_policy: utils.DeletionPolicy,
    ) -> Artifact:
        """
        Get the a specific artifact snapshot given the resource snapshot ID; require
        that exactly one is found, or raise an exception.

        Args:
            resource_id: A resource ID
            snapshot_id: A resource snapshot ID
            deletion_policy: Whether to look at deleted artifacts, non-deleted
                artifacts, or all artifacts

        Returns:
            An Artifact object

        Raises:
            EntityDoesNotExistError: if the artifact does not exist in the
                database (deleted or not)
            EntityExistsError: if the artifact exists and is not deleted, but
                policy was to find a deleted artifact
            EntityDeletedError: if the artifact is deleted, but policy was to
                find a non-deleted artifact
        """
        return utils.get_one_snapshot(
            self.session, Artifact, resource_id, snapshot_id, deletion_policy
        )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_filters_paged(
        self,
        group: Group | int | None,
        filters: list[dict],
        output_params: list[int] | None,
        page_start: int,
        page_length: int,
        sort_by: str | None,
        descending: bool,
        deletion_policy: utils.DeletionPolicy = utils.DeletionPolicy.NOT_DELETED,
    ) -> tuple[Sequence[Artifact], int]:
        """
        Get some artifacts according to search criteria.

        Args:
            group: Limit artifacts to those owned by this group; None to not limit
                the search
            filters: Search criteria, see parse_search_text()
            page_start: Zero-based row index where the page should start
            page_length: Maximum number of rows in the page; use <= 0 for
                unlimited length
            sort_by: Sort criterion; must be a key of SORTABLE_FIELDS.  None
                to sort in an implementation-dependent way.
            descending: Whether to sort in descending order; only applicable
                if sort_by is given
            deletion_policy: Whether to look at deleted artifacts, non-deleted
                artifacts, or all artifacts

        Returns:
            A 2-tuple including the page of artifacts and total count of matching
            artifacts which exist

        Raises:
            SearchParseError: if filters includes a non-searchable field
            SortParameterValidationError: if sort_by is a non-sortable field
            EntityDoesNotExistError: if the given group does not exist
            EntityDeletedError: if the given group is deleted
        """

        output_params_filter = [
            lambda stmt: stmt.join(
                ArtifactLocation,
                ArtifactLocation.artifact_resource_id == Artifact.resource_id,
            )
        ]
        if output_params is not None and output_params:
            output_params_filter.append(
                lambda stmt: self._apply_ouput_params_filter(stmt, output_params)
            )

        return utils.get_by_filters_paged(
            self.session,
            Artifact,
            self.SORTABLE_FIELDS,
            self.SEARCHABLE_FIELDS,
            group,
            filters,
            page_start,
            page_length,
            sort_by,
            descending,
            deletion_policy,
            output_params_filter,
        )

    def _apply_ouput_params_filter(
        self, stmt: Select, output_params: list[int]
    ) -> Select:
        # creates a comparison for each outuput parameter and makes
        # sure the type is correct for that parameter_number
        for index, p in enumerate(output_params):
            task_alias = aliased(ArtifactTask)
            parameter_alias = aliased(PluginTaskOutputParameter)
            type_alias = aliased(PluginTaskParameterType)
            stmt = (
                stmt.join(Artifact.task.of_type(task_alias))
                .join(ArtifactTask.output_parameters.of_type(parameter_alias))
                .join(
                    type_alias,
                    type_alias.resource_snapshot_id
                    == parameter_alias.plugin_task_parameter_type_resource_snapshot_id,
                )
                .where(
                    type_alias.resource_id == p,
                    parameter_alias.parameter_number == index,
                )
            )

        # verifies that the number of parameters is what we are looking for
        # prevents picking up artifacts which match the ones we are looking
        # for, but have more parameters
        count_subquery = (
            select(
                PluginTaskOutputParameter.task_id,
                func.count().label("param_count"),
            )
            .group_by(PluginTaskOutputParameter.task_id)
            .subquery()
        )
        task_alias = aliased(ArtifactTask)
        stmt = (
            stmt.join(Artifact.task.of_type(task_alias))
            .join(count_subquery, task_alias.task_id == count_subquery.c.task_id)
            .where(
                count_subquery.c.param_count == len(output_params),
            )
        )
        return stmt


validate_authorization_declarations(ArtifactRepository)
