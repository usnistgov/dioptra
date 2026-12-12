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
from typing import Final

import structlog
from redis import Redis
from redis.exceptions import ConnectionError, TimeoutError
from rq.queue import Queue as RQQueue
from rq.utils import parse_timeout
from rq.worker import Worker as RQWorker
from structlog.stdlib import BoundLogger

from dioptra.restapi.errors import RedisUnavailableError

LOGGER: BoundLogger = structlog.stdlib.get_logger()

TIMEOUT_24_HOURS: Final[int] = 24 * 3600
RUN_V1_DIOPTRA_JOB_FUNC: Final[str] = "dioptra.rq.tasks.run_v1_dioptra_job"


class JobEnqueueRejectedError(Exception):
    """RQ could not prepare a job locally, before any attempt to enqueue it."""


class RQServiceV1(object):
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    def submit(
        self,
        job_id: int,
        experiment_id: int,
        queue: str,
        timeout: str | None = None,
    ) -> None:
        """Submit an existing Dioptra job to the named RQ queue.

        The payload contains the job and experiment IDs. The worker uses those
        identifiers to fetch its saved configuration and run from the API.

        Args:
            job_id: ID of the committed Dioptra job.
            experiment_id: ID of the experiment containing the job.
            queue: Name of the target RQ queue.
            timeout: RQ execution time limit. An empty value uses 24 hours.

        Raises:
            JobEnqueueRejectedError: Local preparation failed before delivery.
            Exception: RQ failed during the enqueue attempt. Redis may have accepted
                the job even though the caller received an exception.
        """
        log: BoundLogger = LOGGER.new()

        cmd_kwargs = {
            "job_id": job_id,
            "experiment_id": experiment_id,
        }

        log.info(
            "Enqueuing job",
            function=RUN_V1_DIOPTRA_JOB_FUNC,
            job_id=job_id,
            cmd_kwargs=cmd_kwargs,
            timeout=timeout,
        )

        try:
            rq_queue = self.redis_queue(queue)
            rq_job = rq_queue.create_job(
                RUN_V1_DIOPTRA_JOB_FUNC,
                kwargs=cmd_kwargs,
                job_id=str(job_id),
                timeout=parse_timeout(timeout or None),
            )
        except Exception as error:
            raise JobEnqueueRejectedError(
                "The queue service could not prepare the job for enqueueing."
            ) from error

        rq_queue.enqueue_job(rq_job)

    def redis_queue(self, queue: str) -> RQQueue:
        return RQQueue(queue, default_timeout=TIMEOUT_24_HOURS, connection=self._redis)

    def workers_for_queue(self, queue: str) -> int:
        """Count known workers for a given queue name."""
        try:
            return len(RQWorker.all(queue=self.redis_queue(queue)))
        except (ConnectionError, TimeoutError) as error:
            raise RedisUnavailableError from error
