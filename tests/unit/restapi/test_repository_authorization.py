"""Repository boundaries work without service decorators or ORM event guards."""

import datetime
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from werkzeug.exceptions import Forbidden, NotFound

from dioptra.restapi.authorization.authorizer import (
    authorization_for_call,
    bind_authorizer,
)
from dioptra.restapi.authorization.decorators import (
    GroupTarget,
    ResourceTarget,
    UserTarget,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository.artifacts import ArtifactRepository
from dioptra.restapi.db.repository.drafts import DraftsRepository, DraftType
from dioptra.restapi.db.repository.groups import GroupRepository
from dioptra.restapi.db.repository.jobs import JobRepository
from dioptra.restapi.db.repository.plugins import PluginRepository
from dioptra.restapi.db.repository.queues import QueueRepository
from dioptra.restapi.db.repository.snapshots import SnapshotRepository
from dioptra.restapi.db.repository.tags import TagRepository
from dioptra.restapi.db.repository.utils import DeletionPolicy
from dioptra.restapi.errors import DraftDoesNotExistError, PluginTaskDoesNotExistError
from dioptra.restapi.v1.entity_types import EntityType


def test_trusted_setup_does_not_bypass_request_authorization(db_session, flask_app):
    db_session.info["trusted_setup"] = True
    assert authorization_for_call(db_session) is None
    with flask_app.test_request_context("/api/v1/queues/"):
        with pytest.raises(Forbidden):
            authorization_for_call(db_session)


def test_binding_accepts_loaded_objects_but_rejects_actor_switch(db_session, account):
    user = account.user
    user_id = user.user_id
    user.username = "pending-change"
    auth = bind_authorizer(db_session, user_id)
    assert user in db_session.dirty
    assert bind_authorizer(db_session, user_id) is auth
    with pytest.raises(Forbidden, match="Cannot change session identity"):
        bind_authorizer(db_session, user_id + 1)
    assert db_session.info["authorizer"] is auth


@pytest.fixture
def repositories(db_session, fake_data):
    owner = m.User("repo_owner", "password")
    reader = m.User("repo_reader", "password")
    outsider = m.User("repo_outsider", "password")
    private = m.Group("private", owner, public=False)
    public = m.Group("public", outsider, public=True)
    db_session.info["trusted_setup"] = True
    for group in (private, public):
        GroupRepository(db_session).create(group)
    db_session.info.pop("trusted_setup")
    private.members.append(m.GroupMember(True, False, False, False, reader))
    objects = {}
    for key, user, group in (("private", owner, private), ("public", outsider, public)):
        plugin = m.Plugin(key, m.Resource("plugin", group), user, key)
        file = m.PluginFile(
            key, m.Resource("plugin_file", group), user, f"{key}.py", ""
        )
        association = m.PluginPluginFile(plugin, file)
        task = m.FunctionTask(
            file=file,
            plugin_task_name="task",
            input_parameters=[],
            output_parameters=[],
        )
        queue = m.Queue(key, m.Resource("queue", group), user, key)
        job = m.Job(
            description=key,
            resource=m.Resource("job", group),
            creator=user,
            timeout="1h",
            status="queued",
        )
        entrypoint = fake_data.entry_point(user, group, queue)
        experiment = fake_data.experiment(user, group)
        job.entry_point_job = m.EntryPointJob(
            job_resource=job.resource,
            entry_point=entrypoint,
            entry_point_parameter_values=[],
            entry_point_artifact_parameter_values=[],
        )
        job.experiment_job = m.ExperimentJob(
            job_resource=job.resource, experiment=experiment
        )
        job.queue_job = m.QueueJob(job_resource=job.resource, queue=queue)
        metric = m.JobMetric(
            name="score",
            value=1.0,
            special_value=None,
            step=0,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
            job_resource=job.resource,
        )
        tag = m.Tag(key, group, user)
        draft = m.DraftResource(
            resource_type="queue",
            creator=user,
            target_owner=group,
            payload={
                "resource_id": None,
                "base_resource_id": None,
                "resource_snapshot_id": None,
                "resource_data": {},
            },
        )
        db_session.add_all(
            [plugin, file, association, task, queue, job, metric, tag, draft]
        )
        objects[key] = {
            "plugin": plugin,
            "file": file,
            "task": task,
            "queue": queue,
            "job": job,
            "tag": tag,
            "draft": draft,
        }
    db_session.flush()
    ids = {
        key: {
            name: obj.resource_id
            if isinstance(obj, m.ResourceSnapshot)
            else obj.task_id
            if isinstance(obj, m.PluginTask)
            else obj.tag_id
            if isinstance(obj, m.Tag)
            else obj.draft_resource_id
            for name, obj in values.items()
        }
        for key, values in objects.items()
    }
    ids["private"]["snapshot"] = objects["private"]["queue"].resource_snapshot_id
    ids["private"]["file_snapshot"] = objects["private"]["file"].resource_snapshot_id
    ids["public"]["group"] = public.group_id
    actors = {
        "owner": owner.user_id,
        "reader": reader.user_id,
        "outsider": outsider.user_id,
    }

    @contextmanager
    def open_session(actor="outsider"):
        with Session(
            bind=db_session.connection(), join_transaction_mode="create_savepoint"
        ) as session:
            bind_authorizer(session, actors[actor])
            yield session, ids, actors[actor]
            session.rollback()

    return open_session


@pytest.mark.parametrize(
    ("repository", "kind"), [(QueueRepository, "queue"), (PluginRepository, "plugin")]
)
def test_collections_filter_before_count_and_page(repositories, repository, kind):
    with repositories() as (session, ids, _):
        repo = repository(session)
        rows, count = repo.get_by_filters_paged(None, [], 0, 1, None, False)
        assert count == 1
        assert [row.resource_id for row in rows] == [ids["public"][kind]]
        assert repo.get_by_filters_paged(None, [], 1, 1, None, False) == ([], 1)
        assert repo.get(ids["private"][kind]) is None
        with pytest.raises(NotFound):
            repo.get_one(ids["private"][kind], DeletionPolicy.ANY)


def test_cached_pending_ownership_cannot_change_guard_target(repositories):
    with repositories() as (session, ids, _):
        plugin = session.scalar(
            sa.select(m.Plugin).where(m.Plugin.resource_id == ids["private"]["plugin"])
        )
        plugin.resource.group_id = ids["public"]["group"]
        with pytest.raises(NotFound):
            PluginRepository(session).delete(plugin)


def test_resource_target_resolves_new_snapshot_not_pending_reparenting(repositories):
    with repositories("owner") as (session, ids, user_id):
        existing = session.scalar(
            sa.select(m.Plugin).where(m.Plugin.resource_id == ids["private"]["plugin"])
        )
        public = session.get(m.Resource, ids["public"]["plugin"])
        resource_id = existing.resource_id
        new = m.Plugin("next", existing.resource, session.get(m.User, user_id), "next")
        auth = session.info["authorizer"]
        with session.no_autoflush:
            assert (
                auth.authorize(Action.UPDATE, ResourceTarget("value"), {"value": new})
                == resource_id
            )
            existing.resource = public
            assert (
                auth.authorize(
                    Action.READ, ResourceTarget("value"), {"value": existing}
                )
                == resource_id
            )


def test_group_target_rejects_existing_resource_destination(repositories):
    with repositories() as (session, ids, _):
        resource = session.get(m.Resource, ids["public"]["plugin"])
        with pytest.raises(Forbidden):
            session.info["authorizer"].authorize(
                Action.CREATE, GroupTarget("value"), {"value": resource}
            )


def test_user_target_defaults_to_bound_actor(repositories):
    with repositories() as (session, _, user_id):
        assert (
            session.info["authorizer"].authorize(
                Action.DELETE_ACCOUNT, UserTarget(), {}
            )
            == user_id
        )


def test_task_access_resolves_persisted_file(repositories):
    with repositories() as (session, ids, _):
        task = session.get(m.PluginTask, ids["private"]["task"])
        task.plugin_file_resource_snapshot_id = session.get(
            m.Resource, ids["public"]["file"]
        ).latest_snapshot_id
        with pytest.raises(NotFound):
            PluginRepository(session).get_one_task(ids["private"]["file"], task.task_id)
        with pytest.raises(PluginTaskDoesNotExistError):
            PluginRepository(session).get_one_task(ids["public"]["file"], task.task_id)


def test_plugin_task_lookup_requires_snapshot_membership(repositories):
    with repositories("owner") as (session, ids, _):
        snapshot_id = session.scalar(
            sa.select(m.Plugin.resource_snapshot_id).where(
                m.Plugin.resource_id == ids["public"]["plugin"]
            )
        )
        repo = PluginRepository(session)
        assert (
            repo.get_one_plugin_task(snapshot_id, ids["public"]["task"]).task_id
            == ids["public"]["task"]
        )
        with pytest.raises(PluginTaskDoesNotExistError):
            repo.get_one_plugin_task(snapshot_id, ids["private"]["task"])


def test_reader_cannot_update_job_or_allocate_artifact_storage(repositories):
    with repositories("reader") as (session, ids, actor_id):
        job_id = ids["private"]["job"]
        repo = JobRepository(session)
        assert repo.get_one(job_id, DeletionPolicy.ANY)
        for operation in (
            lambda: repo.add_logs(job_id, []),
            lambda: repo.set_status(job_id, "started", session.get(m.User, actor_id)),
            lambda: repo.bind_run(job_id, None),
            lambda: repo.set_metric(
                job_id,
                "score",
                2.0,
                None,
                0,
                datetime.datetime.now(datetime.timezone.utc),
            ),
            lambda: ArtifactRepository(session).prepare_registration(
                job_id, ids["public"]["group"]
            ),
        ):
            with pytest.raises(Forbidden):
                operation()
        assert not session.new
        assert repo.get_metric_step(job_id, "score", 0).value == 1.0


def test_metric_batch_filters_hidden_jobs(repositories):
    with repositories() as (session, ids, _):
        results = JobRepository(session).get_latest_metrics_for_jobs(
            [ids["private"]["job"], ids["public"]["job"]]
        )
        assert set(results) == {ids["public"]["job"]}


def test_reader_cannot_add_tasks_to_file(repositories):
    with repositories("reader") as (session, ids, _):
        file = session.get(m.PluginFile, ids["private"]["file_snapshot"])
        with pytest.raises(Forbidden):
            PluginRepository(session).add_plugin_tasks([], [], file, [])


def test_public_nonmember_write_and_rollback(repositories):
    with repositories("owner") as (session, ids, user_id):
        repo = PluginRepository(session)
        plugin = m.Plugin(
            "new",
            m.Resource("plugin", session.get(m.Group, ids["public"]["group"])),
            session.get(m.User, user_id),
            "new",
        )
        repo.create(plugin)
        session.flush()
        resource_id = plugin.resource_id
        repo.delete(plugin)
        session.flush()
        assert repo.get(resource_id) is None
    with repositories("owner") as (session, _, _):
        assert PluginRepository(session).get(resource_id) is None


def test_tags_snapshots_and_drafts_are_repository_scoped(repositories):
    with repositories() as (session, ids, user_id):
        tags = TagRepository(session)
        rows, count = tags.get_by_filters_paged(None, "", 0, 10, "", False)
        assert count == 1 and [tag.tag_id for tag in rows] == [ids["public"]["tag"]]
        with pytest.raises(NotFound):
            tags.set_resource_tags(ids["private"]["queue"], "queue", [])
        with pytest.raises(NotFound):
            SnapshotRepository(session).get_one(
                ids["private"]["queue"],
                ids["private"]["snapshot"],
                m.Queue,
                EntityType.QUEUE,
            )
        drafts = DraftsRepository(session)
        assert drafts.get(ids["private"]["draft"], creator=user_id) is None
        with pytest.raises(DraftDoesNotExistError):
            drafts.delete(ids["private"]["draft"], creator=user_id)
        rows, count = drafts.get_by_filters_paged(DraftType.ANY, "queue", user_id)
        assert count == 1 and [draft.draft_resource_id for draft in rows] == [
            ids["public"]["draft"]
        ]
