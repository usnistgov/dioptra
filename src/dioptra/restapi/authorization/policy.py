"""Baseline resource rules; SQL visibility and writes share these semantics."""

from enum import Enum

from werkzeug.exceptions import Forbidden, NotFound

from dioptra.restapi.db.repository.authorization import GroupPermissions


class Action(Enum):
    AUTHENTICATE = "authenticate"
    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    MANAGE_GROUP = "manage_group"
    MANAGE_MANAGERS = "manage_managers"
    DELETE_GROUP = "delete_group"
    DELETE_ACCOUNT = "delete_account"


def require_resource_authorization(
    action: Action, grants: GroupPermissions | None
) -> None:
    if grants is None or not (grants.public or grants.member):
        raise NotFound()
    if action is Action.READ:
        return
    if action is Action.MANAGE_GROUP and (grants.owner or grants.admin):
        return
    if action in {Action.MANAGE_MANAGERS, Action.DELETE_GROUP} and grants.owner:
        return
    if action in {
        Action.CREATE,
        Action.UPDATE,
        Action.DELETE,
    }:
        if grants.public or grants.write or grants.owner:
            return
    raise Forbidden()
