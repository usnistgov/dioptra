"""Explicit query predicates for repository-owned collection visibility."""

import sqlalchemy as sa
from sqlalchemy.sql import ColumnElement, SQLColumnExpression

from dioptra.restapi.authorization.authorizer import authorization_for_call
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository import utils


def group_visibility(
    session: utils.CompatibleSession[utils.S], group_id: SQLColumnExpression[int]
) -> ColumnElement[bool]:
    """Filter a group-ID column using a database-side visibility subquery."""
    auth = authorization_for_call(session)
    if auth is None:
        return sa.true()

    return group_id.in_(auth.auth_repo.get_visible_group_ids(auth.user_id))


def resource_visibility(
    session: utils.CompatibleSession[utils.S], resource_id: SQLColumnExpression[int]
) -> ColumnElement[bool]:
    """Filter resource IDs by their persisted owning group's visibility."""
    return resource_id.in_(
        sa.select(m.Resource.resource_id).where(
            group_visibility(session, m.Resource.group_id)
        )
    )


def draft_visibility(session: utils.CompatibleSession[utils.S]) -> ColumnElement[bool]:
    """Restrict drafts to the actor and a visible target group."""
    auth = authorization_for_call(session)
    if auth is None:
        return sa.true()

    return sa.and_(
        m.DraftResource.user_id == auth.user_id,
        group_visibility(session, m.DraftResource.group_id),
    )
