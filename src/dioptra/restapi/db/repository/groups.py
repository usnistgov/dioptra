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
"""
The group repository: data operations related to groups
"""

import datetime
from collections.abc import Sequence
from typing import Any, Final

import sqlalchemy as sa

from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    CollectionVisibility,
    GroupTarget,
    UserTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db.models import (
    Group,
    GroupLock,
    GroupManager,
    GroupMember,
    Resource,
    ResourceLock,
    User,
)
from dioptra.restapi.db.models.constants import GroupLockTypes, resource_lock_types
from dioptra.restapi.db.repository.utils import (
    CompatibleSession,
    DeletionPolicy,
    ExistenceResult,
    S,
    assert_exists,
    assert_group_does_not_exist,
    assert_group_exists,
    assert_user_exists,
    assert_user_in_group,
    check_user_collision,
    construct_sql_query_filters,
    get_group_id,
    group_exists,
    user_exists,
)
from dioptra.restapi.db.repository.visibility import group_visibility
from dioptra.restapi.errors import (
    EntityDeletedError,
    EntityDoesNotExistError,
    EntityExistsError,
    GroupNeedsAManagerError,
    GroupNeedsAUserError,
    UserDoesNotOwnGroupError,
    UserIsManagerError,
    UserNeedsAGroupError,
    UserNeedsAnOwnedGroupError,
)
from dioptra.restapi.v1.entity_types import EntityType

GROUP_CREATOR_MANAGER_PERMISSIONS: Final[dict[str, bool]] = {
    "owner": True,
    "admin": True,
}

GROUP_CREATOR_MEMBER_PERMISSIONS: Final[dict[str, bool]] = {
    "read": True,
    "write": True,
    "share_read": True,
    "share_write": True,
}


class GroupRepository:
    SEARCHABLE_FIELDS: Final[dict[str, Any]] = {
        "name": lambda x: Group.name.like(x, escape="/"),
    }

    def __init__(self, session: CompatibleSession[S]):
        self.session = session

    @authorize(Action.CREATE, target=GroupTarget("group"))
    def create(self, group) -> None:
        """
        Create a new group.  The group's creator will be its initial member.

        Args:
            group: A group object representing the new group

        Raises:
            EntityExistsError: if the group already exists, the group name
                collides with an existing/deleted group, or the group's
                creator/initial user does not exist (so it must be created),
                but that user's name collides with an existing
                user
            EntityDeletedError: if the group is deleted, or the group's
                creator/initial user is deleted
        """

        # Consistency rules:
        # - A group must have at least one member
        # - Each group must have a different name
        # - Group creators must not have been deleted
        # - If creator is new, all rules regarding user creation

        # Special allowance here for the group creator (user) to not exist.
        # This is necessary to allow bootstrapping a system with no user or
        # group: both will need to come into existence simultaneously.

        assert_group_does_not_exist(self.session, group, DeletionPolicy.ANY)

        dupe_group = self.session.scalar(
            sa.select(Group).where(
                Group.name == group.name, Group.user_id == group.creator.user_id
            )
        )
        if group.name is not None and dupe_group:
            # Assume this name uniqueness constraint applies with respect to
            # all groups, not just non-deleted groups.
            raise EntityExistsError(
                EntityType.GROUP, dupe_group.group_id, name=group.name
            )

        # Because we may be creating a new user, we need to check things
        # similarly to UserRepository.create().  We can't just invoke that
        # method because it has different preconditions (the group must exist,
        # the user must not exist).
        user_exists_result = user_exists(self.session, group.creator)
        if user_exists_result is ExistenceResult.DOES_NOT_EXIST:
            # Creator is new; make sure properties are okay
            check_user_collision(self.session, group.creator)
        elif user_exists_result is ExistenceResult.DELETED:
            # Should probably enforce this until instructed otherwise
            raise EntityDeletedError(
                EntityType.USER,
                group.creator.user_id,
                user_id=group.creator.user_id,
            )

        # Creator is always the first group member.
        group.members.append(
            GroupMember(user=group.creator, **GROUP_CREATOR_MEMBER_PERMISSIONS)
        )

        group.managers.append(
            GroupManager(user=group.creator, **GROUP_CREATOR_MANAGER_PERMISSIONS)
        )

        self.session.add(group)

    @authorize(Action.MANAGE_GROUP, target=GroupTarget("group"))
    def update(self, group: Group, name: str) -> Group:
        """Rename an authorized, active group with a creator-local unique name."""
        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        duplicate = self.session.scalar(
            sa.select(Group).where(Group.name == name, Group.user_id == group.user_id)
        )
        if duplicate is not None and duplicate.group_id != group.group_id:
            raise EntityExistsError(EntityType.GROUP, duplicate.group_id, name=name)
        group.name = name
        group.last_modified_on = datetime.datetime.now(tz=datetime.timezone.utc)
        return group

    @authorize(Action.DELETE_GROUP, target=GroupTarget("group"))
    def delete(self, group: Group) -> None:
        """
        Soft-delete a group and its active resources in the current transaction.

        Existing group and resource delete locks are preserved, so repeated
        calls do not create duplicate locks.

        Args:
            group: The group to delete

        Raises:
            EntityDoesNotExistError: if the group does not exist
        """

        exists_result = group_exists(self.session, group)
        if exists_result is ExistenceResult.DOES_NOT_EXIST:
            raise EntityDoesNotExistError(EntityType.GROUP, group_id=group.group_id)

        if exists_result is ExistenceResult.EXISTS:
            lock = GroupLock(GroupLockTypes.DELETE, group)
            self.session.add(lock)

        resources = self.session.scalars(
            sa.select(Resource).where(
                Resource.group_id == group.group_id,
                Resource.is_deleted == False,  # noqa: E712
            )
        ).all()
        for resource in resources:
            self.session.add(
                ResourceLock(
                    resource_lock_type=resource_lock_types.DELETE,
                    resource=resource,
                )
            )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get(
        self,
        group_id: int,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> Group | None:
        """
        Get a group by ID.

        Args:
            group_id: The ID of a group
            deletion_policy: Whether to look at deleted groups, non-deleted
                groups, or all groups

        Returns:
            The group, or None if one was not found
        """
        stmt = sa.select(Group).where(Group.group_id == group_id)
        stmt = stmt.where(group_visibility(self.session, Group.group_id))
        stmt = _apply_deletion_policy(stmt, deletion_policy)

        group = self.session.scalar(stmt)

        return group

    @authorize(Action.READ, target=GroupTarget("group_id"))
    def get_one(
        self,
        group_id: int,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> Group:
        """
        Get a group according to its ID.  Analogous to .get(), but raises
        exceptions instead of returning None.

        Args:
            group_id: The ID of a group
            deletion_policy: Whether to look at deleted groups, non-deleted
                groups, or all groups

        Returns:
            A group.

        Raises:
            EntityDoesNotExistError: if the group ID does not resolve to a
                group
            EntityDeletedError: if deletion policy is NOT_DELETED but the group
                is deleted
            EntityExistsError: if deletion policy is DELETED but the group
                exists and is not deleted
        """

        group = self.session.get(Group, group_id)

        if not group:
            existence_result = ExistenceResult.DOES_NOT_EXIST
        elif group.is_deleted:
            existence_result = ExistenceResult.DELETED
        else:
            existence_result = ExistenceResult.EXISTS

        assert_exists(deletion_policy, existence_result, EntityType.GROUP, group_id)

        # The above assert_exists() function would have raised an exception,
        # so group can't be none here.
        assert group is not None
        return group

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_name(
        self,
        name: str,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> Group | None:
        """Get a group by name.

        Args:
            name: a group name
            deletion_policy: Whether to look at deleted groups, non-deleted
                groups, or all groups

        Returns:
            A group, or None if one was not found
        """
        stmt = sa.select(Group).where(Group.name == name)
        stmt = stmt.where(group_visibility(self.session, Group.group_id))
        stmt = _apply_deletion_policy(stmt, deletion_policy)

        group = self.session.scalar(stmt)

        return group

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_name_and_user(
        self,
        name: str,
        user_id: int,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> Group | None:
        """Get a group by name scoped to a creator user."""
        stmt = sa.select(Group).where(Group.name == name, Group.user_id == user_id)
        stmt = stmt.where(group_visibility(self.session, Group.group_id))
        stmt = _apply_deletion_policy(stmt, deletion_policy)
        group = self.session.scalar(stmt)
        return group

    @authorize(Action.READ, target=UserTarget("user_id"))
    def get_all_for_user(
        self,
        user_id: int,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> Sequence[Group]:
        """Get all groups accessible to a user.

        Accessibility is defined as either direct membership in the group or the group
        being public.
        """
        stmt = (
            sa.select(Group)
            .outerjoin(
                GroupMember,
                sa.and_(
                    Group.group_id == GroupMember.group_id,
                    GroupMember.user_id == user_id,
                ),
            )
            .outerjoin(
                GroupManager,
                sa.and_(
                    Group.group_id == GroupManager.group_id,
                    GroupManager.user_id == user_id,
                    GroupManager.owner.is_(True),
                ),
            )
            .where(sa.or_(Group.public.is_(True), GroupMember.user_id == user_id))
            .order_by(
                sa.case((GroupManager.user_id.is_not(None), 0), else_=1),
                Group.created_on,
                Group.group_id,
            )
        )
        stmt = _apply_deletion_policy(stmt, deletion_policy)
        return self.session.scalars(stmt).all()

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_filters_paged(
        self,
        filters: list[dict],
        page_start: int,
        page_length: int,
        deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    ) -> tuple[Sequence[User], int]:
        """
        Get some groups according to search criteria.

        Args:
            filters: A structure representing search criteria.  See
                parse_search_text().
            page_start: A row index where the returned page should start
            page_length: A row count representing the page length; use <= 0
                for unlimited length
            deletion_policy: Whether to look at deleted groups, non-deleted
                groups, or all groups

        Returns:
            A 2-tuple including a page of Group objects, and a count of the
            total number of groups matching the criteria
        """
        sql_filter = construct_sql_query_filters(filters, self.SEARCHABLE_FIELDS)

        count_stmt = sa.select(sa.func.count()).select_from(Group)
        count_stmt = count_stmt.where(group_visibility(self.session, Group.group_id))
        if sql_filter is not None:
            count_stmt = count_stmt.where(sql_filter)
        count_stmt = _apply_deletion_policy(count_stmt, deletion_policy)
        current_count = self.session.scalar(count_stmt)

        # For mypy: a "SELECT count(*)..." query should never return NULL.
        assert current_count is not None

        groups: Sequence[Group]
        if current_count == 0:
            groups = []
        else:
            page_stmt = sa.select(Group)
            page_stmt = page_stmt.where(group_visibility(self.session, Group.group_id))
            if sql_filter is not None:
                page_stmt = page_stmt.where(sql_filter)
            page_stmt = _apply_deletion_policy(page_stmt, deletion_policy)
            # *must* enforce a sort order for consistent paging
            page_stmt = page_stmt.order_by(Group.group_id)
            page_stmt = page_stmt.offset(page_start)
            if page_length > 0:
                page_stmt = page_stmt.limit(page_length)

            groups = self.session.scalars(page_stmt).all()

        return groups, current_count

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def num_groups(
        self, deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED
    ) -> int:
        """
        Get the number of groups in the system.

        Args:
            deletion_policy: Whether to look at deleted groups, non-deleted
                groups, or all groups

        Returns:
            A group count
        """

        stmt = sa.select(sa.func.count()).select_from(Group)
        stmt = stmt.where(group_visibility(self.session, Group.group_id))
        stmt = _apply_deletion_policy(stmt, deletion_policy)

        num_groups = self.session.scalar(stmt)

        # I don't see how "select count(*) ..." can return anything other than
        # an integer.
        assert num_groups is not None

        return num_groups

    @authorize(Action.READ, target=GroupTarget("group"))
    def num_members(self, group: Group | int) -> int:
        """
        Get the number of members in the given group.  This is done in a way
        that's hopefully more efficient than len(group.members).

        Args:
            group: A Group object or group_id integer primary key value

        Returns:
            A member count

        Raises:
            EntityDoesNotExistError: if the group does not exist
            EntityDeletedError: if the group is deleted
        """

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)

        # len(group.members) might require actually reading all the rows and
        # translating them into objects.  I hope to avoid that.
        group_id = get_group_id(group)
        num_members_stmt = (
            sa.select(sa.func.count())
            .select_from(GroupMember)
            .where(GroupMember.group_id == group_id)
        )

        num_members = self.session.scalar(num_members_stmt)

        # I don't see how "select count(*) ..." can return anything other than
        # an integer.
        assert num_members is not None

        return num_members

    @authorize(Action.READ, target=GroupTarget("group"))
    def num_managers(self, group: Group | int) -> int:
        """
        Get the number of managers in the given group.  This is done in a way
        that's hopefully more efficient than len(group.managers).

        Args:
            group: A Group object or group_id integer primary key value

        Returns:
            A manager count

        Raises:
            EntityDoesNotExistError: if the group does not exist
            EntityDeletedError: if the group is deleted
        """

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)

        # len(group.members) might require actually reading all the rows and
        # translating them into objects.  I hope to avoid that.
        group_id = get_group_id(group)
        num_members_stmt = (
            sa.select(sa.func.count())
            .select_from(GroupManager)
            .where(GroupManager.group_id == group_id)
        )

        num_managers = self.session.scalar(num_members_stmt)

        # I don't see how "select count(*) ..." can return anything other than
        # an integer.
        assert num_managers is not None

        return num_managers

    @authorize(Action.READ, target=GroupTarget("group"))
    def assert_group_owner(self, group: Group, user: User) -> None:
        """Ensure the user has owner permission for the group.

        Args:
            group: The group whose ownership should be checked.
            user: The user expected to own the group.

        Raises:
            EntityDoesNotExistError: If the group or user does not exist.
            EntityDeletedError: If the group or user is deleted.
            UserDoesNotOwnGroupError: If the user is not an owner of the group.
        """

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)

        manager = self.session.get(GroupManager, (user.user_id, group.group_id))
        if manager is None or not manager.owner:
            raise UserDoesNotOwnGroupError(user.user_id, group.group_id)

    @authorize(Action.READ, target=UserTarget("user"))
    def assert_user_owns_multiple_groups(self, user: User) -> None:
        """Ensure the user owns more than one non-deleted group."""

        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)
        stmt = (
            sa.select(sa.func.count())
            .select_from(GroupManager)
            .join(Group, Group.group_id == GroupManager.group_id)
            .where(GroupManager.user_id == user.user_id, GroupManager.owner.is_(True))
        )
        stmt = _apply_deletion_policy(stmt, DeletionPolicy.NOT_DELETED)
        num_owned_groups = self.session.scalar(stmt)
        assert num_owned_groups is not None

        if num_owned_groups <= 1:
            raise UserNeedsAnOwnedGroupError(user.user_id)

    @authorize(Action.MANAGE_MANAGERS, target=GroupTarget("group"))
    def add_manager(
        self, group: Group, user: User, owner: bool = False, admin: bool = False
    ) -> GroupManager:
        """
        Add a user to the managership of the given group.  If the user is
        already a manager, this is a no-op.  Permissions are ignored in that
        case.

        Args:
            group: A group
            user: A user
            owner: owner permission
            admin: admin permission

        Returns:
            The resulting GroupManager object (new or old)

        Raises:
            EntityDoesNotExistError: if the group or user does not exist
            EntityDeletedError: if the group or user is deleted
            UserNotInGroupError: if the user is not a member of the group
        """

        # Consistency rule:
        # - a manager must be a member

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)
        assert_user_in_group(self.session, user, group)

        manager = self.session.get(GroupManager, (user.user_id, group.group_id))

        if not manager:
            manager = GroupManager(
                user=user,
                owner=owner,
                admin=admin,
            )
            group.managers.append(manager)

        return manager

    @authorize(Action.MANAGE_MANAGERS, target=GroupTarget("group"))
    def remove_manager(self, group: Group, user: User) -> None:
        """
        Remove a manager of a group.  This is a no-op if the user is not a
        manager of the group.

        Args:
            group: A group
            user: A user

        Raises:
            EntityDoesNotExistError: if the group or user does not exist
            EntityDeletedError: if the group or user is deleted
            GroupNeedsAManagerError: if removal would leave the group without
                any managers
        """

        # Consistency rule:
        # - a group must have at least one manager

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)

        num_managers = self.num_managers(group)

        if num_managers == 1:
            if group.managers[0].user_id == user.user_id:
                raise GroupNeedsAManagerError(user.user_id, group.group_id)
            # else: the given user is not a manager of the group; nothing to do

        else:
            # else, num_managers ought to be > 1, unless we messed up somewhere
            # else
            manager = self.session.get(GroupManager, (user.user_id, group.group_id))
            if manager:
                self.session.delete(manager)

    @authorize(Action.MANAGE_GROUP, target=GroupTarget("group"))
    def add_member(
        self,
        group: Group,
        user: User,
        read: bool = False,
        write: bool = False,
        share_read: bool = False,
        share_write: bool = False,
    ) -> GroupMember:
        """
        Add a user to the membership of the given group.  If the user is
        already a member, this is a no-op.  Permissions are ignored in that
        case.

        Args:
            group: A group
            user: A user
            read: read permission
            write: write permission
            share_read: share_read permission
            share_write: share_write permission

        Returns:
            The resulting GroupMember object (new or old)

        Raises:
            EntityDoesNotExistError: if the group or user does not exist
            EntityDeletedError: if the group or user is deleted
        """

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)

        member = self.session.get(GroupMember, (user.user_id, group.group_id))

        if not member:
            member = GroupMember(
                read=read,
                write=write,
                share_read=share_read,
                share_write=share_write,
                user=user,
            )
            group.members.append(member)

        return member

    @authorize(Action.MANAGE_GROUP, target=GroupTarget("group"))
    def remove_member(self, group: Group, user: User) -> None:
        """
        Remove a user from a group.  This is a no-op if the user is not a
        member of the group.

        Args:
            group: A group
            user: A user

        Raises:
            EntityDoesNotExistError: if the group or user does not exist
            EntityDeletedError: if the group or user is deleted
            GroupNeedsAUserError: if removal would leave the group userless
            UserNeedsAGroupError: if removal would leave the user groupless
            UserIsManagerError: if there are sufficient members and memberships
                to remove the user, but the user is a manager of the group
        """

        # Consistency rules:
        # - A group must have at least one member
        # - A group must have at least one manager
        # - A group manager must be a member
        # - A user must be in at least one group

        assert_group_exists(self.session, group, DeletionPolicy.NOT_DELETED)
        assert_user_exists(self.session, user, DeletionPolicy.NOT_DELETED)

        num_members = self.num_members(group)

        if num_members == 1:
            if group.members[0].user_id == user.user_id:
                raise GroupNeedsAUserError(user.user_id, group.group_id)
            # else: the given user is not in the group; nothing to do
        else:
            # Group has more than one user, so we won't violate that
            # consistency rule.  But does user belong to any other groups?
            num_groups_stmt = (
                sa.select(sa.func.count())
                .select_from(GroupMember)
                .where(GroupMember.user_id == user.user_id)
            )
            num_groups = self.session.scalar(num_groups_stmt)

            if num_groups == 1:
                if user.group_memberships[0].group_id == group.group_id:
                    raise UserNeedsAGroupError(user.user_id, group.group_id)
                # else: the given user is not in the group; nothing to do
            else:
                # User has more than one group membership, so removal is not
                # prevented for that reason.  If they are a manager, we prevent
                # removal to ensure all managers are members and there is at
                # least one manager.  A user must be demoted from managership
                # before they may be removed from the group.

                managership = self.session.get(
                    GroupManager, (user.user_id, group.group_id)
                )
                if managership:
                    raise UserIsManagerError(user.user_id, group.group_id)

                member = self.session.get(GroupMember, (user.user_id, group.group_id))
                if member:
                    self.session.delete(member)


validate_authorization_declarations(GroupRepository)


def _apply_deletion_policy(
    stmt: sa.Select, deletion_policy: DeletionPolicy
) -> sa.Select:
    """
    Factored out code to add a WHERE clause to a select statement to apply
    deletion policy to it, affecting whether deleted groups are searched.

    Args:
        stmt: A select statement to modify
        deletion_policy: The policy to apply

    Returns:
        A modified select statement
    """
    if deletion_policy is DeletionPolicy.NOT_DELETED:
        stmt = stmt.where(Group.is_deleted == False)  # noqa: E712
    elif deletion_policy is DeletionPolicy.DELETED:
        stmt = stmt.where(Group.is_deleted == True)  # noqa: E712

    return stmt

    return stmt
