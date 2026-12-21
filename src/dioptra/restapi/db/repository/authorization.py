"""Read-only persisted authorization facts in the caller's transaction.

Fixed column queries bypass ORM visibility hooks and autoflush intentionally:
policy must see persisted ownership, including dependencies hidden from the actor.
No method accepts SQL or returns unrestricted ORM objects.
"""

from dataclasses import dataclass

import sqlalchemy as sa

from dioptra.restapi.db import models as m


@dataclass(frozen=True)
class ResourceAccessInfo:
    resource_id: int
    group_id: int
    resource_type: str


@dataclass(frozen=True)
class GroupPermissions:
    public: bool
    member: bool
    write: bool
    owner: bool
    admin: bool = False


@dataclass(frozen=True)
class DraftAccessInfo:
    group_id: int
    user_id: int


class AuthorizationRepository:
    def __init__(self, session):
        self.session = session

    def is_active_user(self, user_id: int) -> bool:
        return (
            self.session.connection().scalar(
                sa.select(m.User.user_id).where(
                    m.User.user_id == user_id, m.User.is_deleted.is_(False)
                )
            )
            is not None
        )

    def get_visible_group_ids(self, user_id: int) -> sa.Select[tuple[int]]:
        """Build an unevaluated ID select for use inside visibility predicates."""
        return (
            sa.select(m.Group.group_id)
            .where(
                sa.or_(
                    m.Group.public.is_(True),
                    m.Group.group_id.in_(
                        sa.select(m.GroupMember.group_id).where(
                            m.GroupMember.user_id == user_id
                        )
                    ),
                )
            )
            .correlate(None)
        )

    def get_resource_access_info(self, resource_id: int) -> ResourceAccessInfo | None:
        row = (
            self.session.connection()
            .execute(
                sa.select(
                    m.Resource.resource_id,
                    m.Resource.group_id,
                    m.Resource.resource_type,
                ).where(m.Resource.resource_id == resource_id)
            )
            .first()
        )
        return ResourceAccessInfo(*row) if row else None

    def get_group_permissions(
        self, user_id: int, group_id: int
    ) -> GroupPermissions | None:
        row = (
            self.session.connection()
            .execute(
                sa.select(
                    m.Group.public,
                    sa.exists().where(
                        m.GroupMember.group_id == group_id,
                        m.GroupMember.user_id == user_id,
                    ),
                    sa.exists().where(
                        m.GroupMember.group_id == group_id,
                        m.GroupMember.user_id == user_id,
                        m.GroupMember.write.is_(True),
                    ),
                    sa.exists().where(
                        m.GroupManager.group_id == group_id,
                        m.GroupManager.user_id == user_id,
                        m.GroupManager.owner.is_(True),
                    ),
                    sa.exists().where(
                        m.GroupManager.group_id == group_id,
                        m.GroupManager.user_id == user_id,
                        m.GroupManager.admin.is_(True),
                    ),
                ).where(m.Group.group_id == group_id)
            )
            .first()
        )
        return GroupPermissions(*row) if row else None

    def get_resource_parent_ids(self, resource_id: int) -> list[int]:
        from dioptra.restapi.db.models.resources import resource_dependencies_table

        links = resource_dependencies_table.c
        return list(
            self.session.connection().scalars(
                sa.select(links.parent_resource_id).where(
                    links.child_resource_id == resource_id
                )
            )
        )

    def get_resource_child_ids(self, resource_id: int, resource_type=None) -> list[int]:
        from dioptra.restapi.db.models.resources import resource_dependencies_table

        links = resource_dependencies_table.c
        statement = sa.select(links.child_resource_id).where(
            links.parent_resource_id == resource_id
        )
        if resource_type is not None:
            statement = statement.where(links.child_resource_type == resource_type)
        return list(self.session.connection().scalars(statement))

    def get_draft_access_info(self, draft_id: int) -> DraftAccessInfo | None:
        row = (
            self.session.connection()
            .execute(
                sa.select(m.DraftResource.group_id, m.DraftResource.user_id).where(
                    m.DraftResource.draft_resource_id == draft_id
                )
            )
            .first()
        )
        return DraftAccessInfo(*row) if row else None

    def get_tag_group_id(self, tag_id: int) -> int | None:
        return self.session.connection().scalar(
            sa.select(m.Tag.group_id).where(m.Tag.tag_id == tag_id)
        )

    def get_snapshot_resource_id(self, snapshot_id: int) -> int | None:
        return self.session.connection().scalar(
            sa.select(m.ResourceSnapshot.resource_id).where(
                m.ResourceSnapshot.resource_snapshot_id == snapshot_id
            )
        )
