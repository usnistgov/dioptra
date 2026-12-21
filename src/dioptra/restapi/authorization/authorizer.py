"""Actor-bound policy coordination using persisted ownership."""

import sqlalchemy as sa
from flask import current_app, has_app_context, has_request_context
from werkzeug.exceptions import Forbidden, NotFound

from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    DraftTarget,
    GroupTarget,
    RelatedResourcesTarget,
    ResourceTarget,
    SnapshotTarget,
    TagTarget,
    UserTarget,
)
from dioptra.restapi.authorization.policy import Action, require_resource_authorization
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository.authorization import AuthorizationRepository
from dioptra.restapi.errors import DraftDoesNotExistError


def persistent_id(value):
    if isinstance(value, int):
        return value

    state = sa.inspect(value)
    if state.identity is None:
        raise Forbidden("An existing target is required.")

    for column in state.mapper.primary_key:
        if state.attrs[column.key].history.has_changes():
            raise Forbidden("Changing identity is not supported.")

    return state.identity[0]


class Authorizer:
    def __init__(self, session, user_id):
        self.session = session
        self.auth_repo = AuthorizationRepository(session)
        self.user_id = user_id

    def require_group(self, action, group_id):
        grants = self.auth_repo.get_group_permissions(self.user_id, group_id)
        require_resource_authorization(action, grants)

    def resource_id(self, value):
        if isinstance(value, m.ResourceSnapshot):
            if not sa.inspect(value).persistent:
                if not isinstance(value.resource, m.Resource):
                    raise Forbidden("An existing resource is required.")
                return persistent_id(value.resource)

            # Resolve snapshot identity using persisted columns, not editable FKs.
            return self._snapshot_resource_id(value)

        if not isinstance(value, (int, m.Resource)):
            raise Forbidden("An existing resource is required.")

        return persistent_id(value)

    def require_resource(self, action, value):
        resource_id = self.resource_id(value)
        info = self.auth_repo.get_resource_access_info(resource_id)
        if info is None:
            raise NotFound()

        self.require_group(action, info.group_id)

        return info

    def authorize(self, action, target, arguments):
        """Dispatch target resolution; each handler owns its policy checks."""
        match target:
            case CollectionTarget():
                if action is not Action.READ:
                    raise Forbidden()
                # The repository implements the declared visibility contract,
                # including filtering before pagination for scoped collections.
                return
            case UserTarget(argument=None):
                return self.user_id
            case DraftTarget(argument=name) if action is Action.CREATE:
                return self._authorize_new_draft(arguments[name])
            case SnapshotTarget(argument=name):
                return self._authorize_snapshot(action, arguments[name])
            case UserTarget(argument=name):
                return self._authorize_user(arguments[name])
            case TagTarget(argument=name):
                return self._authorize_tag(action, arguments[name])
            case DraftTarget(argument=name):
                return self._authorize_draft(action, arguments[name])
            case GroupTarget(argument=name):
                return self._authorize_group(action, arguments[name])
            case RelatedResourcesTarget():
                return self._authorize_related(action, target, arguments)
            case ResourceTarget(argument=name):
                return self.require_resource(action, arguments[name]).resource_id
            case _:
                raise Forbidden()

    def _authorize_user(self, value):
        if persistent_id(value) != self.user_id:
            raise Forbidden("Only the current account may be modified.")

    def _authorize_tag(self, action, value):
        group_id = self.auth_repo.get_tag_group_id(persistent_id(value))
        if group_id is None:
            raise NotFound()

        self.require_group(action, group_id)

    def _authorize_draft(self, action, value):
        info = self.auth_repo.get_draft_access_info(persistent_id(value))
        if info is None or info.user_id != self.user_id:
            raise DraftDoesNotExistError(draft_resource_id=value)

        self.require_group(action, info.group_id)

    def _authorize_new_draft(self, value):
        if sa.inspect(value).persistent or persistent_id(value.creator) != self.user_id:
            raise Forbidden("Only the actor may create this record.")

        self.require_group(Action.CREATE, persistent_id(value.target_owner))
        for key in ("base_resource_id", "resource_id"):
            resource_id = value.payload.get(key)
            if resource_id is not None:
                self.require_resource(Action.UPDATE, resource_id)

    def _authorize_snapshot(self, action, value):
        return self.require_resource(
            action, self._snapshot_resource_id(value)
        ).resource_id

    def _snapshot_resource_id(self, value):
        """Resolve a snapshot object or ID using persisted ownership."""
        resource_id = self.auth_repo.get_snapshot_resource_id(persistent_id(value))
        if resource_id is None:
            raise NotFound()

        return resource_id

    def _authorize_group(self, action, value):
        if (
            action is Action.CREATE
            and isinstance(value, m.Group)
            and not sa.inspect(value).persistent
        ):
            if persistent_id(value.creator) != self.user_id:
                raise Forbidden("Only the actor may create this record.")
            return

        if isinstance(value, m.ResourceSnapshot):
            if sa.inspect(value).persistent:
                raise Forbidden("Creation requires a new snapshot.")
            value = value.resource

        if isinstance(value, m.Resource):
            if action is not Action.CREATE or sa.inspect(value).persistent:
                raise Forbidden("Creation requires a new resource.")
            value = value.owner

        self.require_group(action, persistent_id(value))

    def _authorize_related(self, action, target, arguments):
        value = arguments[target.argument]
        if isinstance(value, m.ResourceSnapshot) and not sa.inspect(value).persistent:
            value = value.resource

        if isinstance(value, m.Resource) and not sa.inspect(value).persistent:
            self.require_group(action, persistent_id(value.owner))
        else:
            info = self.require_resource(action, value)
            if target.replace:
                related_ids = (
                    self.auth_repo.get_resource_parent_ids(info.resource_id)
                    if target.parents
                    else self.auth_repo.get_resource_child_ids(
                        info.resource_id, target.child_type
                    )
                )
                for child in related_ids:
                    self.require_resource(action, child)

        if target.children:
            children = arguments[target.children]
            if isinstance(children, (int, m.Resource, m.ResourceSnapshot)):
                children = [children]
            else:
                children = list(children)
                arguments[target.children] = children
            for child in children:
                self.require_resource(action, child)


def authorization_for_call(session):
    """Require an actor except in explicit development or trusted setup contexts."""
    auth = session.info.get("authorizer")
    if isinstance(auth, Authorizer):
        return auth

    if auth is None:
        if has_app_context() and current_app.config.get("LOGIN_DISABLED"):
            return None
        if not has_request_context() and session.info.get("trusted_setup") is True:
            return None

    raise Forbidden("An authorization-bound session is required.")


def bind_authorizer(session, user_id):
    """Bind an active actor once; a session cannot switch identities."""
    existing = session.info.get("authorizer")
    if existing is not None:
        if existing.user_id != user_id:
            raise Forbidden("Cannot change session identity.")
        return existing

    auth = Authorizer(session, user_id)
    if not auth.auth_repo.is_active_user(user_id):
        raise Forbidden()

    session.info["authorizer"] = auth
    return auth
