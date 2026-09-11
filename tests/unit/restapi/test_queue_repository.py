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
import datetime

import pytest
from sqlalchemy.orm.session import Session as DBSession

import dioptra.restapi.db.models as m
import tests.unit.restapi.lib.helpers as helpers
from dioptra.restapi.db.models.constants import resource_lock_types
from dioptra.restapi.db.repository.utils import DeletionPolicy
from dioptra.restapi.errors import (
    EntityDeletedError,
    EntityDoesNotExistError,
    EntityExistsError,
    MismatchedResourceTypeError,
    UserNotInGroupError,
)
from dioptra.restapi.v1.shared.search_parser import parse_search_text


@pytest.fixture
def queue_snap_setup(queue_repo, account, db_session: DBSession, fake_data):
    queues = [fake_data.queue(account.user, account.group) for _ in range(3)]

    for queue in queues:
        queue_repo.create(queue)

    db_session.commit()

    # 5 versions each of 3 different queues
    latest_snaps = [None] * len(queues)
    for i in range(1, 6):
        for j, queue in enumerate(queues):
            new_snap = m.Queue(
                queue.description, queue.resource, account.user, f"{queue.name}_{i}"
            )
            new_snap.created_on = queue.created_on + datetime.timedelta(hours=i)

            queue_repo.create_snapshot(new_snap)
            db_session.commit()

            latest_snaps[j] = new_snap

    return queues, latest_snaps


def test_queue_create_queue_not_exists(
    queue_repo, account, db_session: DBSession, fake_data
):
    queue = fake_data.queue(account.user, account.group)
    queue_repo.create(queue)
    db_session.commit()

    check_queue = db_session.get(m.Queue, queue.resource_snapshot_id)

    assert check_queue == queue


def test_queue_snapshot_detail(queue_repo, queue_snap_setup):
    queues, latest = queue_snap_setup
    queue = queues[0]
    assert (
        queue_repo.get_one_snapshot(
            queue.resource_id, queue.resource_snapshot_id, DeletionPolicy.ANY
        )
        == queue
    )
    assert (
        queue_repo.get_one_snapshot(
            queue.resource_id, latest[0].resource_snapshot_id, DeletionPolicy.ANY
        )
        == latest[0]
    )
    for resource_id, snapshot_id in [
        (queue.resource_id, queues[1].resource_snapshot_id),
        (queue.resource_id, -1),
        (-1, queue.resource_snapshot_id),
    ]:
        with pytest.raises(EntityDoesNotExistError):
            queue_repo.get_one_snapshot(resource_id, snapshot_id, DeletionPolicy.ANY)


def test_queue_snapshot_history(queue_repo, queue_snap_setup):
    queues, latest = queue_snap_setup
    queue = queues[0]
    history, count = queue_repo.get_snapshots_paged(
        queue.resource_id, [], 0, 0, DeletionPolicy.ANY
    )
    assert count == len(history) == 6
    assert history[0] == queue
    assert history[-1] == latest[0]
    assert {snapshot.resource_id for snapshot in history} == {queue.resource_id}
    page, total = queue_repo.get_snapshots_paged(
        queue.resource_id, [], 2, 2, DeletionPolicy.ANY
    )
    assert page == history[2:4]
    assert total == count
    matches, total = queue_repo.get_snapshots_paged(
        queue.resource_id,
        parse_search_text("name:*_5"),
        0,
        10,
        DeletionPolicy.ANY,
    )
    assert matches == [latest[0]]
    assert total == 1
    assert queue_repo.get_snapshots_paged(
        queue.resource_id,
        parse_search_text("name:nonexistent"),
        0,
        10,
        DeletionPolicy.ANY,
    ) == ([], 0)
    assert queue_repo.get_snapshots_paged(
        queue.resource_id, [], 10, 10, DeletionPolicy.ANY
    ) == ([], count)


def test_queue_snapshot_history_tied_timestamps(
    queue_repo, queue_snap_setup, db_session
):
    queues, _ = queue_snap_setup
    queue = queues[0]
    history, _ = queue_repo.get_snapshots_paged(
        queue.resource_id, [], 0, 0, DeletionPolicy.ANY
    )
    for snapshot in history:
        snapshot.created_on = queue.created_on
    db_session.commit()
    actual, _ = queue_repo.get_snapshots_paged(
        queue.resource_id, [], 1, 3, DeletionPolicy.ANY
    )
    assert [s.resource_snapshot_id for s in actual] == sorted(
        s.resource_snapshot_id for s in history
    )[1:4]


def test_queue_snapshot_deletion_policy(queue_repo, queue_snap_setup, db_session):
    queue = queue_snap_setup[0][0]
    queue_repo.delete(queue)
    db_session.commit()
    for policy in [DeletionPolicy.ANY, DeletionPolicy.DELETED]:
        assert (
            queue_repo.get_one_snapshot(
                queue.resource_id, queue.resource_snapshot_id, policy
            )
            == queue
        )
        assert (
            queue_repo.get_snapshots_paged(queue.resource_id, [], 0, 10, policy)[1] == 6
        )
    with pytest.raises(EntityDeletedError):
        queue_repo.get_one_snapshot(
            queue.resource_id, queue.resource_snapshot_id, DeletionPolicy.NOT_DELETED
        )
    with pytest.raises(EntityDeletedError):
        queue_repo.get_snapshots_paged(
            queue.resource_id, [], 0, 10, DeletionPolicy.NOT_DELETED
        )


def test_queue_snapshot_wrong_resource_type(queue_repo, account, fake_data, db_session):
    experiment = fake_data.experiment(account.user, account.group)
    db_session.add(experiment)
    db_session.commit()
    for resource_id in [experiment.resource_id, -1]:
        with pytest.raises(EntityDoesNotExistError):
            queue_repo.get_snapshots_paged(resource_id, [], 0, 10, DeletionPolicy.ANY)
        with pytest.raises(EntityDoesNotExistError):
            queue_repo.get_one_snapshot(
                resource_id, experiment.resource_snapshot_id, DeletionPolicy.ANY
            )


def test_queue_create_queue_exists(
    queue_repo, account, db_session: DBSession, fake_data
):
    queue = fake_data.queue(account.user, account.group)
    db_session.add(queue)
    db_session.commit()

    with pytest.raises(EntityExistsError):
        queue_repo.create(queue)


def test_queue_create_queue_exists_deleted(
    queue_repo, account, db_session: DBSession, fake_data
):
    queue = fake_data.queue(account.user, account.group)
    db_session.add(queue)
    db_session.commit()

    queue_lock = m.ResourceLock(resource_lock_types.DELETE, queue.resource)
    db_session.add(queue_lock)
    db_session.commit()

    with pytest.raises(EntityDeletedError):
        queue_repo.create(queue)


def test_queue_create_user_not_exists(
    queue_repo, account, db_session: DBSession, fake_data
):
    u2 = m.User("user2", "password2", "user2@example.org")
    resource = m.Resource("queue", account.group)
    queue = m.Queue("description", resource, u2, "a queue")

    with pytest.raises(EntityDoesNotExistError):
        queue_repo.create(queue)


def test_queue_create_group_not_exist(
    queue_repo, account, db_session: DBSession, fake_data
):
    g2 = m.Group("group2", account.user)
    resource = m.Resource("queue", g2)
    queue = m.Queue("description", resource, account.user, "a queue")

    with pytest.raises(EntityDoesNotExistError):
        queue_repo.create(queue)


def test_queue_create_user_not_member(
    queue_repo, account, db_session: DBSession, fake_data
):
    u2 = m.User("user2", "password2", "user2@example.org")
    g2 = m.Group("group2", u2)
    db_session.add(g2)
    db_session.add(u2)
    db_session.commit()

    resource = m.Resource("queue", g2)
    queue = m.Queue("description", resource, account.user, "a queue")
    with pytest.raises(UserNotInGroupError):
        queue_repo.create(queue)


def test_queue_create_name_collision(
    queue_repo, account, db_session: DBSession, fake_data
):
    queue1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue1)
    db_session.commit()

    queue2 = fake_data.queue(account.user, account.group)
    queue2.name = queue1.name

    with pytest.raises(EntityExistsError):
        queue_repo.create(queue2)


def test_queue_create_name_reuse(queue_repo, account, db_session: DBSession, fake_data):
    queue1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue1)
    db_session.commit()

    lock = m.ResourceLock(resource_lock_types.DELETE, queue1.resource)
    db_session.add(lock)
    db_session.commit()

    # Once a resource is deleted, creating a new resource with that name is allowed.
    queue2 = fake_data.queue(account.user, account.group)
    queue2.name = queue1.name
    queue_repo.create(queue2)
    db_session.commit()

    check_queue = db_session.get(m.Queue, queue2.resource_snapshot_id)
    assert check_queue == queue2


def test_queue_create_wrong_resource_type(
    queue_repo, account, db_session: DBSession, fake_data
):
    experiment_resource = m.Resource("experiment", account.group)
    queue = m.Queue("description", experiment_resource, account.user, "name")

    with pytest.raises(MismatchedResourceTypeError):
        queue_repo.create(queue)


def test_queue_create_snapshot(queue_repo, account, db_session: DBSession, fake_data):

    queue_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue_snap1)
    db_session.commit()

    queue_snap2 = m.Queue(
        queue_snap1.description,
        queue_snap1.resource,
        queue_snap1.creator,
        queue_snap1.name,
    )
    queue_repo.create_snapshot(queue_snap2)
    db_session.commit()

    check_resource = db_session.get(m.Resource, queue_snap1.resource_id)
    assert check_resource is not None
    assert len(check_resource.versions) == 2
    assert queue_snap1 in check_resource.versions
    assert queue_snap2 in check_resource.versions
    assert queue_snap1.created_on < queue_snap2.created_on


def test_queue_create_snapshot_snap_exists(
    queue_repo, account, db_session: DBSession, fake_data
):

    queue_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue_snap1)
    db_session.commit()

    with pytest.raises(EntityExistsError):
        queue_repo.create_snapshot(queue_snap1)


def test_queue_create_snapshot_resource_not_exists(queue_repo, account):

    other_resource = m.Resource("queue", account.group)
    queue_snap2 = m.Queue("description", other_resource, account.user, "name")

    with pytest.raises(EntityDoesNotExistError):
        queue_repo.create_snapshot(queue_snap2)


def test_queue_create_snapshot_creator_not_member(
    queue_repo, account, db_session: DBSession, fake_data
):

    queue_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue_snap1)
    db_session.commit()

    u2 = m.User("user2", "password2", "user2@example.org")
    g2 = m.Group("group2", u2)
    db_session.add(g2)
    db_session.add(u2)
    db_session.commit()

    queue_snap2 = m.Queue(
        queue_snap1.description, queue_snap1.resource, u2, queue_snap1.name
    )

    with pytest.raises(UserNotInGroupError):
        queue_repo.create_snapshot(queue_snap2)


def test_queue_create_snapshot_name_collision(
    queue_repo, account, db_session: DBSession, fake_data
):

    queue1_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue1_snap1)
    db_session.commit()

    queue2_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue2_snap1)
    db_session.commit()

    queue2_snap2 = m.Queue(
        queue2_snap1.description,
        queue2_snap1.resource,
        queue2_snap1.creator,
        queue1_snap1.name,
    )

    with pytest.raises(EntityExistsError):
        queue_repo.create_snapshot(queue2_snap2)

    # Create a queue in a different group which has the same name as a queue in
    # account.group.  This ought to be allowed since the groups are different.
    account2 = fake_data.account()
    db_session.add(account2.group)
    db_session.commit()

    queue3_snap1 = fake_data.queue(account2.user, account2.group)
    queue_repo.create(queue3_snap1)
    db_session.commit()

    queue3_snap2 = m.Queue(
        queue3_snap1.description,
        queue3_snap1.resource,
        queue3_snap1.creator,
        queue1_snap1.name,
    )
    queue_repo.create_snapshot(queue3_snap2)
    db_session.commit()


def test_queue_create_snapshot_wrong_resource_type(
    queue_repo, account, db_session: DBSession, fake_data
):

    queue_snap1 = fake_data.queue(account.user, account.group)
    queue_repo.create(queue_snap1)
    db_session.commit()

    experiment = fake_data.experiment(account.user, account.group)
    db_session.add(experiment)
    db_session.commit()

    queue_snap2 = m.Queue(
        queue_snap1.description, experiment.resource, account.user, experiment.name
    )
    with pytest.raises(MismatchedResourceTypeError):
        queue_repo.create_snapshot(queue_snap2)


def test_queue_delete(queue_repo, db_session: DBSession, queue_snap_setup):
    queues, latest_snaps = queue_snap_setup

    queue_repo.delete(queues[0])
    db_session.commit()
    assert queues[0].resource.is_deleted
    assert queues[0].resource.parents == []

    # Second time should be a no-op
    queue_repo.delete(queues[0])
    db_session.commit()
    assert queues[0].resource.is_deleted


def test_queue_delete_not_exist(queue_repo, account, fake_data):
    queue = fake_data.queue(account.user, account.group)

    with pytest.raises(EntityDoesNotExistError):
        queue_repo.delete(queue)


def test_queue_get_by_name_exists(
    db_session: DBSession, fake_data, account, queue_repo, deletion_policy
):
    queue1 = fake_data.queue(account.user, account.group)
    queue2 = m.Queue(queue1.description, queue1.resource, queue1.creator, queue1.name)

    if queue1.created_on == queue2.created_on:
        queue2.created_on = queue2.created_on + datetime.timedelta(hours=1)

    db_session.add_all((queue1, queue2))
    db_session.commit()

    snap = queue_repo.get_by_name(queue1.name, queue1.resource.owner, deletion_policy)

    expected_snaps = helpers.find_expected_snaps_for_deletion_policy(
        [queue2], deletion_policy
    )
    expected_snap = expected_snaps[0] if expected_snaps else None

    assert snap == expected_snap


def test_queue_get_by_name_deleted(
    db_session: DBSession, fake_data, account, queue_repo, deletion_policy
):
    queue1 = fake_data.queue(account.user, account.group)
    queue2 = m.Queue(queue1.description, queue1.resource, queue1.creator, queue1.name)

    if queue1.created_on == queue2.created_on:
        queue2.created_on = queue2.created_on + datetime.timedelta(hours=1)

    lock = m.ResourceLock(resource_lock_types.DELETE, queue1.resource)

    db_session.add_all((queue1, queue2, lock))
    db_session.commit()

    snap = queue_repo.get_by_name(queue1.name, queue1.resource.owner, deletion_policy)

    expected_snaps = helpers.find_expected_snaps_for_deletion_policy(
        [queue2], deletion_policy
    )
    expected_snap = expected_snaps[0] if expected_snaps else None

    assert snap == expected_snap


def test_queue_get_by_name_not_exist(
    db_session: DBSession, fake_data, account, queue_repo, deletion_policy
):
    queue1 = fake_data.queue(account.user, account.group)

    snap = queue_repo.get_by_name(queue1.name, queue1.resource.owner, deletion_policy)

    expected_snaps = helpers.find_expected_snaps_for_deletion_policy(
        [queue1], deletion_policy
    )
    expected_snap = expected_snaps[0] if expected_snaps else None

    assert snap == expected_snap
