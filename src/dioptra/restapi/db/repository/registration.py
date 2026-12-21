"""Fixed-purpose anonymous account initialization in the caller's transaction."""

from werkzeug.exceptions import Forbidden

from dioptra.restapi.authorization.authorizer import Authorizer
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository import utils
from dioptra.restapi.db.repository.groups import (
    GROUP_CREATOR_MANAGER_PERMISSIONS,
    GROUP_CREATOR_MEMBER_PERMISSIONS,
)
from dioptra.restapi.db.repository.types import TypeRepository


class RegistrationRepository:
    """Trusted anonymous entry point; accepts fields, never caller-built ORM graphs."""

    def __init__(self, session: utils.CompatibleSession[utils.S]) -> None:
        self.session = session

    def register(self, username: str, password_hash: str) -> m.User:
        """Create an account, public personal group, full grants, and built-ins.

        The caller owns commit/rollback of the entire transaction. The temporary
        actor authorizes built-in creation and is always removed before returning.
        An already actor-bound session cannot register another identity.
        """
        if self.session.info.get("authorizer") is not None:
            raise Forbidden("Registration requires an unbound session.")

        user = m.User(username=username, password=password_hash)
        utils.check_user_collision(self.session, user)

        group = m.Group(name=username, creator=user, public=True)
        group.members.append(
            m.GroupMember(user=user, **GROUP_CREATOR_MEMBER_PERMISSIONS)
        )
        group.managers.append(
            m.GroupManager(user=user, **GROUP_CREATOR_MANAGER_PERMISSIONS)
        )

        self.session.add(group)
        self.session.flush()

        self.session.info["authorizer"] = Authorizer(self.session, user.user_id)
        try:
            TypeRepository(self.session).create_builtins(user, group)
            self.session.flush()
        finally:
            self.session.info.pop("authorizer", None)

        return user
