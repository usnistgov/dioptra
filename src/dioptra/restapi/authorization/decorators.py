"""Declarative targets and a single operation decorator."""

import inspect
from dataclasses import dataclass
from enum import Enum
from functools import wraps

from flask import current_app, request
from flask_login import current_user, login_required
from sqlalchemy.orm import Session

from dioptra.restapi.authorization.policy import Action


def authenticated(method):
    """Require login and bind the request's actor before invoking an endpoint."""

    @wraps(method)
    @login_required
    def wrapped(*args, **kwargs):
        from dioptra.restapi.authorization.authorizer import bind_authorizer
        from dioptra.restapi.db import db

        if request.method != "OPTIONS" and not current_app.config.get("LOGIN_DISABLED"):
            session = db.session if isinstance(db.session, Session) else db.session()
            bind_authorizer(session, current_user.user_id)
        return method(*args, **kwargs)

    return wrapped


@dataclass(frozen=True)
class ResourceTarget:
    """An existing resource, including the parent of a new snapshot."""

    argument: str


class CollectionVisibility(Enum):
    """The repository's read contract; declarations do not apply SQL filters."""

    AUTHENTICATED = "authenticated"
    GROUP = "group"
    ACTOR_AND_GROUP = "actor_and_group"


@dataclass(frozen=True)
class CollectionTarget:
    """A collection with explicit repository-owned visibility enforcement."""

    visibility: CollectionVisibility


@dataclass(frozen=True)
class SnapshotTarget:
    """An existing snapshot identified by its snapshot ID."""

    argument: str


@dataclass(frozen=True)
class RelatedResourcesTarget:
    """A parent and the affected dependency resources."""

    argument: str
    children: str | None = None
    child_type: str | None = None
    replace: bool = False
    parents: bool = False


@dataclass(frozen=True)
class GroupTarget:
    """An existing group, a proposed group, or a new resource's owning group."""

    argument: str


@dataclass(frozen=True)
class TagTarget:
    """The persisted owning group of a tag."""

    argument: str


@dataclass(frozen=True)
class DraftTarget:
    """A proposed draft for CREATE, or a persisted actor-owned draft otherwise."""

    argument: str


@dataclass(frozen=True)
class UserTarget:
    """The authenticated user, optionally identified by a method argument."""

    argument: str | None = None


def _validate_target(signature, target):
    if isinstance(target, CollectionTarget) or (
        isinstance(target, UserTarget) and target.argument is None
    ):
        return
    names = [target.argument]
    if isinstance(target, RelatedResourcesTarget) and target.children is not None:
        names.append(target.children)
    for name in names:
        if name not in signature.parameters:
            raise TypeError(f"Authorization target is not a parameter: {name}")


def authorize(action: Action, *, target=None):
    """Authorize a repository call; AUTHENTICATE declares a target-free login lookup.

    Authentication lookups may run without an actor. They retrieve credentials
    for verification by the caller; they do not establish an authenticated actor.
    """
    if action is Action.AUTHENTICATE:
        if target is not None:
            raise TypeError("Authentication lookups must not declare a target.")
    elif target is None:
        raise TypeError("Authorization requires a target.")
    elif isinstance(target, CollectionTarget):
        if action is not Action.READ:
            raise TypeError("Collection targets only support READ.")
        if not isinstance(target.visibility, CollectionVisibility):
            raise TypeError("Collection visibility must be a CollectionVisibility.")

    def decorate(method):
        signature = inspect.signature(method)
        if target is not None:
            _validate_target(signature, target)

        @wraps(method)
        def wrapped(repo, *args, **kwargs):
            from dioptra.restapi.authorization.authorizer import authorization_for_call

            arguments = signature.bind(repo, *args, **kwargs)
            arguments.apply_defaults()
            if action is not Action.AUTHENTICATE:
                auth = authorization_for_call(repo.session)
                if auth is not None:
                    with repo.session.no_autoflush:
                        auth.authorize(action, target, arguments.arguments)
            return method(*arguments.args, **arguments.kwargs)

        wrapped.authorization_spec = (action, target)
        return wrapped

    return decorate


def validate_authorization_declarations(repository_type):
    """Require an authorization declaration on every public operation.

    This checks declaration completeness, not query visibility enforcement.
    Collection filtering must be verified by behavioral tests.
    """
    for name, value in inspect.getmembers(repository_type, callable):
        if not name.startswith("_") and not hasattr(value, "authorization_spec"):
            raise TypeError(f"Undeclared repository operation: {name}")
