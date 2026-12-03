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
"""The server-side functions that perform artifact endpoint operations."""

from collections.abc import Sequence

import structlog
from flask_login import current_user
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import models
from dioptra.restapi.db.repository.plugins import PluginRepository
from dioptra.restapi.db.repository.utils.common import DeletionPolicy
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    DioptraError,
    JobMlflowRunNotSetError,
)
from dioptra.restapi.service_context import ServiceContextService
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.shared.search_parser import parse_search_text

LOGGER: BoundLogger = structlog.stdlib.get_logger()


def _artifact_response_data(
    uow: UnitOfWork, artifacts: Sequence[models.Artifact]
) -> list[utils.ArtifactDict]:
    """Assemble selected artifact snapshots with user-specific draft status."""
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        {artifact.resource_id for artifact in artifacts}, current_user
    )
    return [
        utils.ArtifactDict(
            artifact=artifact,
            has_draft=artifact.resource_id in resource_ids_with_drafts,
        )
        for artifact in artifacts
    ]


class ArtifactSnapshotsService(ServiceContextService):
    """Read artifact history using the current resource response shape."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.ArtifactDict], int]:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get artifact snapshots", resource_id=resource_id)
        artifacts, count = self._uow.artifact_repo.get_snapshots_paged(
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            DeletionPolicy.ANY,
        )
        return _artifact_response_data(self._uow, artifacts), count


class ArtifactSnapshotsIdService(ServiceContextService):
    """Read a specific artifact snapshot, including deleted resources."""

    def get(self, resource_id: int, snapshot_id: int, **kwargs) -> utils.ArtifactDict:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get artifact snapshot", resource_id=resource_id, snapshot_id=snapshot_id
        )
        artifact = self._uow.artifact_repo.get_one_snapshot(
            resource_id, snapshot_id, DeletionPolicy.ANY
        )
        return _artifact_response_data(self._uow, [artifact])[0]


def _associate_artifact_task(
    artifact: models.Artifact,
    plugin_repo: PluginRepository,
    plugin_snapshot_id: int | None,
    task_id: int | None,
) -> None:
    if task_id is not None:
        if plugin_snapshot_id is None:
            raise DioptraError(
                "plugin_snapshot_id must be provided if task_id is provided"
            )

        plugin_task = plugin_repo.get_one_task(task_id)
        if not isinstance(plugin_task, models.ArtifactTask):
            raise DioptraError("task_id provided was not an Artifact Task")

        plugin_plugin_file = plugin_repo.get_one_plugin_plugin_file(
            plugin_snapshot_id,
            plugin_task.plugin_file_resource_snapshot_id,
        )

        artifact.task = plugin_task
        artifact.plugin_plugin_file = plugin_plugin_file
    elif plugin_snapshot_id is not None:
        raise DioptraError("task_id must be provided if plugin_snapshot_id is provided")


class ArtifactService(ServiceContextService):
    """The service methods for registering and managing artifacts by their unique id."""

    def create(
        self,
        artifact_path: str,
        description: str,
        group_id: int,
        job_id: int,
        plugin_snapshot_id: int | None = None,
        task_id: int | None = None,
        **kwargs,
    ) -> utils.ArtifactDict:
        """Create a new artifact.

            Both plugin_snapshot_id and must be None or not None. If None, then the
            artifact is unavailable for use as input into another job and may only be
            downloaded.
        Args:
            artifact_path: Canonical path relative to the producing run.
            description: The description of the artifact.
            group_id: The group that will own the artifact; must match the job's
                owning group. The artifact is attributed to the job's creator.
            job_id: the job which owns/produced this artifact
            plugin_snapshot_id: the plugin snapshot id of the plugin
                containing the artifact task used to serialize/deserialize the artifact,
                defaults to None.
            task_id: the task id of the plugin artifact task used to
                serialize/deserialize the artifact, defaults to None

        Returns:
            utils.ArtifactDict: The newly created artifact object.

        Raises:
            EntityExistsError: If the artifact already exists.
            MLFlowError: If the mlflow run id does not exist.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        job = self._uow.job_repo.get_one(job_id, DeletionPolicy.NOT_DELETED)

        if group_id != job.resource.group_id:
            raise DioptraError("Artifact group must match the job's owning group.")

        if job.mlflow_run is None:
            raise JobMlflowRunNotSetError

        artifact_file = self._context.job_run_store.find_artifact(
            run_id=job.mlflow_run.mlflow_run_id.hex, artifact_path=artifact_path
        )

        resource = models.Resource(
            resource_type=EntityType.ARTIFACT.db_table_name,
            owner=job.resource.owner,
        )
        new_artifact = models.Artifact(
            description=description,
            is_dir=artifact_file.is_dir,
            file_size=artifact_file.file_size,
            resource=resource,
            creator=job.creator,
        )

        _associate_artifact_task(
            artifact=new_artifact,
            plugin_repo=self._uow.plugin_repo,
            plugin_snapshot_id=plugin_snapshot_id,
            task_id=task_id,
        )

        with self._uow():
            self._uow.artifact_repo.create(
                new_artifact,
                job=job,
                storage_prefix=artifact_file.storage_prefix,
                artifact_path=artifact_path,
            )

        log.debug(
            "Artifact registration successful", artifact_id=new_artifact.resource_id
        )

        return _artifact_response_data(self._uow, [new_artifact])[0]

    def get(
        self,
        group_id: int | None,
        search_string: str,
        output_params: list[int] | None,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        **kwargs,
    ) -> tuple[list[utils.ArtifactDict], int]:
        """Fetch a list of artifacts, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            output_params: An ordered list of parameter type ids. Used to filter the
                results to just those artifacts that have an artifact task whose output
                value types exactly match the provided list.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of artifacts to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of artifacts and the total number of artifacts
            matching the query.

        Raises:
            SearchNotImplementedError: If a search string is provided.
            BackendDatabaseError: If the database query returns a None when counting
                the number of artifacts.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of artifacts")

        search_struct = parse_search_text(search_string)

        artifacts, total_num_artifacts = self._uow.artifact_repo.get_by_filters_paged(
            group_id,
            search_struct,
            output_params,
            page_index,
            page_length,
            sort_by_string,
            descending,
            DeletionPolicy.NOT_DELETED,
        )

        return _artifact_response_data(self._uow, artifacts), total_num_artifacts


class ArtifactIdService(ServiceContextService):
    """The service methods for retrieving artifacts by their unique id."""

    def get(
        self,
        artifact_id: int,
        **kwargs,
    ) -> utils.ArtifactDict:
        """Fetch a artifact by its unique id.

        Args:
            artifact_id: The unique id of the artifact.

        Returns:
            The artifact object.

        Raises:
            EntityDoesNotExistError: If the artifact is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get artifact by id", artifact_id=artifact_id)

        artifact = self._uow.artifact_repo.get_one(artifact_id, DeletionPolicy.ANY)

        return _artifact_response_data(self._uow, [artifact])[0]

    def modify(
        self,
        artifact_id: int,
        description: str,
        plugin_snapshot_id: int | None = None,
        task_id: int | None = None,
        **kwargs,
    ) -> utils.ArtifactDict:
        """Modify a artifact.

        Args:
            artifact_id: The unique id of the artifact.
            description: The new description of the artifact.

        Returns:
            The updated artifact object.

        Raises:
            EntityDoesNotExistError: If the artifact is not found.
            EntityDeletedError: If the artifact is deleted.
            EntityExistsError: If the artifact name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        artifact = self._uow.artifact_repo.get_one(
            artifact_id, DeletionPolicy.NOT_DELETED
        )

        new_artifact = models.Artifact(
            location=artifact.location,
            description=description,  # pyright: ignore
            resource=artifact.resource,  # pyright: ignore
            is_dir=artifact.is_dir,  # pyright: ignore
            file_size=artifact.file_size,  # pyright: ignore
            creator=current_user,  # pyright: ignore
        )
        _associate_artifact_task(
            artifact=new_artifact,
            plugin_repo=self._uow.plugin_repo,
            plugin_snapshot_id=plugin_snapshot_id,
            task_id=task_id,
        )

        with self._uow():
            self._uow.artifact_repo.create_snapshot(new_artifact)

        log.debug(
            "Artifact modification successful",
            artifact_id=artifact_id,
            description=description,
        )

        return _artifact_response_data(self._uow, [new_artifact])[0]

    def get_listing(
        self,
        artifact_id: int,
        **kwargs,
    ) -> list[utils.ArtifactFileDict]:
        """Gets the listing for an artifact.

        Args:
            artifact_id: The unique id of the artifact.

        Returns:
            The updated artifact object.

        Raises:
            EntityDoesNotExistError: If the artifact is not found.
            EntityExistsError: If the artifact name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get artifact by id", artifact_id=artifact_id)

        artifact = self._uow.artifact_repo.get_one(artifact_id, DeletionPolicy.ANY)

        location = utils.require_artifact_location(artifact)
        return [
            utils.ArtifactFileDict(
                file_size=element.file_size,
                relative_path=element.relative_path,
                is_dir=element.is_dir,
            )
            for element in self._context.job_run_store.get_artifact_file_list(
                storage_prefix=location.storage_prefix.relative_prefix,
                artifact_path=location.relative_path,
            )
        ]


class ArtifactSnapshotIdService(ServiceContextService):
    """The service methods for retrieving artifact snapshots by id."""

    def get(
        self, artifact_id: int, artifact_snapshot_id: int, **kwargs
    ) -> models.Artifact:
        """Gets an Artifact snapshot.

        Args:
            artifact_id: The ID of the artifact resource the snapshot is associated with.
            artifact_snapshot_id: The Snapshot ID of the artifact to retrieve.

        Returns:
            The artifact snapshot.

        Raises:
            EntityDoesNotExistError: If the artifact snapshot is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "get artifact snapshot",
            resource_id=artifact_id,
            resource_snapshot_id=artifact_snapshot_id,
        )

        return self._uow.artifact_repo.get_one_snapshot(
            artifact_id, artifact_snapshot_id, DeletionPolicy.ANY
        )
