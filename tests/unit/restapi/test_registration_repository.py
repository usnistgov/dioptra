"""Atomic registration through the trusted, fixed-purpose repository."""

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from werkzeug.exceptions import Forbidden

from dioptra.restapi.authorization.authorizer import (
    authorization_for_call,
    bind_authorizer,
)
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository.registration import RegistrationRepository
from dioptra.restapi.db.repository.types import TypeRepository
from dioptra.restapi.errors import EntityExistsError
from dioptra.task_engine.type_registry import BUILTIN_TYPES


@pytest.fixture
def registration_session(db_session):
    with Session(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    ) as session:
        yield session


def test_registration_creates_complete_account(registration_session):
    session = registration_session
    with session.begin():
        user = RegistrationRepository(session).register("registered", "hashed-password")
        group = session.scalar(
            sa.select(m.Group).where(m.Group.user_id == user.user_id)
        )
        assert group.name == user.username and group.public
        assert len(group.members) == len(group.managers) == 1
        member, manager = group.members[0], group.managers[0]
        assert member.user_id == manager.user_id == user.user_id
        assert all((member.read, member.write, member.share_read, member.share_write))
        assert manager.owner and manager.admin
        types = session.scalars(sa.select(m.PluginTaskParameterType)).unique().all()
        assert {type_.name for type_ in types} == set(BUILTIN_TYPES)
        assert all(type_.resource.group_id == group.group_id for type_ in types)
        assert "authorizer" not in session.info
    with pytest.raises(Forbidden):
        authorization_for_call(session)


def test_builtin_failure_clears_temporary_actor(registration_session, monkeypatch):
    session = registration_session

    def fail(self, user, group):
        assert self.session.info["authorizer"].user_id == user.user_id
        raise RuntimeError("builtins failed")

    monkeypatch.setattr(TypeRepository, "create_builtins", fail)
    with pytest.raises(RuntimeError, match="builtins failed"):
        with session.begin():
            RegistrationRepository(session).register("failed", "hashed-password")
    assert "authorizer" not in session.info


def test_duplicate_registration_preserves_existing_account(registration_session):
    session = registration_session
    repo = RegistrationRepository(session)
    with session.begin():
        repo.register("registered", "original-password")
    with pytest.raises(EntityExistsError):
        with session.begin():
            repo.register("registered", "replacement-password")
    user = session.scalar(sa.select(m.User))
    assert user.password == "original-password"
    assert session.scalar(sa.select(sa.func.count()).select_from(m.User)) == 1
    assert "authorizer" not in session.info


def test_registration_cannot_replace_bound_actor(registration_session):
    session = registration_session
    with session.begin():
        user_id = RegistrationRepository(session).register("registered", "hash").user_id
    actor = bind_authorizer(session, user_id)
    with pytest.raises(Forbidden):
        RegistrationRepository(session).register("another", "hash")
    assert session.info["authorizer"] is actor
