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
"""The server-side functions that perform experiment endpoint operations."""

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


def _experiment_response_data(
    uow: UnitOfWork,
    experiments: Sequence[models.Experiment],
    deletion_policy: DeletionPolicy = DeletionPolicy.ANY,
) -> list[utils.ExperimentDict]:
    """Assemble selected snapshots with current entrypoints and draft status.

    deletion_policy applies to the related entrypoints, preserving the existing
    collection's showDeleted behavior and detail responses' inclusion of deleted refs.
    """
    resource_ids = {experiment.resource_id for experiment in experiments}
    resource_ids_with_drafts = uow.drafts_repo.has_draft_modifications(
        resource_ids, current_user
    )
    # Relationships belong to the resource, so load them once per resource ID.
    entrypoints_by_resource = {
        resource_id: list(
            uow.experiment_repo.get_entrypoints(resource_id, deletion_policy)
        )
        for resource_id in resource_ids
    }
    return [
        utils.ExperimentDict(
            experiment=experiment,
            entrypoints=entrypoints_by_resource[experiment.resource_id],
            queue=None,
            has_draft=experiment.resource_id in resource_ids_with_drafts,
        )
        for experiment in experiments
    ]


class ExperimentDraftServiceBase(DraftServiceBase):
    """Form-ready experiment content and entrypoint selections for drafts."""

    resource_type = EntityType.EXPERIMENT

    def build_payload(self, draft: models.DraftResource) -> dict[str, Any]:
        data = draft.payload["resource_data"]
        entrypoint_ids = data.get("entrypoint_ids") or []
        references = {
            entrypoint.resource_id: utils.build_entrypoint_ref(entrypoint)
            for entrypoint in self._uow.entrypoint_repo.get(
                set(entrypoint_ids), DeletionPolicy.ANY
            )
        }
        return {
            "name": data["name"],
            "description": data.get("description"),
            "group": utils.build_group_ref(draft.target_owner),
            # Keep selection order and unresolved IDs without changing stored data.
            "entrypoints": [
                references.get(
                    entrypoint_id,
                    {
                        "id": entrypoint_id,
                        "url": utils.build_url(f"{utils.ENTRYPOINTS}/{entrypoint_id}"),
                    },
                )
                for entrypoint_id in entrypoint_ids
            ],
        }


class ExperimentDraftsService(ExperimentDraftServiceBase, DraftsService):
    """List and create experiment drafts."""


class ExperimentDraftsIdService(ExperimentDraftServiceBase, DraftsIdService):
    """Read, update, and delete experiment drafts by draft ID."""


class ExperimentIdDraftService(ExperimentDraftServiceBase, ResourceDraftService):
    """Manage the current user's modification draft for an experiment."""


class ExperimentSnapshotsService(ServiceContextService):
    """Read experiment history using the current resource response shape."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[utils.ExperimentDict], int]:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get experiment snapshots", resource_id=resource_id)
        experiments, count = self._uow.experiment_repo.get_snapshots_paged(
            resource_id,
            parse_search_text(search_string),
            page_index,
            page_length,
            DeletionPolicy.ANY,
        )
        return _experiment_response_data(self._uow, experiments), count


class ExperimentSnapshotsIdService(ServiceContextService):
    """Read a specific experiment snapshot, including deleted resources."""

    def get(self, resource_id: int, snapshot_id: int, **kwargs) -> utils.ExperimentDict:
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get experiment snapshot", resource_id=resource_id, snapshot_id=snapshot_id
        )
        experiment = self._uow.experiment_repo.get_one_snapshot(
            resource_id, snapshot_id, DeletionPolicy.ANY
        )
        return _experiment_response_data(self._uow, [experiment])[0]


class ExperimentService(ServiceContextService):
    """The service methods for registering and managing experiments by their unique
    id."""

    def create(
        self,
        name: str,
        description: str,
        group_id: int,
        entrypoint_ids: list[int] | None = None,
        commit: bool = True,
        **kwargs,
    ) -> utils.ExperimentDict:
        """Create a new experiment.

        Args:
            name: The name of the experiment. The combination of experiment and group_id
                must be unique.
            description: The description of the experiment.
            group_id: The group that will own the experiment.
            entrypoints_ids: The list of entrypoints for the experiment.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The newly created experiment object.

        Raises:
            EntityExistsError: If an experiment with the given name already
                exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        owner = self._uow.group_repo.get_one(group_id, DeletionPolicy.NOT_DELETED)

        resource = models.Resource(EntityType.EXPERIMENT.db_table_name, owner)
        new_experiment = models.Experiment(
            description,
            resource,
            current_user,
            name,
        )

        with self._uow(commit):
            self._uow.experiment_repo.create(new_experiment)
            self._uow.experiment_repo.create_entrypoints(
                new_experiment, entrypoint_ids or []
            )
            # Draft workflows defer committing, but response assembly needs IDs.
            self._uow.session.flush()

        log.debug(
            "Experiment registration successful",
            experiment_id=new_experiment.resource_id,
            name=new_experiment.name,
        )

        return _experiment_response_data(self._uow, [new_experiment])[0]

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
    ) -> tuple[list[utils.ExperimentDict], int]:
        """Fetch a list of experiments, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first page to be returned.
            page_length: The maximum number of experiments to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of experiments and the total number of experiments
            matching the query.

        Raises:
            BackEndDatabaseError: If the database query returns a None when counting
                the number of experiments.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of experiments")

        search_struct = parse_search_text(search_string)

        deletion_policy = (
            DeletionPolicy.ANY if show_deleted else DeletionPolicy.NOT_DELETED
        )

        experiments, total_num_experiments = (
            self._uow.experiment_repo.get_by_filters_paged(
                group_id,
                search_struct,
                page_index,
                page_length,
                sort_by_string,
                descending,
                deletion_policy,
            )
        )

        return (
            _experiment_response_data(self._uow, experiments, deletion_policy),
            total_num_experiments,
        )


class ExperimentIdService(ServiceContextService):
    """The service methods for registering and managing experiments by their unique
    id.
    """

    def get(self, experiment_id: int, **kwargs) -> utils.ExperimentDict:
        """Fetch an experiment by its unique id.

        Args:
            experiment_id: The unique id of the experiment.

        Returns:
            The experiment object if found, otherwise none.

        Raises:
            EntityDoesNotExistError: If the experiment is not found
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get experiment by id", experiment_id=experiment_id)

        experiment = self._uow.experiment_repo.get_one(
            experiment_id, DeletionPolicy.ANY
        )

        return _experiment_response_data(self._uow, [experiment])[0]

    def modify(
        self,
        experiment_id: int,
        name: str,
        description: str,
        entrypoint_ids: list[int],
        commit: bool = True,
        **kwargs,
    ) -> utils.ExperimentDict:
        """Modify an experiment.

        Args:
            experiment_id: The unique if of the experiment.
            name: The new name of the experiment.
            description: The new description of the experiment.
            entrypoint_ids: The new entrypoints of the experiment.
            commit: If True, commit the transaction. Defaults to True.

        Returns:
            The updated experiment object.

        Raises:
            EntityDoesNotExistError: If the experiment is not found.
            EntityExistsError: If the experiment name already exists.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        experiment = self._uow.experiment_repo.get_one(
            experiment_id, DeletionPolicy.NOT_DELETED
        )

        new_experiment = models.Experiment(
            name=name,
            description=description,
            resource=experiment.resource,
            creator=current_user,
        )

        with self._uow(commit):
            self._uow.experiment_repo.create_snapshot(new_experiment)
            self._uow.experiment_repo.set_entrypoints(experiment, entrypoint_ids)
            self._uow.session.flush()

        log.debug(
            "Experiment modification successful",
            experiment_id=experiment_id,
            name=name,
        )

        return _experiment_response_data(self._uow, [new_experiment])[0]

    def delete(self, experiment_id: int, **kwargs) -> dict[str, Any]:
        """Delete an experiment.

        Args:
            experiment_id: The unique id of the experiment.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=True):
            self._uow.experiment_repo.delete(experiment_id)

        log.debug("Experiment deleted", experiment_id=experiment_id)

        return {"status": "Success", "id": [experiment_id]}


class ExperimentIdEntrypointsService(ServiceContextService):
    """The service methods for managing entrypoints attached to an experiment."""

    def get(self, experiment_id: int, **kwargs) -> list[models.EntryPoint]:
        """Fetch the list of entrypoints for an experiment.

        Args:
            experiment_id: The unique id of the experiment.

        Returns:
            The list of plugins.

        Raises:
            EntityDoesNotExistError: If the experiment is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get entrypoints for an experiment by resource id",
            resource_id=experiment_id,
        )

        return list(
            self._uow.experiment_repo.get_entrypoints(
                experiment_id,
                DeletionPolicy.NOT_DELETED,
            )
        )

    def append(
        self,
        experiment_id: int,
        entrypoint_ids: list[int],
        **kwargs,
    ) -> list[models.EntryPoint]:
        """Append one or more Entrypoints to an experiment

        Args:
            experiment_id: The unique id of the experiment.
            entrypoint_ids: The list of entrypoint ids to append.

        Returns:
            The updated list of entrypoints resource objects.

        Raises:
            EntityDoesNotExistError: If the experiment is not found
            EntityDoesNotExistError: If one or more entrypoints are not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Append entrypoints to an experiment by resource id",
            resource_id=experiment_id,
        )

        with self._uow(commit=True):
            all_children = self._uow.experiment_repo.add_entrypoints(
                experiment_id,
                entrypoint_ids,
            )

        log.debug("Entrypoints appended successfully", entrypoint_ids=entrypoint_ids)
        return list(all_children)

    def modify(
        self,
        experiment_id: int,
        entrypoint_ids: list[int],
        **kwargs,
    ) -> list[models.EntryPoint]:
        """Modify the list of entrypoints for an experiment.

        Args:
            experiment_id: The unique id of the experiment.
            entrypoint_ids: The list of entrypoint ids to append.

        Returns:
            The updated entrypoint resource object.

        Raises:
            EntityDoesNotExistError: If one or more entrypoints are not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=True):
            entrypoints = self._uow.experiment_repo.set_entrypoints(
                experiment_id,
                entrypoint_ids,
            )

        log.debug(
            "Experiment entrypoints updated successfully",
            entrypoint_ids=entrypoint_ids,
        )

        return list(entrypoints)

    def delete(self, experiment_id: int, **kwargs) -> dict[str, Any]:
        """Remove entrypoints from an experiment.

        Args:
            experiment_id: The unique id of the experiment.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=True):
            entrypoint_ids = self._uow.experiment_repo.unlink_entrypoints(experiment_id)

        log.debug(
            "Entrypoints removed from experiment",
            experiment_id=experiment_id,
            entrypoint_ids=entrypoint_ids,
        )

        return {"status": "Success", "id": entrypoint_ids}


class ExperimentIdEntrypointsIdService(ServiceContextService):
    """The service methods for removing a entrypoint attached to an experiment."""

    def delete(self, experiment_id: int, entrypoint_id, **kwargs) -> dict[str, Any]:
        """Remove a entrypoint from an experiment.

        Args:
            experiment_id: The unique id of the experiment.
            entrypoint_id: The unique id of the entrypoint.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        with self._uow(commit=True):
            self._uow.experiment_repo.unlink_entrypoint(experiment_id, entrypoint_id)

        log.debug(
            "Entrypoint removed",
            experiment_id=experiment_id,
            entrypoint_id=entrypoint_id,
        )

        return {"status": "Success", "id": [entrypoint_id]}
