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
"""The server-side functions that perform job endpoint operations."""

import datetime
import math
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Final, Protocol, cast
from uuid import UUID

import structlog
import yaml
from flask_login import current_user
from injector import inject
from sqlalchemy import func, select
from sqlalchemy.orm import aliased
from structlog.stdlib import BoundLogger

from dioptra.restapi.db import db, models
from dioptra.restapi.db.models.entry_points import EntryPoint
from dioptra.restapi.db.models.jobs import Job, JobSwap
from dioptra.restapi.errors import (
    BackendDatabaseError,
    DioptraError,
    DioptraServerError,
    EntityDoesNotExistError,
    EntityNotRegisteredError,
    EntrypointSwapsRenderError,
    EntrypointValidationError,
    JobArtifactParameterMissingError,
    JobInvalidParameterNameError,
    JobInvalidStatusTransitionError,
    JobParameterMissingError,
    RedisUnavailableError,
    SortParameterValidationError,
    SwapChoiceError,
    UnspecifiedSwapsError,
)
from dioptra.restapi.v1 import utils
from dioptra.restapi.v1.artifacts.snapshot import ArtifactSnapshotIdService
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.entrypoints.service import (
    EntrypointConfigService,
    EntrypointIdService,
    SwapsRetrievalService,
    _get_required_globals,
)
from dioptra.restapi.v1.experiments.service import ExperimentIdService
from dioptra.restapi.v1.groups.service import GroupIdService
from dioptra.restapi.v1.queues.service import QueueIdService
from dioptra.restapi.v1.shared.job_run_store import JobRunStoreProtocol
from dioptra.restapi.v1.shared.rq_service import JobEnqueueRejectedError, RQServiceV1
from dioptra.restapi.v1.shared.search_parser import construct_sql_query_filters
from dioptra.restapi.v1.type_coercions import (
    check_artifact_param_type_mismatch,
    coerce_entrypoint_param_types,
)
from dioptra.sdk.utilities.entrypoint_swaps import (
    check_swaps_graph_dependencies,
    render_swaps_graph,
)

from .schema import JobLogSeverity

LOGGER: BoundLogger = structlog.stdlib.get_logger()


SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
    "description": lambda x: models.Job.description.like(x),
    "status": lambda x: models.Job.status.like(x),
    "timeout": lambda x: models.Job.timeout.like(x),
    "tag": lambda x: models.Job.tags.any(models.Tag.name.like(x, escape="/")),
}
SORTABLE_FIELDS: Final[dict[str, Any]] = {
    "id": models.Resource.resource_id,
    "description": models.Job.description,
    "createdOn": models.Job.created_on,
    "lastModifiedOn": models.Resource.last_modified_on,
    "status": models.Job.status,
    "experiment": models.Experiment.name,
    "entrypoint": models.EntryPoint.name,
    "queue": models.Queue.name,
}
SEARCHABLE_LOG_FIELDS: Final[dict[str, Any]] = {
    "severity": lambda x: models.JobLog.severity.like(x),
    "message": lambda x: models.JobLog.message.like(x),
    "logger_name": lambda x: models.JobLog.logger_name.like(x),
}
SORTABLE_LOG_FIELDS: Final[dict[str, Any]] = {
    "severity": models.JobLog.severity,
    "logger_name": models.JobLog.logger_name,
    "created_on": models.JobLog.created_on,
}
JOB_STATUS_TRANSITIONS: Final[dict[str, set[str]]] = {
    "queued": {"started", "deferred"},
    "started": {"finished", "failed"},
    "deferred": {"started"},
}


class DbSessionProtocol(Protocol):
    """Session operations needed to persist a job and its run association."""

    def flush(self) -> None:
        """Write staged changes to the current transaction."""
        ...

    def commit(self) -> None:
        """Commit the current transaction."""
        ...

    def rollback(self) -> None:
        """Roll back the current transaction."""
        ...


@contextmanager
def job_run_transaction(
    job_run_store: JobRunStoreProtocol, db_session: DbSessionProtocol, log: BoundLogger
) -> Iterator[UUID]:
    """Allocate a run and commit the job changes that bind it.

    On entry, create an MLflow run and give its ID to the caller. The caller
    uses the database session to associate the job with that ID. On normal
    exit, flush and commit the session before returning control to the caller.

    If staging fails, try to delete the new run after rollback succeeds.
    If commit raises, keep the run because the database may already have
    saved the association.

    Args:
        job_run_store: Store that creates and deletes job runs.
        db_session: Session containing the job changes.
        log: Logger for recording backend errors.

    Yields:
        ID of the newly allocated run in the Default MLflow experiment.

    Raises:
        DioptraServerError: Run allocation, persistence, or commit failed. A run
            may exist and a commit error may leave the binding persisted.
    """
    try:
        run_id = UUID(job_run_store.create_job_run())
    except Exception as error:
        log.error("Could not allocate MLflow run", error_type=type(error).__name__)
        _rollback_job_changes(db_session, log)
        raise DioptraServerError("Could not allocate an MLflow run.") from error

    try:
        yield run_id
        db_session.flush()
    except Exception as error:
        log.error(
            "Could not stage the job and run association",
            mlflow_run_id=run_id.hex,
            error_type=type(error).__name__,
        )
        if _rollback_job_changes(db_session, log):
            try:
                job_run_store.delete_job_run(run_id.hex)
            except Exception as cleanup_error:
                log.error(
                    "Could not delete unbound MLflow run",
                    mlflow_run_id=run_id.hex,
                    error_type=type(cleanup_error).__name__,
                )
        raise DioptraServerError(
            "Could not save the job and its MLflow run."
        ) from error

    try:
        db_session.commit()
    except Exception as error:
        log.error(
            "Could not confirm the job and run association commit",
            mlflow_run_id=run_id.hex,
            error_type=type(error).__name__,
        )
        _rollback_job_changes(db_session, log)
        raise DioptraServerError(
            "Could not confirm that the job and its MLflow run were saved."
        ) from error


def _rollback_job_changes(db_session: DbSessionProtocol, log: BoundLogger) -> bool:
    """Attempt to roll back the current job transaction and log any error.

    Args:
        db_session: Session containing the job changes.
        log: Logger for recording rollback errors.

    Returns:
        True if the session acknowledged rollback, otherwise False. This
        does not establish the outcome of an earlier commit attempt.
    """
    try:
        db_session.rollback()
    except Exception as error:
        log.error("Could not roll back job changes", error_type=type(error).__name__)
        return False
    return True


def _get_current_job(job_id: int) -> Job:
    """Read the latest snapshot of a job available for use.

    Args:
        job_id: The job's resource ID.

    Returns:
        The current job snapshot.

    Raises:
        EntityDoesNotExistError: The job does not exist or has been deleted.
    """
    stmt = (
        select(models.Job)
        .join(models.Resource)
        .where(
            models.Job.resource_id == job_id,
            models.Job.resource_snapshot_id == models.Resource.latest_snapshot_id,
            models.Resource.is_deleted == False,  # noqa: E712
        )
    )
    job = db.session.scalars(stmt).first()

    if job is None:
        raise EntityDoesNotExistError(EntityType.JOB, job_id=job_id)
    return job


def _add_job_status_snapshot(job: Job, status: str) -> Job:
    """Stage a new lifecycle snapshot while preserving the job's associations.

    The caller validates the status transition and commits the transaction.

    Args:
        job: Existing job snapshot from which to copy job details.
        status: Lifecycle status to set on the new snapshot.

    Returns:
        The new snapshot added to the current database session.
    """
    snapshot = models.Job(
        timeout=job.timeout,
        status=status,
        description=job.description,
        resource=job.resource,
        creator=job.creator,
    )
    db.session.add(snapshot)
    snapshot.entry_point_job = job.entry_point_job
    snapshot.experiment_job = job.experiment_job
    snapshot.queue_job = job.queue_job
    return snapshot


class JobService(object):
    """The service methods for registering and managing jobs by their unique id."""

    @inject
    def __init__(
        self,
        experiment_id_service: ExperimentIdService,
        queue_id_service: QueueIdService,
        entrypoint_id_service: EntrypointIdService,
        group_id_service: GroupIdService,
        artifact_snapshot_id_service: ArtifactSnapshotIdService,
        swaps_retrieval_service: SwapsRetrievalService,
        rq_service: RQServiceV1,
        job_run_store: JobRunStoreProtocol,
    ) -> None:
        """Initialize the job service.

        All arguments are provided via dependency injection.

        Args:
            experiment_id_service: Service for looking up the owning experiment.
            queue_id_service: Service for looking up a job's queue.
            entrypoint_id_service: Service for looking up the selected entrypoint.
            group_id_service: Service for looking up groups for job queries.
            artifact_snapshot_id_service: Service for resolving artifact inputs.
            swaps_retrieval_service: Service for resolving entrypoint swap choices.
            rq_service: Queue service used after committing a new job.
            job_run_store: Store for allocating the submitted job's run.
        """
        self._experiment_id_service = experiment_id_service
        self._queue_id_service = queue_id_service
        self._entrypoint_id_service = entrypoint_id_service
        self._artifact_snapshot_id_service = artifact_snapshot_id_service
        self._group_id_service = group_id_service
        self._rq_service = rq_service
        self._swaps_retrieval_service = swaps_retrieval_service
        self._job_run_store = job_run_store

    def create(
        self,
        experiment_id: int,
        queue_id: int,
        entrypoint_id: int,
        values: dict[str, str],
        artifact_value_ids: dict[str, dict[str, int]],
        description: str,
        timeout: str,
        entrypoint_snapshot_id: int | None = None,
        swaps: list[dict[str, str]] | None = None,
        **kwargs,
    ) -> utils.JobDict:
        """Submit a new job with a server-allocated MLflow run.

        Validate the submission before allocating a run. Commit the queued job
        and its run association together, then submit the job to RQ.

        Args:
            experiment_id: The unique id for the experiment this job is under.
            queue_id: The unique id for the queue this job will execute on.
            entrypoint_id: The unique id for the entrypoint defining the job.
            values: The parameter values passed to the entrypoint to configure the job.
            artifact_value_ids: The artifact values passed to the entrypoint to
                configure the job.
            description: The description of the job.
            timeout: The length of time the job will run before timing out.
            entrypoint_snapshot_id: Specific version to use instead of the latest.
            swaps: Task choices for the entrypoint's swap definitions.
            **kwargs: Optional request logger under ``log``.

        Returns:
            The created job and its metadata after RQ acknowledges it.

        Raises:
            EntityDoesNotExistError: A referenced resource does not exist.
            EntityNotRegisteredError: The experiment or entrypoint lacks a required
                resource association.
            DioptraError: The job's entrypoint configuration or inputs are invalid.
            DioptraServerError: Allocation, persistence, or enqueue failed or could
                not be confirmed. An error after persistence can leave a job and
                its run available to a worker.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        # Validate the provided experiment_id and fetch the ORM object
        experiment_dict = self._experiment_id_service.get(
            experiment_id, error_if_not_found=True, log=log
        )
        experiment = experiment_dict["experiment"]
        # Validate that the provided entrypoint_id is registered to the experiment
        parent_experiment = aliased(models.Experiment)
        experiment_entry_point_ids_stmt = (
            select(models.EntryPoint.resource_id)
            .join(
                models.resource_dependencies_table,
                models.EntryPoint.resource_id
                == models.resource_dependencies_table.c.child_resource_id,
            )
            .join(
                parent_experiment,
                parent_experiment.resource_id
                == models.resource_dependencies_table.c.parent_resource_id,
            )
            .where(parent_experiment.resource_id == experiment_id)
        )
        experiment_entry_point_ids = list(
            db.session.scalars(experiment_entry_point_ids_stmt).all()
        )

        if entrypoint_id not in set(experiment_entry_point_ids):
            raise EntityNotRegisteredError(
                EntityType.EXPERIMENT.db_table_name,
                experiment_id,
                EntityType.ENTRY_POINT.db_table_name,
                entrypoint_id,
            )

        # Validate that the provided queue_id is registered to the entrypoint
        parent_entry_point = aliased(models.EntryPoint)
        entry_point_queue_ids_stmt = (
            select(models.Queue.resource_id)
            .join(
                models.resource_dependencies_table,
                models.Queue.resource_id
                == models.resource_dependencies_table.c.child_resource_id,
            )
            .join(
                parent_entry_point,
                parent_entry_point.resource_id
                == models.resource_dependencies_table.c.parent_resource_id,
            )
            .where(parent_entry_point.resource_id.in_(experiment_entry_point_ids))
        )
        entry_point_queue_ids = list(
            db.session.scalars(entry_point_queue_ids_stmt).all()
        )

        if queue_id not in set(entry_point_queue_ids):
            raise EntityNotRegisteredError(
                EntityType.ENTRY_POINT.db_table_name,
                entrypoint_id,
                EntityType.QUEUE.db_table_name,
                queue_id,
            )

        # Fetch the validated queue
        queue_dict = cast(
            utils.QueueDict,
            self._queue_id_service.get(queue_id, error_if_not_found=True, log=log),
        )
        queue = queue_dict["queue"]

        # Fetch the validated entrypoint
        entrypoint_dict = self._entrypoint_id_service.get(
            entrypoint_id, entrypoint_snapshot_id=entrypoint_snapshot_id, log=log
        )
        entrypoint = entrypoint_dict["entry_point"]

        # Also protect jobs using snapshots saved before dependency-union validation.
        graph = yaml.safe_load(entrypoint.task_graph)
        dependency_issues = check_swaps_graph_dependencies(graph)
        if dependency_issues:
            raise EntrypointValidationError(
                message="Invalid entrypoint dependencies",
                validation_error_dict={
                    "swap_issues": [str(issue) for issue in dependency_issues]
                },
            )

        # Validate the keys in values against the registered entrypoint parameter names
        invalid_job_params = list(
            set(values.keys()) - {param.name for param in entrypoint.parameters}
        )
        if len(invalid_job_params) > 0:
            log.debug("Invalid parameter names", parameters=invalid_job_params)
            raise JobInvalidParameterNameError(invalid_job_params)

        # Create the new Job resource and record the assigned entrypoint parameter values
        job_resource = models.Resource(
            resource_type=EntityType.JOB.db_table_name,
            owner=experiment.resource.owner,
        )

        new_job = models.Job(
            timeout=timeout,
            status="queued",
            description=description,
            resource=job_resource,
            creator=current_user,
        )
        new_job.job_swaps = self._build_job_swaps(
            swaps, entrypoint=entrypoint, new_job=new_job
        )

        swap_choices = {swap.swap_name: swap.task_alias for swap in new_job.job_swaps}
        try:
            rendered_graph = render_swaps_graph(graph, swap_choices)
        except ValueError as error:
            raise EntrypointSwapsRenderError(str(error)) from error
        required_parameter_names, _ = _get_required_globals(rendered_graph)

        entrypoint_parameter_values = [
            models.EntryPointParameterValue(
                value=values.get(
                    entrypoint_parameter.name, entrypoint_parameter.default_value
                ),
                job_resource=job_resource,
                parameter=entrypoint_parameter,
            )
            for entrypoint_parameter in entrypoint.parameters
            if entrypoint_parameter.name in required_parameter_names
            or entrypoint_parameter.name in values
        ]

        missing_parameter_values = [
            param.parameter.name
            for param in entrypoint_parameter_values
            if param.value is None
        ]
        if len(missing_parameter_values) > 0:
            raise JobParameterMissingError(missing_parameter_values)

        coerce_entrypoint_param_types(entrypoint_parameter_values)

        entrypoint_artifact_values = self._create_entrypoint_artifact_values(
            artifact_value_ids=artifact_value_ids,
            entrypoint=entrypoint,
            job_resource=job_resource,
            log=log,
        )

        db.session.add(new_job)
        new_job.entry_point_job = models.EntryPointJob(
            job_resource=job_resource,
            entry_point=entrypoint,
            entry_point_parameter_values=entrypoint_parameter_values,
            entry_point_artifact_parameter_values=entrypoint_artifact_values,
        )
        new_job.experiment_job = models.ExperimentJob(
            job_resource=job_resource,
            experiment=experiment,
        )
        new_job.queue_job = models.QueueJob(
            job_resource=job_resource,
            queue=queue,
        )

        queue_name = queue.name
        # Exiting this block commits the job and its run ID before enqueueing.
        with job_run_transaction(self._job_run_store, db.session, log) as run_id:
            # Flush to obtain the resource ID for the association's primary key.
            db.session.flush()
            job_id = new_job.resource_id
            db.session.add(
                models.JobMlflowRun(job_resource_id=job_id, mlflow_run_id=run_id)
            )

        self._enqueue_committed_job(
            new_job, job_id, experiment_id, queue_name, timeout, log
        )
        log.debug(
            "Job registration successful",
            job_id=job_id,
        )
        return utils.JobDict(
            job=new_job,
            artifacts=[],
            has_draft=False,
            queue_known_worker_count=queue_dict.get("known_worker_count"),
            swap_task_names=_build_swap_task_name_lookup(
                new_job, self._swaps_retrieval_service, log
            ),
        )

    def _enqueue_committed_job(
        self,
        job: Job,
        job_id: int,
        experiment_id: int,
        queue_name: str,
        timeout: str,
        log: BoundLogger,
    ) -> None:
        """Enqueue a committed job and report post-commit submission failures.

        A definite rejection triggers a best-effort status and log update. When
        delivery is uncertain, a worker may already have started and the API
        leaves the lifecycle status alone.

        Args:
            job: The committed queued job snapshot.
            job_id: The job's resource ID, captured before commit.
            experiment_id: The ID of the experiment that contains the job.
            queue_name: The RQ queue on which to schedule execution.
            timeout: The RQ execution time limit.
            log: Logger for the current submission.

        Raises:
            DioptraServerError: RQ rejected the job or its acceptance is
                uncertain. The response identifies the committed job.
        """
        try:
            self._rq_service.submit(
                job_id=job_id,
                experiment_id=experiment_id,
                queue=queue_name,
                timeout=timeout,
            )
        except JobEnqueueRejectedError as error:
            log.error(
                "Queue rejected job before delivery",
                job_id=job_id,
                error_type=type(error.__cause__).__name__,
            )
            reason = f"{error} ({type(error.__cause__).__name__})"
            self._record_enqueue_rejection(job, job_id, reason, log)
            raise DioptraServerError(
                f"Job {job_id} was saved but could not be queued.",
                detail={"jobId": job_id, "submissionOutcome": "not_queued"},
            ) from error
        except Exception as error:
            log.error(
                "Could not confirm queue acceptance",
                job_id=job_id,
                error_type=type(error).__name__,
            )
            raise DioptraServerError(
                f"Could not confirm whether job {job_id} was queued. Submitting "
                "another job can execute the same work twice.",
                detail={
                    "jobId": job_id,
                    "submissionOutcome": "queue_acceptance_unknown",
                },
            ) from error

    def _record_enqueue_rejection(
        self, job: Job, job_id: int, reason: str, log: BoundLogger
    ) -> None:
        """Commit a failed snapshot and log entry for a job that was never enqueued.

        This update is best-effort. A persistence exception is logged without
        replacing the submission error reported to the caller.

        Args:
            job: The committed queued job snapshot.
            job_id: The job's resource ID, captured before commit.
            reason: Operator-readable description of the local rejection.
            log: Logger for the current submission.
        """
        try:
            _add_job_status_snapshot(job, "failed")
            db.session.add(
                models.JobLog(
                    severity=JobLogSeverity.ERROR.name,
                    logger_name=__name__,
                    message=reason,
                    job_resource=job.resource,
                )
            )
            db.session.commit()
        except Exception as error:
            log.error(
                "Could not record queue rejection",
                job_id=job_id,
                error_type=type(error).__name__,
            )
            try:
                db.session.rollback()
            except Exception as rollback_error:
                log.error(
                    "Could not roll back the rejection write",
                    job_id=job_id,
                    error_type=type(rollback_error).__name__,
                )

    def _build_job_swaps(
        self,
        swaps: list[dict[str, str]] | None,
        entrypoint: EntryPoint,
        new_job: Job,
    ) -> list[JobSwap]:
        swaps = swaps or []
        job_swaps = []
        swap_choice_errors = []
        used_swaps = set()

        retrieved_swaps = self._swaps_retrieval_service.get_swaps(
            entrypoint_id=entrypoint.resource_id,
            entrypoint_snapshot_id=entrypoint.resource_snapshot_id,
        )

        required_swaps = {s["swap_name"] for s in retrieved_swaps}
        for swap in swaps:
            swap_name = swap["swap_name"]
            task_alias = swap["task_alias"]

            # look up the corresponding object for this swap/choice combination
            retrieved = next(
                (
                    s
                    for s in retrieved_swaps
                    if s["swap_name"] == swap_name and s["task_alias"] == task_alias
                ),
                None,
            )

            if not retrieved:
                swap_choice_errors.append((swap_name, task_alias))
            else:
                job_swap = models.JobSwap(
                    swap_name=swap["swap_name"],
                    task_alias=swap["task_alias"],
                )
                job_swap.plugin_file_resource_snapshot_id = retrieved[
                    "plugin_file_resource_snapshot_id"
                ]
                job_swap.job_resource_id = new_job.resource_id
                job_swap.job = new_job
                job_swaps.append(job_swap)

                used_swaps.add(swap_name)

        unused_swaps = required_swaps - used_swaps

        if len(swap_choice_errors) > 0:
            raise SwapChoiceError(
                f"The following swap choices were invalid for the entrypoint: {swap_choice_errors}"
            )

        if len(unused_swaps) > 0:
            raise UnspecifiedSwapsError(
                f"The following swaps were required by the entrypoint but not specified: {unused_swaps}"
            )

        return job_swaps

    def _create_entrypoint_artifact_values(
        self,
        artifact_value_ids: dict[str, dict[str, int]],
        entrypoint: models.EntryPoint,
        job_resource: models.Resource,
        log: BoundLogger,
    ) -> list[models.EntryPointArtifactParameterValue]:
        # Validate the keys in artifact_values against the registered entrypoint
        # artifact names, retrieve the artifacts, verify that there are no extra
        invalid_artifact_params = set(artifact_value_ids.keys())
        missing_artifact_params: list[str] = []
        entrypoint_artifact_values: list[models.EntryPointArtifactParameterValue] = []
        for artifact_parameter in entrypoint.artifact_parameters:
            try:
                invalid_artifact_params.remove(artifact_parameter.name)

                value = artifact_value_ids[artifact_parameter.name]
                # if no artifact found, will raise EntityDoesNotExist
                artifact = self._artifact_snapshot_id_service.get(
                    artifact_id=value["id"], artifact_snapshot_id=value["snapshot_id"]
                )

                # test that types match -- including the order
                len_task_params = len(artifact.task.output_parameters)
                len_artifact_params = len(artifact_parameter.output_parameters)
                if len_task_params != len_artifact_params:
                    message = (
                        "Output parameter types do not match. Different number of "
                        "types: expected {len_artifact_params} and received "
                        f"{len_task_params} types for parameter "
                        f"{artifact_parameter.name}"
                    )
                    log.error(message)
                    raise DioptraError(message)

                check_artifact_param_type_mismatch(
                    artifact_parameter.output_parameters,
                    artifact.task.output_parameters,
                )

                entrypoint_artifact_values.append(
                    models.EntryPointArtifactParameterValue(
                        artifact=artifact,
                        job_resource=job_resource,
                        artifact_parameter=artifact_parameter,
                    )
                )
            except KeyError:
                # an artifact parameter was not provided
                missing_artifact_params.append(artifact_parameter.name)

        # anything left-over was not a valid artifact parameter
        if len(invalid_artifact_params) > 0:
            raise JobInvalidParameterNameError(
                list(invalid_artifact_params), artifact=True
            )
        if len(missing_artifact_params) > 0:
            raise JobArtifactParameterMissingError(list(invalid_artifact_params))

        return entrypoint_artifact_values

    def get(
        self,
        group_id: int | None,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        **kwargs,
    ) -> tuple[list[utils.JobDict], int]:
        """Fetch a list of jobs, optionally filtering by search string and paging
        parameters.

        Args:
            group_id: A group ID used to filter results.
            search_string: A search string used to filter results.
            page_index: The index of the first group to be returned.
            page_length: The maximum number of jobs to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of jobs and the total number of jobs matching
            the query.

        Raises:
            BackendDatabaseError: If the database query returns a None when counting
                the number of jobs.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of jobs")

        filters = []

        if group_id is not None:
            filters.append(models.Resource.group_id == group_id)

        if search_string:
            filters.append(
                construct_sql_query_filters(search_string, SEARCHABLE_FIELDS)
            )

        stmt = (
            select(func.count(models.Job.resource_id))
            .join(models.Resource)
            .where(
                *filters,
                models.Resource.is_deleted == False,  # noqa: E712
                models.Resource.latest_snapshot_id == models.Job.resource_snapshot_id,
            )
        )
        total_num_jobs = db.session.scalars(stmt).first()

        if total_num_jobs is None:
            log.error(
                "The database query returned a None when counting the number of "
                "groups when it should return a number.",
                sql=str(stmt),
            )
            raise BackendDatabaseError

        if total_num_jobs == 0:
            return [], total_num_jobs

        jobs_stmt = (
            select(models.Job)
            .join(models.Resource)
            .join(models.Job.experiment_job)
            .join(models.ExperimentJob.experiment)
            .join(models.Job.entry_point_job)
            .join(models.EntryPointJob.entry_point)
            .join(models.Job.queue_job)
            .join(models.QueueJob.queue)
            .where(
                *filters,
                models.Resource.is_deleted == False,  # noqa: E712
                models.Resource.latest_snapshot_id == models.Job.resource_snapshot_id,
            )
            .offset(page_index)
            .limit(page_length)
        )

        if sort_by_string and sort_by_string in SORTABLE_FIELDS:
            sort_column = SORTABLE_FIELDS[sort_by_string]
            if descending:
                sort_column = sort_column.desc()
            else:
                sort_column = sort_column.asc()
            jobs_stmt = jobs_stmt.order_by(sort_column)
        elif sort_by_string and sort_by_string not in SORTABLE_FIELDS:
            raise SortParameterValidationError(
                EntityType.JOB.db_table_name, sort_by_string
            )

        jobs = list(db.session.scalars(jobs_stmt).all())
        return (
            _build_job_dict(jobs, self._swaps_retrieval_service, log, self._rq_service),
            total_num_jobs,
        )


class JobIdService(object):
    """The service methods for registering and managing jobs by their unique id."""

    @inject
    def __init__(
        self, swaps_retrieval_service: SwapsRetrievalService, rq_service: RQServiceV1
    ) -> None:
        self._swaps_retrieval_service = swaps_retrieval_service
        self._rq_service = rq_service

    def get(
        self,
        job_id: int,
        **kwargs,
    ) -> utils.JobDict:
        """Get the latest snapshot and related read data for a job.

        Args:
            job_id: The job's resource ID.
            **kwargs: Optional request logger under ``log``.

        Returns:
            The job snapshot, registered artifacts, and task names for its swaps.

        Raises:
            EntityDoesNotExistError: The job does not exist or has been deleted.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job by id", job_id=job_id)

        job = _get_current_job(job_id)

        artifacts_stmt = (
            select(models.Artifact)
            .join(models.Resource)
            .where(
                models.Artifact.job_id == job_id,
                models.Resource.is_deleted == False,  # noqa: E712
            )
        )
        artifacts = list(db.session.scalars(artifacts_stmt).all())

        worker_count: int | None
        try:
            worker_count = self._rq_service.workers_for_queue(job.queue_job.queue.name)
        except RedisUnavailableError:
            worker_count = None

        return utils.JobDict(
            job=job,
            artifacts=artifacts,
            has_draft=False,
            queue_known_worker_count=worker_count,
            swap_task_names=_build_swap_task_name_lookup(
                job, self._swaps_retrieval_service, log
            ),
        )

    def delete(self, job_id: int, **kwargs) -> dict[str, Any]:
        """Delete a job.

        Args:
            job_id: The unique id of the job.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        stmt = select(models.Resource).filter_by(
            resource_id=job_id,
            resource_type=EntityType.JOB.db_table_name,
            is_deleted=False,
        )
        job_resource = db.session.scalars(stmt).first()

        if job_resource is None:
            raise EntityDoesNotExistError(EntityType.JOB, job_id=job_id)

        deleted_resource_lock = models.ResourceLock(
            resource_lock_type="delete",
            resource=job_resource,
        )
        db.session.add(deleted_resource_lock)
        db.session.commit()
        log.debug("Job deleted", job_id=job_id)

        return {"status": "Success", "id": [job_id]}

    def get_parameter_values(
        self, job_id: int, **kwargs
    ) -> list[models.EntryPointParameterValue]:
        """Run a query to get the parameter values for the job.

        Args:
            job_id: The ID of the job to get the parameter values for.
            logger: A structlog logger object to use for logging. A new logger will be
                created if None.

        Returns:
            The parameter values for the job.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())  # noqa: F841

        entry_point_param_values_stmt = select(models.EntryPointParameterValue).where(
            models.EntryPointParameterValue.job_resource_id == job_id,
        )
        return list(db.session.scalars(entry_point_param_values_stmt).unique().all())

    def get_artifact_values(
        self, job_id: int, **kwargs
    ) -> list[models.EntryPointArtifactParameterValue]:
        """Run a query to get the artfiact values for the job.

        Args:
            job_id: The ID of the job to get the artifact values for.
            logger: A structlog logger object to use for logging. A new logger will be
                created if None.

        Returns:
            The parameter values for the job.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())  # noqa: F841

        entry_point_artifact_values_stmt = select(
            models.EntryPointArtifactParameterValue
        ).where(
            models.EntryPointArtifactParameterValue.job_resource_id == job_id,
        )
        return list(db.session.scalars(entry_point_artifact_values_stmt).unique().all())


class JobConfigService(object):
    """Service to retrieve the rendered YAML configuration for a Job."""

    @inject
    def __init__(
        self,
        entrypoint_config_service: EntrypointConfigService,
    ) -> None:
        self._entrypoint_config_service = entrypoint_config_service

    def get(self, job_id: int, **kwargs) -> dict[str, Any]:
        """Return the rendered YAML configuration dictionary for the given job.

        Args:
            job_id: The unique identifier of the Job.

        Returns:
            A dictionary matching JobConfigSchema.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        job_stmt = (
            select(models.Job)
            .join(models.EntryPointJob)
            .join(models.EntryPoint)
            .where(models.Job.resource_id == job_id)
        )
        job = db.session.scalars(job_stmt).first()

        if job is None:
            raise EntityDoesNotExistError(EntityType.JOB, job_id=job_id)

        swap_choices = {swap.swap_name: swap.task_alias for swap in job.job_swaps}

        entrypoint = job.entry_point_job.entry_point

        rendered: dict[str, Any] = self._entrypoint_config_service.get_config(
            id=entrypoint.resource_id,
            snapshotId=entrypoint.resource_snapshot_id,
            log=log,
            swap_choices=swap_choices,
        )

        return rendered


class JobIdStatusService(object):
    """The service methods for retrieving the status of a job by unique id."""

    @inject
    def __init__(
        self,
    ) -> None:
        """Initialize the job status service.

        All arguments are provided via dependency injection.
        """
        pass

    def get(
        self,
        job_id: int,
        **kwargs,
    ) -> dict[str, Any]:
        """Fetch a job's status by its unique id.

        Args:
            job_id: The unique id of the job.

        Returns:
            The status message job object if found, otherwise an error message.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job status by id", job_id=job_id)

        stmt = (
            select(models.Job)
            .join(models.Resource)
            .where(
                models.Job.resource_id == job_id,
                models.Job.resource_snapshot_id == models.Resource.latest_snapshot_id,
                models.Resource.is_deleted == False,  # noqa: E712
            )
        )
        job = db.session.scalars(stmt).first()

        if job is None:
            raise EntityDoesNotExistError(EntityType.JOB, job_id=job_id)

        return {"status": job.status, "id": job.resource_id}


class JobIdMetricsService(object):
    """The service methods for retrieving the metrics of a job by unique id."""

    @inject
    def __init__(self, job_id_service: JobIdService) -> None:
        """Initialize the job metrics service.

        All arguments are provided via dependency injection.

        """
        self._job_id_service = job_id_service

    def get(
        self,
        job_id: int,
        **kwargs,
    ) -> list[dict[str, Any]]:
        """Fetch a job's metrics by its unique id.

        Args:
            job_id: The unique id of the job.

        Returns:
            The metrics for the requested job if found, otherwise an error message.
        """

        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job metrics by id", job_id=job_id)

        stmt = select(models.JobMetric).where(
            models.JobMetric.is_latest, models.JobMetric.job_resource_id == job_id
        )
        job_metrics = list(db.session.scalars(stmt).all())

        return [
            {
                "name": job_metric.name,
                "value": job_metric.value
                if job_metric.special_value is None
                else job_metric.special_value,
            }
            for job_metric in job_metrics
        ]

    def update(
        self,
        job_id: int,
        metric_name: str,
        metric_value: float,
        metric_step: int,
        metric_timestamp: datetime.datetime | None,
        **kwargs,
    ) -> dict[str, Any]:
        """Update a job's metrics by its unique id.

        Args:
            job_id: The unique id of the job.
            metric_name: The name of the metric to create or update.
            metric_value: The value of the metric being updated.

        Returns:
            The metric dictionary passed in if successful, otherwise an error message.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Update job metrics by id", job_id=job_id)

        job_dict = self._job_id_service.get(job_id, error_if_not_found=True)

        job = job_dict["job"]

        stmt = select(models.JobMetric).where(
            models.JobMetric.step == metric_step,
            models.JobMetric.job_resource_id == job_id,
            models.JobMetric.name == metric_name,
        )

        metric: models.JobMetric | None = db.session.scalars(stmt).first()

        value, special_value = _prepare_metric_value(metric_value)
        ts = (
            metric_timestamp
            if metric_timestamp is not None
            else datetime.datetime.now(tz=datetime.timezone.utc)
        )

        if metric is None:
            new_metric = models.JobMetric(
                name=metric_name,
                value=value,
                special_value=special_value,
                step=metric_step,
                timestamp=ts,
                job_resource=job.resource,
            )

            db.session.add(new_metric)
        else:
            metric.value = metric_value
            metric.special_value = special_value
            metric.timestamp = ts

        db.session.commit()

        return {
            "name": metric_name,
            "value": value if special_value is None else special_value,
        }


class JobIdMetricsSnapshotsService(object):
    """The service methods for retrieving the historical metrics of a
    job by unique id and metric name."""

    @inject
    def __init__(
        self,
        job_id_mlflowrun_service: "JobIdMlflowrunService",
        job_run_store: JobRunStoreProtocol,
    ) -> None:
        """Initialize the job metrics snapshots service.

        All arguments are provided via dependency injection.
        """
        self._job_id_mlflowrun_service = job_id_mlflowrun_service
        self._job_run_store = job_run_store

    def get(
        self,
        job_id: int,
        metric_name: str,
        page_index: int,
        page_length: int,
        **kwargs,
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch a job's metrics by its unique id and metric name.

        Args:
            job_id: The unique id of the job.
            metric_name: The name of the metric.
            page_index: The index of the first page to be returned.
            page_length: The maximum number of experiments to be returned.
        Returns:
            The metric history for the requested job and metric if found,
            otherwise an error message.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get job metric history by id and name",
            job_id=job_id,
            metric_name=metric_name,
        )

        job_metrics_stmt = select(models.JobMetric).where(
            models.JobMetric.job_resource_id == job_id,
            models.JobMetric.name == metric_name,
        )

        history = list(db.session.scalars(job_metrics_stmt).unique().all())

        metrics_page = [
            {
                "name": metric.name,
                "value": metric.value
                if metric.special_value is None
                else metric.special_value,
                "step": metric.step,
                "timestamp": metric.timestamp,
            }
            for metric in history[
                page_index * page_length : (page_index + 1) * page_length
            ]
        ]
        return metrics_page, len(history)


class ExperimentJobService(object):
    """The service methods for submitting and retrieving jobs within an experiment
    namespace."""

    @inject
    def __init__(
        self,
        experiment_id_service: ExperimentIdService,
        job_service: JobService,
        swaps_retrieval_service: SwapsRetrievalService,
        rq_service: RQServiceV1,
    ) -> None:
        """Initialize the ExperimentIdJob service.

        All arguments are provided via dependency injection.

        Args:
            experiment_id_service: An ExperimentIdService object.
            job_service: A JobService object.
        """
        self._experiment_id_service = experiment_id_service
        self._job_service = job_service
        self._swaps_retrieval_service = swaps_retrieval_service
        self._rq_service = rq_service

    def create(
        self,
        experiment_id: int,
        queue_id: int,
        entrypoint_id: int,
        values: dict[str, str],
        artifact_values: dict[str, dict[str, int]],
        description: str,
        timeout: str,
        entrypoint_snapshot_id: int | None = None,
        swaps: list[dict[str, str]] | None = None,
        **kwargs,
    ) -> utils.JobDict:
        """Create a new job within an experiment.

        Args:
            experiment_id: The unique id for the experiment this job is under.
            queue_id: The unique id for the queue this job will execute on.
            entrypoint_id: The unique id for the entrypoint defining the job.
            values: The parameter values passed to the entrypoint to configure the job.
            artifact_values: The artifact values passed to the entrypoint to configure
                the job.
            description: The description of the job.
            timeout: The length of time the job will run before timing out.
            group_id: The group that will own the job.

        Returns:
            The newly created job object.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        return self._job_service.create(
            experiment_id=experiment_id,
            queue_id=queue_id,
            entrypoint_id=entrypoint_id,
            values=values,
            artifact_value_ids=artifact_values,
            description=description,
            timeout=timeout,
            entrypoint_snapshot_id=entrypoint_snapshot_id,
            swaps=swaps,
            log=log,
        )

    def get(
        self,
        experiment_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        **kwargs,
    ) -> tuple[list[utils.JobDict], int]:
        """Fetch a list of jobs for a given experiment, optionally filtering by search
        string and paging parameters.

        Args:
            experiment_id: The unique id of the experiment.
            search_string: A search string used to filter results.
            page_index: The index of the first page to be returned.
            page_length: The maximum number of experiments to be returned.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.

        Returns:
            A tuple containing a list of jobs and the total number of jobs matching the
            query.

        Raises:
            EntityDoesNotExistError: If the experiment is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get full list of jobs for experiment", experiment_id=experiment_id)

        filters = []

        if search_string:
            filters.append(
                construct_sql_query_filters(search_string, SEARCHABLE_FIELDS)
            )

        cte_job_ids = (
            select(models.ExperimentJob.job_resource_id)
            .join(models.Resource)
            .where(
                models.ExperimentJob.experiment_id == experiment_id,
                models.Resource.is_deleted == False,  # noqa: E712
            )
            .cte()
        )
        stmt = (
            select(func.count(models.Job.resource_id))
            .join(models.Resource)
            .where(
                *filters,
                models.Job.resource_id.in_(select(cte_job_ids)),
                models.Resource.is_deleted == False,  # noqa: E712
                models.Resource.latest_snapshot_id == models.Job.resource_snapshot_id,
            )
        )
        total_num_jobs = db.session.scalars(stmt).first()

        if total_num_jobs is None:
            log.error(
                "The database query returned a None when counting the number of "
                "experiment jobs when it should return a number.",
                sql=str(stmt),
            )
            raise BackendDatabaseError

        if total_num_jobs == 0:
            return [], total_num_jobs

        jobs_stmt = (
            select(models.Job)
            .join(models.Resource)
            .join(models.Job.entry_point_job)
            .join(models.EntryPointJob.entry_point)
            .join(models.Job.queue_job)
            .join(models.QueueJob.queue)
            .where(
                *filters,
                models.Job.resource_id.in_(select(cte_job_ids)),
                models.Resource.is_deleted == False,  # noqa: E712
                models.Resource.latest_snapshot_id == models.Job.resource_snapshot_id,
            )
            .offset(page_index)
            .limit(page_length)
        )

        if sort_by_string and sort_by_string in SORTABLE_FIELDS:
            sort_column = SORTABLE_FIELDS[sort_by_string]
            if descending:
                sort_column = sort_column.desc()
            else:
                sort_column = sort_column.asc()
            jobs_stmt = jobs_stmt.order_by(sort_column)
        elif sort_by_string and sort_by_string not in SORTABLE_FIELDS:
            raise SortParameterValidationError(
                EntityType.JOB.db_table_name, sort_by_string
            )

        jobs = list(db.session.scalars(jobs_stmt).all())
        return (
            _build_job_dict(jobs, self._swaps_retrieval_service, log, self._rq_service),
            total_num_jobs,
        )


class ExperimentJobIdService(object):
    """The service methods for getting or deleting a specific job within an experiment
    namespace."""

    @inject
    def __init__(
        self, experiment_id_service: ExperimentIdService, job_id_service: JobIdService
    ) -> None:
        """Initialize the ExperimentIdJob service.

        All arguments are provided via dependency injection.

        Args:
            experiment_id_service: An ExperimentIdService object.
            job_service: A JobService object.
        """
        self._experiment_id_service = experiment_id_service
        self._job_id_service = job_id_service

    def get(self, experiment_id: int, job_id: int, **kwargs) -> utils.JobDict:
        """Fetch a job by its unique id under a given experiment namespace.

        Args:
            experiment_id: The unique id of the experiment.
            job_id: The unique id of the job.

        Returns:
            The job object if found, otherwise None.

        Raises:
            EntityDoesNotExistError: If the job associated with the experiment
                is not found.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        experiment_job_stmt = select(models.ExperimentJob).where(
            models.ExperimentJob.experiment_id == experiment_id,
            models.ExperimentJob.job_resource_id == job_id,
        )
        experiment_job = db.session.scalar(experiment_job_stmt)

        if experiment_job is None:
            raise EntityDoesNotExistError(
                EntityType.JOB, job_id=job_id, experiment_id=experiment_id
            )

        return self._job_id_service.get(job_id=job_id, log=log)

    def delete(self, experiment_id: int, job_id: int, **kwargs) -> dict[str, Any]:
        """Delete a job.

        Args:
            experiment_id: The unique id of the experiment.
            job_id: The unique id of the job.

        Returns:
            A dictionary reporting the status of the request.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())

        experiment_job_stmt = select(models.ExperimentJob).where(
            models.ExperimentJob.experiment_id == experiment_id,
            models.ExperimentJob.job_resource_id == job_id,
        )
        experiment_job = db.session.scalar(experiment_job_stmt)

        if experiment_job is None:
            raise EntityDoesNotExistError(
                EntityType.JOB, job_id=job_id, experiment_id=experiment_id
            )

        return self._job_id_service.delete(
            job_id=job_id,
            log=log,
        )


class ExperimentJobIdStatusService(object):
    """The service methods for retrieving the status of a job by unique id."""

    @inject
    def __init__(
        self,
        experiment_job_id_service: ExperimentJobIdService,
    ) -> None:
        """Initialize the job status service.

        All arguments are provided via dependency injection.

        Args:
            experiment_job_id_service: An ExperimentJobIdService object.
        """
        self._experiment_job_id_service = experiment_job_id_service

    def get(
        self,
        experiment_id: int,
        job_id: int,
        **kwargs,
    ) -> dict[str, Any]:
        """Fetch a job's status by its unique id.

        Args:
            experiment_id: The unique id of the experiment.
            job_id: The unique id of the job.

        Returns:
            The status message job object if found, otherwise an error message.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job status by id", job_id=job_id)

        job_dict = self._experiment_job_id_service.get(
            experiment_id, job_id, error_if_not_found=True, log=log
        )
        job = job_dict["job"]

        return {"status": job.status, "id": job.resource_id}

    def modify(
        self,
        experiment_id: int,
        job_id: int,
        status: str,
        commit: bool = True,
        **kwargs,
    ) -> dict[str, Any] | None:
        """Apply a permitted lifecycle transition to an experiment's job.

        Save each transition as a new job snapshot.

        Args:
            experiment_id: The unique id of the experiment.
            job_id: The unique id of the job.
            status: The resulting status in a permitted lifecycle transition.
            commit: If true, persist the snapshot before returning. Otherwise the
                caller owns the pending transaction.
            **kwargs: Optional request logger under ``log``.

        Returns:
            The job ID and resulting status.

        Raises:
            EntityDoesNotExistError: The job does not belong to the experiment or
                one of the resources does not exist.
            JobInvalidStatusTransitionError: The requested transition is invalid
                for the current status.
        """

        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Modify job status by id", job_id=job_id, status=status)

        job_dict = self._experiment_job_id_service.get(experiment_id, job_id, log=log)
        job = job_dict["job"]

        if status not in JOB_STATUS_TRANSITIONS.get(job.status, set()):
            raise JobInvalidStatusTransitionError

        new_job = _add_job_status_snapshot(job, status)

        if commit:
            db.session.commit()
            log.debug(
                "Job status modification successful",
                job_id=job_id,
                status=status,
            )

        return {"status": new_job.status, "id": job.resource_id}


class ExperimentJobIdMlflowrunService(object):
    """Read an assigned MLflow run ID for a job."""

    @inject
    def __init__(
        self,
        experiment_job_id_service: ExperimentJobIdService,
    ) -> None:
        """Initialize the job status service.

        All arguments are provided via dependency injection.

        Args:
            experiment_job_id_service: An ExperimentJobIdService object.
        """
        self._experiment_job_id_service = experiment_job_id_service

    def get(
        self,
        experiment_id: int,
        job_id: int,
        **kwargs,
    ) -> dict[str, Any]:
        """Fetch a job's mlflow run id by its unique id.

        Args:
            experiment_id: The unique id of the experiment.
            job_id: The unique id of the job.

        Returns:
            The status message job object if found, otherwise an error message.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job status by id", job_id=job_id)

        job_dict = self._experiment_job_id_service.get(
            experiment_id, job_id, error_if_not_found=True, log=log
        )
        job = job_dict["job"]

        mlflow_run_id = (
            job.mlflow_run.mlflow_run_id.hex if job.mlflow_run is not None else None
        )
        return {"mlflow_run_id": mlflow_run_id}


class JobIdMlflowrunService(object):
    """Read an assigned MLflow run ID for a job."""

    @inject
    def __init__(
        self,
        job_id_service: JobIdService,
    ) -> None:
        """Initialize the job status service.

        All arguments are provided via dependency injection.

        Args:
            job_id_service: An JobIdService object.
        """
        self._job_id_service = job_id_service

    def get(
        self,
        job_id: int,
        **kwargs,
    ) -> str | None:
        """Fetch a job's mlflow run id by its unique id.

        Args:
            job_id: The unique id of the job.

        Returns:
            The MlflowRun id of the job object, otherwise None if the job exists but
            does not yet have an mlflow run ID.

        Raises:
            EntityDoesNotExistError: If the job is not found
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job status by id", job_id=job_id)

        job_dict = self._job_id_service.get(job_id, log=log)
        job = job_dict["job"]

        return job.mlflow_run.mlflow_run_id.hex if job.mlflow_run is not None else None


class ExperimentMetricsService(object):
    """The service methods for retrieving metrics attached to jobs in the experiment."""

    @inject
    def __init__(
        self,
        experiment_jobs_service: ExperimentJobService,
        job_id_metrics_service: JobIdMetricsService,
    ) -> None:
        """Initialize the experiment service.

        All arguments are provided via dependency injection.
        """
        self._job_id_metrics_service = job_id_metrics_service
        self._experiment_jobs_service = experiment_jobs_service

    def get(
        self,
        experiment_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        sort_by_string: str,
        descending: bool,
        **kwargs,
    ):
        """Get a list of jobs and the latest metrics associated with each.

        Args:
            experiment_id: The unique id of the experiment.
            error_if_not_found: If True, raise an error if the experiment is not found.
                Defaults to False.

        Returns:
            The list of jobs and the metrics associated with them.

        Raises:
            EntityDoesNotExistError: If the experiment is not found and
                `error_if_not_found` is True.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Get metrics for all jobs for an experiment by resource id",
            resource_id=experiment_id,
        )

        jobs, num_jobs = self._experiment_jobs_service.get(
            experiment_id,
            search_string=search_string,
            page_index=page_index,
            page_length=page_length,
            sort_by_string=sort_by_string,
            descending=descending,
            **kwargs,
        )

        job_ids = [job["job"].resource_id for job in jobs]

        metrics_for_jobs = [
            {"id": job_id, "metrics": self._job_id_metrics_service.get(job_id)}
            for job_id in job_ids
        ]
        return metrics_for_jobs, num_jobs


class JobLogService(object):
    @inject
    def __init__(self, job_id_service: JobIdService):
        self._job_id_service = job_id_service

    def add_logs(
        self, job_resource_id: int, records: Iterable[dict[str, Any]], **kwargs
    ) -> list[dict[str, Any]]:
        """
        Add the given log records to the database.

        Args:
            job_resource_id: The resource ID of a job
            records: An iterable of dicts, where each dict complies with the
                JobLogRecordSchema marshmallow schema (after loading).
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Add job logs", job_id=job_resource_id)
        job_dict = self._job_id_service.get(job_resource_id, error_if_not_found=True)
        # can't be None since error_if_not_found is True: the .get() call would
        # error instead of returning None.
        assert job_dict is not None

        job = job_dict["job"]
        job_logs: list[models.JobLog] = []

        for record in records:
            job_log = models.JobLog(
                severity=record["severity"].name,
                logger_name=record["logger_name"],
                message=record["message"],
                job_resource=job.resource,
            )
            db.session.add(job_log)
            job_logs.append(job_log)

        db.session.commit()
        response = [
            {
                "severity": JobLogSeverity[log.severity],
                "logger_name": log.logger_name,
                "message": log.message,
                "created_on": log.created_on,
            }
            for log in job_logs
        ]
        return response

    def get_logs(
        self,
        job_resource_id: int,
        index: int,
        page_length: int,
        search_string: str,
        sort_by_string: str,
        descending: bool,
        severity: list[str] | None = None,
        **kwargs,
    ) -> tuple[list[dict[str, Any]], int]:
        """
        Get log records from the database, for the given job.

        Args:
            job_resource_id: The resource ID of a job
            index: Zero-based index of the first log record to return
            page_length: The number of records to return
            search_string: A search string used to filter results.
            sort_by_string: The name of the column to sort.
            descending: Boolean indicating whether to sort by descending or not.
            severity: list of severities to filter by

        Returns:
            A 2-tuple including (1) The list of records comprising this page,
            each complying with JobLogRecordSchema, and (2) the total number of
            records across all pages.
        """

        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Get job logs", job_id=job_resource_id)

        filters = []

        if search_string:
            filters.append(
                construct_sql_query_filters(search_string, SEARCHABLE_LOG_FIELDS)
            )

        count_stmt = (
            select(func.count())
            .select_from(models.JobLog)
            .where(*filters, models.JobLog.job_resource_id == job_resource_id)
        )
        if severity:
            count_stmt = count_stmt.where(models.JobLog.severity.in_(severity))
        total_count = db.session.scalar(count_stmt)
        # "select count(*) ..." can't produce None
        assert total_count is not None

        page_stmt = (
            select(models.JobLog)
            .where(*filters, models.JobLog.job_resource_id == job_resource_id)
            .offset(index)
            .limit(page_length)
        )

        if severity:
            page_stmt = page_stmt.where(models.JobLog.severity.in_(severity))

        if sort_by_string and sort_by_string in SORTABLE_LOG_FIELDS:
            sort_column = SORTABLE_LOG_FIELDS[sort_by_string]
            sort_column = sort_column.desc() if descending else sort_column.asc()
            # primary: user sort, secondary: id
            page_stmt = page_stmt.order_by(sort_column, models.JobLog.id)
        elif sort_by_string:
            raise SortParameterValidationError(
                EntityType.JOB.db_table_name, sort_by_string
            )
        else:
            # default: just by id
            page_stmt = page_stmt.order_by(models.JobLog.id)

        log_objs = db.session.scalars(page_stmt)

        records = []
        for log_obj in log_objs:
            record = {
                "severity": JobLogSeverity[log_obj.severity],
                "logger_name": log_obj.logger_name,
                "message": log_obj.message,
                "created_on": log_obj.created_on,
            }
            records.append(record)

        return records, total_count


def _build_swap_task_name_lookup(
    job: models.Job,
    swaps_retrieval_service: SwapsRetrievalService,
    logger: BoundLogger,
) -> dict[tuple[int, str, str], str]:
    if not job.job_swaps:
        return {}

    entrypoint = job.entry_point_job.entry_point
    available_swaps = swaps_retrieval_service.get_swaps(
        entrypoint_id=entrypoint.resource_id,
        entrypoint_snapshot_id=entrypoint.resource_snapshot_id,
        logger=logger,
    )

    return {
        (
            swap["plugin_file_resource_snapshot_id"],
            swap["swap_name"],
            swap["task_alias"],
        ): swap["task_name"]
        for swap in available_swaps
    }


def _build_job_dict(
    jobs: list[models.Job],
    swaps_retrieval_service: SwapsRetrievalService,
    logger: BoundLogger,
    rq_service: RQServiceV1,
) -> list[utils.JobDict]:
    queue_names = {job.queue_job.queue.name for job in jobs}
    worker_counts: dict[str, int | None] = dict.fromkeys(queue_names)
    for name in queue_names:
        try:
            worker_counts[name] = rq_service.workers_for_queue(name)
        except RedisUnavailableError:
            break

    job_dicts: dict[int, utils.JobDict] = {
        job.resource_id: utils.JobDict(
            job=job,
            artifacts=[],
            has_draft=False,
            queue_known_worker_count=worker_counts[job.queue_job.queue.name],
            swap_task_names=_build_swap_task_name_lookup(
                job, swaps_retrieval_service, logger
            ),
        )
        for job in jobs
    }

    job_ids = [job.resource_id for job in jobs]
    artifacts_stmt = (
        select(models.Artifact)
        .join(models.Resource)
        .where(
            models.Artifact.job_id.in_(job_ids),
            models.Resource.is_deleted == False,  # noqa: E712
        )
    )
    for artifact in db.session.scalars(artifacts_stmt).all():
        job_dicts[artifact.job_id]["artifacts"].append(artifact)

    return list(job_dicts.values())


def _prepare_metric_value(metric_value: float) -> tuple[float, str | None]:
    """Prepare a metric value for storage in database.

    Used to detect if the float is a special value (NaN, +Inf, -Inf), which needs
    special handling before it can be stored in a database.

    Args:
        metric_value: The metric value to prepare, may be a special value
            (float("nan"), float("inf"), float("-inf)).

    Returns:
        A tuple containing the prepared metric value and a special value string
        if applicable.
    """
    is_special_value = math.isnan(metric_value) or math.isinf(metric_value)
    special_value = str(metric_value) if is_special_value else None
    value = 0.0 if is_special_value else metric_value
    return value, special_value
