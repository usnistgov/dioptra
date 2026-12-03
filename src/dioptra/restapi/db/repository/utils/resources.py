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
Functionality common to resource repositories.
"""

import enum
import itertools
import typing
from collections.abc import Iterable, Sequence, Set

import sqlalchemy as sa
import sqlalchemy.orm as sao

import dioptra.restapi.db.models as m
import dioptra.restapi.errors as e
from dioptra.restapi.db.models.constants import resource_lock_types
from dioptra.restapi.db.repository.utils.checks import (
    assert_exists,
    assert_group_exists,
    assert_resource_exists,
    assert_resources_exist,
    resource_exists,
)
from dioptra.restapi.db.repository.utils.common import (
    CompatibleSession,
    DeletionPolicy,
    ExistenceResult,
    S,
    get_group_id,
    get_resource_id,
    get_resource_snapshot_id,
    get_resource_type,
)
from dioptra.restapi.db.repository.utils.search import construct_sql_query_filters
from dioptra.restapi.v1.entity_types import EntityType

# May be bound to a resource-type-specific ResourceSnapshot subclass,
# i.e. represents our python class representation of a resource type.
ResourceT = typing.TypeVar("ResourceT", bound=m.ResourceSnapshot)


class ResourceLockType(enum.Enum):
    """
    Types of resource lock
    """

    DELETED = resource_lock_types.DELETE
    READONLY = resource_lock_types.READONLY


def apply_resource_deletion_policy(
    stmt: sa.Select, deletion_policy: DeletionPolicy
) -> sa.Select:
    """
    Factored out code to add components to a SELECT statement to apply deletion
    policy to it, affecting whether deleted resources are searched.  This
    function is intended to apply to snapshot queries; it adds a join to
    Resource, which will use the foreign key relationship between Resource and
    ResourceSnapshot which already exists.  But it could in theory work with
    any other select statement having a table which has a defined foreign key
    relationship with Resource.

    Args:
        stmt: A snapshot select statement to modify
        deletion_policy: The policy to apply

    Returns:
        A modified select statement
    """

    # Use an alias, just in case the given select statement already includes a
    # join with Resource.
    resource_alias = sao.aliased(m.Resource)

    if deletion_policy is DeletionPolicy.NOT_DELETED:
        stmt = stmt.join(resource_alias).where(
            resource_alias.is_deleted == False  # noqa: E712
        )
    elif deletion_policy is DeletionPolicy.DELETED:
        stmt = stmt.join(resource_alias).where(
            resource_alias.is_deleted == True  # noqa: E712
        )

    return stmt


@typing.overload
def get_latest_snapshots(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resources: int | m.Resource | m.ResourceSnapshot,
    deletion_policy: DeletionPolicy,
) -> ResourceT | None: ...


@typing.overload
def get_latest_snapshots(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resources: Iterable[int | m.Resource | m.ResourceSnapshot],
    deletion_policy: DeletionPolicy,
) -> Sequence[ResourceT]: ...


def get_latest_snapshots(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resources: (
        int
        | m.Resource
        | m.ResourceSnapshot
        | Iterable[int | m.Resource | m.ResourceSnapshot]
    ),
    deletion_policy: DeletionPolicy,
) -> ResourceT | Sequence[ResourceT] | None:
    """
    Get the latest snapshot(s) of the given resource(s).  If "resources"
    is passed as snapshots already, they are not assumed to be the latest.
    The database is still queried and a list of possibly different snapshots
    is returned.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents the type
            of resource to get
        resources: A single or iterable of resources, resource snapshots,
            or integer resource IDs, for which to obtain the latest snapshots
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A snapshot/list of snapshots, or None/empty list if none were found
        with the given ID(s)
    """
    if isinstance(resources, (int, m.Resource, m.ResourceSnapshot)):
        resource_id_check = snap_class.resource_id == get_resource_id(resources)
    else:
        resource_id_check = snap_class.resource_id.in_(
            get_resource_id(res) for res in resources
        )

    # Extra join with Resource is important: the query produces incorrect
    # results without it!
    stmt = (
        sa.select(snap_class)
        .join(m.Resource)
        .where(
            resource_id_check,
            snap_class.resource_snapshot_id == m.Resource.latest_snapshot_id,
        )
    )
    stmt = apply_resource_deletion_policy(stmt, deletion_policy)

    snaps: ResourceT | Sequence[ResourceT] | None
    if isinstance(resources, (int, m.Resource, m.ResourceSnapshot)):
        snaps = session.scalar(stmt)
    else:
        snaps = session.scalars(stmt).unique().all()

    return snaps


def get_latest_snapshots_where(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    *where_clauses: sa.ColumnExpressionArgument,
    deletion_policy: DeletionPolicy,
) -> Sequence[ResourceT]:
    """
    Get the latest snapshot(s) of the given resource(s), filtered by the given where
    clause(s).

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents the type
            of resource to get
        resources: A single or iterable of resources, resource snapshots,
            or integer resource IDs, for which to obtain the latest snapshots
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A snapshot/list of snapshots, or None/empty list if none were found
        with the given ID(s)
    """
    stmt = (
        sa.select(snap_class)
        .join(m.Resource)
        .where(
            *where_clauses,
            snap_class.resource_snapshot_id == m.Resource.latest_snapshot_id,
        )
    )
    stmt = apply_resource_deletion_policy(stmt, deletion_policy)

    return session.scalars(stmt).all()


def get_exact_latest_snapshots(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resources: Iterable[int | m.Resource | m.ResourceSnapshot],
    deletion_policy: DeletionPolicy,
) -> Sequence[ResourceT]:
    """
    Get the latest snapshots of the given resources.  If "resources"
    is passed as snapshots already, they are not assumed to be the latest.
    The database is still queried and a list of possibly different snapshots
    is returned.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents the type
            of resource to get
        resources: An iterable of resources, resource snapshots, or integer
            resource IDs, for which to obtain the latest snapshots
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A list of snapshots matching the given IDs
    """
    resource_ids = [get_resource_id(r) for r in resources]
    snaps = get_latest_snapshots(session, snap_class, resource_ids, deletion_policy)
    if len(snaps) != len(resource_ids):
        missing = set(resource_ids) - {snap.resource_id for snap in snaps}
        raise e.EntityDoesNotExistError(EntityType.NONE, resource_ids=sorted(missing))

    return snaps


def get_one_resource(
    session: CompatibleSession[S],
    resource: m.Resource | m.ResourceSnapshot | int,
    deletion_policy: DeletionPolicy,
) -> m.Resource:
    """
    Get the a resource given the resource, resource snapshot, or resource ID; require
    that exactly one is found, or raise an exception.

    Args:
        session: An SQLAlchemy session
        resource: A resource or resource snapshot or integer resource ID
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A resource

    Raises:
        EntityDoesNotExistError: if the resource does not exist in the database
            (deleted or not)
        EntityExistsError: if the resource exists and is not deleted, but
            policy was to find a deleted resource
        EntityDeletedError: if the resource is deleted, but policy was to find
            a non-deleted resource
    """
    resource_id = get_resource_id(resource)
    resource_type = get_resource_type(resource)

    stmt = sa.select(m.Resource).where(m.Resource.resource_id == resource_id)
    resource_obj: m.Resource | None = session.scalar(stmt)

    if resource_obj is None:
        existence_result = ExistenceResult.DOES_NOT_EXIST
    elif resource_obj.is_deleted:
        existence_result = ExistenceResult.DELETED
    else:
        existence_result = ExistenceResult.EXISTS

    # Here, we combine the passed-in deletion policy with existence, to
    # determine the exception.
    assert_exists(
        deletion_policy,
        existence_result,
        resource_type,
        resource_id,
    )

    # The above assert_exists() function would have raised an exception, so
    # latest can't be None here.
    assert resource_obj is not None
    return resource_obj


def get_one_latest_snapshot(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resource: int | m.Resource | m.ResourceSnapshot,
    deletion_policy: DeletionPolicy,
) -> ResourceT:
    """
    Get the latest snapshot of the given resource; require that exactly one is
    found, or raise an exception.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents the type
            of resource to get
        resource: A resource, resource snapshot, or integer resource ID,
            for which to obtain the latest snapshot
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A snapshot

    Raises:
        EntityDoesNotExistError: if the resource does not exist in the database
            (deleted or not)
        EntityExistsError: if the resource exists and is not deleted, but
            policy was to find a deleted resource
        EntityDeletedError: if the resource is deleted, but policy was to find
            a non-deleted resource
    """

    # ignore deletion_policy here and get whatever is in the DB.  We need it
    # to determine its status, to figure out which exception we need to throw
    # (if any).
    latest = get_latest_snapshots(session, snap_class, resource, DeletionPolicy.ANY)

    if latest is None:
        existence_result = ExistenceResult.DOES_NOT_EXIST
    elif latest.resource.is_deleted:
        existence_result = ExistenceResult.DELETED
    else:
        existence_result = ExistenceResult.EXISTS

    resource_id: int | None
    if latest:
        resource_type = get_resource_type(latest)
        resource_id = latest.resource_id
    elif isinstance(resource, (m.Resource, m.ResourceSnapshot)):
        resource_type = get_resource_type(resource)
        resource_id = get_resource_id(resource)
    else:  # resource is an int
        resource_type = EntityType.RESOURCE
        resource_id = resource

    # Here, we combine the passed-in deletion policy with existence, to
    # determine the exception.
    assert_exists(deletion_policy, existence_result, resource_type, resource_id)

    # The above assert_exists() function would have raised an exception, so
    # latest can't be None here.
    assert latest is not None
    return latest


def get_one_snapshot(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resource: int | m.Resource,
    snapshot: int | m.ResourceSnapshot,
    deletion_policy: DeletionPolicy,
    *,
    resource_type: EntityType | None = None,
) -> ResourceT:
    """
    Get the a specific resource snapshot given the resource snapshot ID; require that
    exactly one is found, or raise an exception.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents the type
            of resource to get
        resource: A resource or integer resource ID
        snapshot: A resource snapshot or integer snapshot ID
        resource_type: Entity type for errors when the snapshot ID is not found.
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        A snapshot

    Raises:
        EntityDoesNotExistError: if the resource does not exist in the database
            (deleted or not)
        EntityExistsError: if the resource exists and is not deleted, but
            policy was to find a deleted resource
        EntityDeletedError: if the resource is deleted, but policy was to find
            a non-deleted resource
    """
    resource_id = get_resource_id(resource)
    snapshot_id = get_resource_snapshot_id(snapshot)

    stmt = (
        sa.select(snap_class)
        .join(m.Resource)
        .where(
            m.Resource.resource_id == resource_id,
            snap_class.resource_snapshot_id == snapshot_id,
        )
    )

    snapshot_obj: ResourceT | None = session.scalar(stmt)

    if snapshot_obj is None:
        existence_result = ExistenceResult.DOES_NOT_EXIST
    elif snapshot_obj.resource.is_deleted:
        existence_result = ExistenceResult.DELETED
    else:
        existence_result = ExistenceResult.EXISTS

    # Here, we combine the passed-in deletion policy with existence, to
    # determine the exception.
    assert_exists(
        deletion_policy,
        existence_result,
        resource_type or get_resource_type(snapshot_obj or snapshot),
        resource_id,
        snapshot_id=snapshot_id,
    )

    # The above assert_exists() function would have raised an exception, so
    # latest can't be None here.
    assert snapshot_obj is not None
    return snapshot_obj


def get_snapshots_paged(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    resource_id: int,
    resource_type: EntityType,
    searchable_fields: dict[str, typing.Any],
    filters: list[dict],
    page_start: int,
    page_length: int,
    deletion_policy: DeletionPolicy,
    *,
    snapshot_filter: sa.ColumnElement[bool] | None = None,
) -> tuple[Sequence[ResourceT], int]:
    """Get a resource's history, ordered by creation time and snapshot ID.

    Unlike resource collection queries, this includes historical snapshots.
    The resource must exist and satisfy the deletion policy even when the
    search matches no snapshots. Nonpositive page lengths mean unlimited.
    An optional snapshot_filter scopes both the count and page to an association.
    """
    assert_resource_exists(
        session, resource_id, deletion_policy, resource_type=resource_type
    )
    criteria = [snap_class.resource_id == resource_id]
    if snapshot_filter is not None:
        criteria.append(snapshot_filter)
    sql_filter = construct_sql_query_filters(filters, searchable_fields)
    if sql_filter is not None:
        criteria.append(sql_filter)

    count = session.scalar(
        sa.select(sa.func.count()).select_from(snap_class).where(*criteria)
    )
    assert count is not None
    if count == 0:
        return [], count

    stmt = (
        sa.select(snap_class)
        .where(*criteria)
        .order_by(snap_class.created_on, snap_class.resource_snapshot_id)
        .offset(page_start)
    )
    if page_length > 0:
        stmt = stmt.limit(page_length)
    return session.scalars(stmt).unique().all(), count


def get_one_latest_child_snapshot(
    session: CompatibleSession[S],
    child_class: typing.Type[ResourceT],
    child_resource_type: EntityType,
    child_resource_id: int,
    parent_class: typing.Type[m.ResourceSnapshot],
    parent_resource_id: int,
    association_class: type,
    parent_snapshot_fk: typing.Any,
    child_snapshot_fk: typing.Any,
    deletion_policy: DeletionPolicy,
    *,
    parent_resource_type: EntityType,
) -> ResourceT:
    """
    Get the latest child snapshot scoped to its parent.

    Active children must belong to the latest parent snapshot. Deleted children
    may belong to an earlier parent snapshot when the deletion policy allows it.

    This supports resources whose parent/child membership is represented by a
    snapshot association table instead of the resource_dependencies table.

    Args:
        session: An SQLAlchemy session
        child_class: The ResourceSnapshot subclass representing the child type
        child_resource_type: The child entity type to use in errors
        child_resource_id: The child resource ID
        parent_class: The ResourceSnapshot subclass representing the parent type
        parent_resource_id: The parent resource ID
        parent_resource_type: The expected parent entity type
        association_class: The ORM class for the snapshot association table
        parent_snapshot_fk: The association column referencing the parent snapshot
        child_snapshot_fk: The association column referencing the child snapshot
        deletion_policy: Whether to look at deleted child resources,
            non-deleted child resources, or all child resources

    Returns:
        The child snapshot

    Raises:
        EntityDoesNotExistError: if the parent resource does not exist, or if the
            child resource does not exist in the database or is not associated with
            the parent under the requested deletion policy
        EntityDeletedError: if the parent is deleted and policy is NOT_DELETED,
            or if the child is deleted
            but policy was to find a non-deleted child
        EntityExistsError: if the child exists and is not deleted, but policy was
            to find a deleted child
    """

    assert_resource_exists(
        session,
        parent_resource_id,
        deletion_policy=(
            DeletionPolicy.NOT_DELETED
            if deletion_policy is DeletionPolicy.NOT_DELETED
            else DeletionPolicy.ANY
        ),
        resource_type=parent_resource_type,
    )

    parent_resource = sao.aliased(m.Resource)
    parent_snapshot = sao.aliased(parent_class, flat=True)
    child_resource = sao.aliased(m.Resource)

    stmt = (
        sa.select(child_class)
        .join(
            child_resource,
            child_class.resource_id == child_resource.resource_id,
        )
        .join(
            association_class,
            child_snapshot_fk == child_class.resource_snapshot_id,
        )
        .join(
            parent_snapshot,
            parent_snapshot_fk == parent_snapshot.resource_snapshot_id,
        )
        .join(
            parent_resource,
            parent_snapshot.resource_id == parent_resource.resource_id,
        )
        .where(
            child_class.resource_id == child_resource_id,
            child_class.resource_snapshot_id == child_resource.latest_snapshot_id,
            parent_snapshot.resource_id == parent_resource_id,
        )
    )

    membership = (
        parent_snapshot.resource_snapshot_id == parent_resource.latest_snapshot_id
    )
    if deletion_policy is not DeletionPolicy.NOT_DELETED:
        membership = sa.or_(membership, child_resource.is_deleted)
    stmt = stmt.where(membership)

    child = session.scalars(stmt).unique().one_or_none()

    if child is None:
        existence_result = ExistenceResult.DOES_NOT_EXIST
    elif child.resource.is_deleted:
        existence_result = ExistenceResult.DELETED
    else:
        existence_result = ExistenceResult.EXISTS

    assert_exists(
        deletion_policy,
        existence_result,
        child_resource_type,
        child_resource_id,
    )

    assert child is not None
    return child


def get_latest_child_snapshots(
    session: CompatibleSession[S],
    child_class: typing.Type[ResourceT],
    parent: m.Resource | m.ResourceSnapshot | int,
    deletion_policy: DeletionPolicy,
    *,
    parent_resource_type: EntityType,
) -> Sequence[ResourceT]:
    """
    Get the children of the given resource as their latest snapshots.  If
    parent is a Resource or ResourceSnapshot object, the returned sequence
    may be shorter than len(parent.children) if any of the children don't
    exist, or were filtered out due to deletion policy.

    Args:
        session: An SQLAlchemy session
        child_class: A ResourceSnapshot subclass, which represents which type
            of resource to get (the child type)
        parent: A resource, snapshot, or resource_id integer primary key
            value
        deletion_policy: Whether to look at deleted child resources,
            non-deleted resources, or all resources
        parent_resource_type: The expected parent entity type

    Returns:
        The child snapshots

    Raises:
        EntityDoesNotExistError: if parent does not exist
        EntityDeletedError: if parent is deleted
    """

    assert_resource_exists(
        session,
        parent,
        deletion_policy=DeletionPolicy.ANY,
        resource_type=parent_resource_type,
    )

    child_resources: Sequence[m.Resource | int]
    if isinstance(parent, (m.Resource, m.ResourceSnapshot)):
        child_resources = parent.children
    else:
        stmt = sa.select(m.resource_dependencies_table.c.child_resource_id).where(
            m.resource_dependencies_table.c.parent_resource_id == parent
        )
        child_resources = session.scalars(stmt).all()

    child_snaps = get_latest_snapshots(
        session,
        child_class,
        child_resources,
        deletion_policy,
    )

    return child_snaps


# The type ignore below is necessary because it seems to be impossible to
# express the correct types in the overloads below.  Mypy treats "str" as
# compatible with "Iterable[str]".  Technically that's not wrong, since you can
# iterate through a string and get strings (all length-1, the individual
# characters).  But the implementation special cases str as:
#
#     if isinstance(name, str):
#         ...  # first overload
#     else:
#         ...  # second overload
#
# So what I really need to be able to express are two cases: (1) str and
# (2) Iterable[str] *but not str itself!*  I think there is no way to write a
# type annotation with a negative clause which excludes a special case.  So
# mypy gives the error that the overloads "overlap with incompatible return
# types".  It also says: "Flipping the order of overloads will fix this error",
# and it did make the error go away, but also causes mypy to misunderstand
# function calls (match them to the wrong overload).  So it's really just
# trading one mypy error for another.
#
# It seems the only thing you can do for now is use the overload order below,
# and turn the overload-overlap error off.
#
# See also:
# https://github.com/python/typing/issues/256
# https://github.com/python/mypy/issues/11001
@typing.overload
def get_snapshot_by_name(  # type: ignore[overload-overlap]
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    name: str,
    group: m.Group | int,
    deletion_policy: DeletionPolicy,
) -> ResourceT | None: ...


@typing.overload
def get_snapshot_by_name(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    name: Iterable[str],
    group: m.Group | int,
    deletion_policy: DeletionPolicy,
) -> Sequence[ResourceT]: ...


def get_snapshot_by_name(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    name: str | Iterable[str],
    group: m.Group | int,
    deletion_policy: DeletionPolicy,
) -> ResourceT | Sequence[ResourceT] | None:
    """
    Get the latest snapshot(s) of resource(s), by name(s).

    snap_class must have an attribute named "name" which maps to the name
    column of its table.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents which type
            of resource to get, with a "name" attribute
        name: The name(s) to search for as a single string or iterable of
            strings
        group: A group/group ID, to disambiguate same-named resources across
            groups
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources

    Returns:
        If a single name is passed, a resource snapshot is returned, or None
        if one was not found with the given name.  If an iterable of names is
        passed, a sequence of snapshots is returned, which will be empty if
        none were found.

    Raises:
        EntityDoesNotExistError: if the given group does not exist
        EntityDeletedError: if the given group is deleted
    """
    assert_group_exists(session, group, DeletionPolicy.NOT_DELETED)
    group_id = get_group_id(group)

    if isinstance(name, str):
        name_check = snap_class.name == name
    else:
        name_check = snap_class.name.in_(name)

    stmt = (
        sa.select(snap_class)
        .join(m.Resource)
        .where(
            snap_class.resource_snapshot_id == m.Resource.latest_snapshot_id,
            m.Resource.group_id == group_id,
            name_check,
        )
    )

    stmt = apply_resource_deletion_policy(stmt, deletion_policy)

    resource: ResourceT | Sequence[ResourceT] | None
    if isinstance(name, str):
        resource = session.scalar(stmt)
    else:
        resource = session.scalars(stmt).all()

    return resource


def create_resource_children(
    session: CompatibleSession[S],
    child_class: typing.Type[ResourceT],
    parent: m.Resource | m.ResourceSnapshot,
    new_children: Iterable[m.Resource | ResourceT | int],
) -> Sequence[ResourceT]:
    """
    Appends the children of the given resource to the given children.

    This is distinct from `set_resource_children` and `append_resource_children` as the
    parent does not need to exist in the database yet. Therefore parent cannot be an id.

    It is intended to be used when a new resource is being created. The function can be
    called once per child type.

    Args:
        session: An SQLAlchemy session
        child_class: A ResourceSnapshot subclass, which represents which type
            of resource is being set (the child type)
        parent: A resource or snapshot
        new_children: The children to set

    Returns:
        The new children, as their latest snapshots

    Raises:
        EntityDoesNotExistError: if parent or any child does not exist
        EntityDeletedError: if parent or any child is deleted
    """
    child_snaps = get_exact_latest_snapshots(
        session,
        child_class,
        new_children,
        DeletionPolicy.ANY,
    )

    existing_child_ids = {c.resource_id for c in parent.children}
    new_children_to_add = [
        child.resource
        for child in child_snaps
        if child.resource_id not in existing_child_ids
    ]
    parent.children.extend(new_children_to_add)

    return child_snaps


def set_resource_children(
    session: CompatibleSession[S],
    child_class: typing.Type[ResourceT],
    parent: m.Resource | m.ResourceSnapshot | int,
    new_children: Iterable[m.Resource | ResourceT | int],
    child_resource_type: EntityType,
) -> Sequence[ResourceT]:
    """
    Set the children of the given resource to the given children.  This replaces all
    existing children of child_class resource type with the given resources. It does not
    modify children of different resource types.


    Args:
        session: An SQLAlchemy session
        child_class: A ResourceSnapshot subclass, which represents which type
            of resource is being set (the child type)
        parent: A resource, snapshot, or resource_id integer primary key
            value
        new_children: The children to set

    Returns:
        The new children of child_class type, as their latest snapshots

    Raises:
        EntityDoesNotExistError: if parent or any child does not exist
        EntityDeletedError: if parent or any child is deleted
    """

    assert_resources_exist(session, new_children, DeletionPolicy.NOT_DELETED)

    parent = get_one_resource(session, parent, DeletionPolicy.NOT_DELETED)

    child_snaps = get_latest_snapshots(
        session,
        child_class,
        new_children,
        DeletionPolicy.ANY,
    )
    new_children_resources = [child.resource for child in child_snaps]

    children_to_keep = [
        child
        for child in parent.children
        if child.resource_type != child_resource_type.db_table_name
    ]

    parent.children = children_to_keep + new_children_resources

    return child_snaps


def append_resource_children(
    session: CompatibleSession[S],
    child_class: typing.Type[ResourceT],
    parent: m.Resource | m.ResourceSnapshot | int,
    new_children: Iterable[m.Resource | ResourceT | int],
    *,
    parent_resource_type: EntityType,
) -> Sequence[ResourceT]:
    """
    Add the given children to the given parent.

    Args:
        session: An SQLAlchemy session
        child_class: A ResourceSnapshot subclass, which represents which type
            of resource is being added (the child type)
        parent: A resource, snapshot, or resource_id integer primary key
            value
        new_children: The children to add
        parent_resource_type: The expected parent entity type

    Returns:
        The complete list of resulting children, as latest snapshots (including
        both pre-existing and new children).

    Raises:
        EntityDoesNotExistError: if parent or any new child does not exist
        EntityDeletedError: if parent or any new child is deleted
    """

    assert_resource_exists(
        session,
        parent,
        DeletionPolicy.NOT_DELETED,
        resource_type=parent_resource_type,
    )
    parent = get_one_resource(session, parent, DeletionPolicy.NOT_DELETED)

    assert_resources_exist(session, new_children, DeletionPolicy.NOT_DELETED)
    existing_child_snaps = get_latest_child_snapshots(
        session,
        child_class,
        parent,
        DeletionPolicy.ANY,
        parent_resource_type=parent_resource_type,
    )

    new_child_ids = {get_resource_id(new_child) for new_child in new_children}

    # Don't trust the new children are disjoint from the old...
    new_child_ids.difference_update(
        get_resource_id(child) for child in existing_child_snaps
    )

    new_child_snaps = get_latest_snapshots(
        session,
        child_class,
        new_child_ids,
        # we already checked above that all children existed anyway...
        DeletionPolicy.ANY,
    )

    parent.children.extend(
        new_child_snap.resource for new_child_snap in new_child_snaps
    )

    # Sequences don't support "+" for concatenation
    return list(itertools.chain(existing_child_snaps, new_child_snaps))


def unlink_child(
    session: CompatibleSession[S],
    parent: m.Resource | m.ResourceSnapshot | int,
    child: m.Resource | m.ResourceSnapshot | int,
    child_resource_type: EntityType,
):
    """
    "Unlink" the given child from the given parent.  This only severs the
    relationship; it does not delete either resource.  If there is no
    parent/child relationship, this is a no-op.

    Args:
        session: An SQLAlchemy session
        parent: A resource, snapshot, or resource_id integer primary key
            value
        child: A resource, snapshot, or resource_id integer primary key
            value

    Raises:
        EntityDoesNotExistError: if parent or child do not exist
    """
    parent = get_one_resource(session, parent, DeletionPolicy.ANY)
    child = get_one_resource(session, child, DeletionPolicy.ANY)

    if child.resource_type != child_resource_type.db_table_name:
        raise e.EntityDoesNotExistError(
            child_resource_type, resource_id=child.resource_id
        )

    child_id = get_resource_id(child)
    parent.children = [x for x in parent.children if get_resource_id(x) != child_id]


def unlink_parents(
    session: CompatibleSession[S],
    child: m.Resource | m.ResourceSnapshot | int,
):
    """
    "Unlink" the all parents from the given child.  This only severs the
    relationship; it does not delete either resource.  If there is no
    parent/child relationship, this is a no-op.

    Args:
        session: An SQLAlchemy session
        child: A resource, snapshot, or resource_id integer primary key
            value

    Raises:
        EntityDoesNotExistError: if the child do not exist
    """

    child = get_one_resource(session, child, DeletionPolicy.ANY)
    child.parents.clear()


def unlink_children(
    session: CompatibleSession[S],
    parent: m.Resource | m.ResourceSnapshot | int,
    resource_type: EntityType,
) -> list[int]:
    """
    "Unlink" children of the given type from the given parent. If type is None,
    unlink all children. This only severs the relationship; it does not delete either
    resource.  If there is no parent/child relationship, this is a no-op.

    Args:
        session: An SQLAlchemy session
        parent: A resource, snapshot, or resource_id integer primary key
            value
        child: A resource, snapshot, or resource_id integer primary key
            value
    """
    parent = get_one_resource(session, parent, DeletionPolicy.ANY)

    resource_ids = {child.resource_id for child in parent.children}
    if resource_type is EntityType.NONE:
        parent.children = []
    else:
        children = [
            child
            for child in parent.children
            if child.resource_type != resource_type.db_table_name
        ]
        resource_ids = resource_ids - {child.resource_id for child in children}
        parent.children = children

    return list(resource_ids)


def delete_resource(
    session: CompatibleSession[S],
    resource: m.Resource | m.ResourceSnapshot | int,
    expected_resource_type: EntityType,
) -> None:
    """
    Common routine for deleting a resource.  No-op if the resource is already
    deleted.  This function differs from add_resource_lock_types() in that this
    function requires that the given resource exists.

    Args:
        session: An SQLAlchemy session
        resource: A resource, snapshot, or resource_id integer primary key
            value
        expected_resource_type: The type of resource being deleted

    Raises:
        EntityDoesNotExistError: if the resource does not exist
        ReadOnlyLockError: if the resource exists, is not deleted, and has a
            read-only lock

    See Also:
        - :py:func:`add_resource_lock_types`
    """

    exists_result = resource_exists(session, resource, expected_resource_type)

    if exists_result is ExistenceResult.DOES_NOT_EXIST:
        resource_id = get_resource_id(resource)
        raise e.EntityDoesNotExistError(expected_resource_type, resource_id=resource_id)

    if exists_result is ExistenceResult.EXISTS:
        add_resource_lock_types(session, resource, {ResourceLockType.DELETED})

    # else: exists_result is DELETED; nothing to do.


def get_resource_lock_types(
    session: CompatibleSession[S],
    resource: m.Resource | m.ResourceSnapshot | int,
) -> set[ResourceLockType]:
    """
    Get the types of locks set on the given resource.  This does not return
    the actual lock objects, just their types as ResourceLockType enum values.
    For use cases targeting the read-only lock specifically, see also
    resource_modifiable()/assert_resource_modifiable().  Those functions only
    check for the existence of the lock but don't return it, so they can be
    more efficient.

    Args:
        session: An SQLAlchemy session
        resource: A resource, snapshot, or resource_id integer primary key
            value

    Returns:
        A set of ResourceLockType values.  The set will be empty if the
        resource doesn't exist.

    See Also:
        - :py:func:`resource_modifiable`
        - :py:func:`assert_resource_modifiable`
    """
    lock_types = set()

    resource_id = get_resource_id(resource)
    if resource_id is not None:
        stmt = sa.select(m.ResourceLock).where(
            m.ResourceLock.resource_id == resource_id
        )

        locks = session.scalars(stmt)
        for lock in locks:
            lock_types.add(ResourceLockType(lock.resource_lock_type))

    return lock_types


def add_resource_lock_types(
    session: CompatibleSession[S],
    resource: m.Resource | m.ResourceSnapshot | int,
    lock_types: Set[ResourceLockType],
) -> None:
    """
    Add ResourceLock objects of the given types, for the given resource.
    This function does not require the resource to exist, if it is given as a
    Resource or ResourceSnapshot object.  This is so locks can be added to
    resources as part of their creation, within the same transaction.  If
    resource is given as an integer resource ID, and the ID does not resolve to
    a resource, an exception is raised.

    If any of the given lock types already exist on the resource, they are
    skipped and don't produce an error.

    This function doesn't prohibit adding a delete lock to a non-existent
    resource (i.e. bringing a resource into existence in an already-deleted
    state), although that may not be useful.

    Args:
        session: An SQLAlchemy session
        resource: A resource, snapshot, or resource_id integer primary key
            value
        lock_types: The lock types to add

    Raises:
        EntityDeletedError: if a lock would be added to a deleted resource
        EntityDoesNotExistError: if resource was given as an int which didn't
            resolve to a resource
        ReadOnlyLockError: if lock would be added to a non-deleted readonly
            resource

    See Also:
        - :py:func:`delete_resource`
    """
    resource_id = get_resource_id(resource)
    resource_type = get_resource_type(resource)

    existing_lock_types = get_resource_lock_types(session, resource)
    types_to_add = lock_types - existing_lock_types

    if ResourceLockType.DELETED in existing_lock_types:
        # resource_id can't be None if the resource is deleted; it must exist
        # in the db with a delete lock
        assert resource_id is not None
        if types_to_add:
            raise e.EntityDeletedError(
                resource_type, resource_id, resource_id=resource_id
            )

    if ResourceLockType.READONLY in existing_lock_types:
        if types_to_add:
            raise e.ReadOnlyLockError(resource_type, resource_id=resource_id)

    else:
        # here, we really need the Resource object; ResourceLock's
        # constructor is just designed that way.
        if isinstance(resource, int):
            resource_obj = session.get(m.Resource, resource)
            if not resource_obj:
                raise e.EntityDoesNotExistError(resource_type, resource_id=resource)
        elif isinstance(resource, m.ResourceSnapshot):
            resource_obj = resource.resource
        else:
            resource_obj = resource

        for lock_type in types_to_add:
            lock = m.ResourceLock(lock_type.value, resource_obj)
            session.add(lock)


def get_by_filters_paged(
    session: CompatibleSession[S],
    snap_class: typing.Type[ResourceT],
    sortable_fields: dict[str, typing.Any],
    searchable_fields: dict[str, typing.Any],
    group: m.Group | int | None,
    filters: list[dict],
    page_start: int,
    page_length: int,
    sort_by: str | None,
    descending: bool,
    deletion_policy: DeletionPolicy = DeletionPolicy.NOT_DELETED,
    additional_query_terms: typing.Sequence[
        typing.Callable[[sa.Select], sa.Select]
    ] = (),
    unique_results: bool = False,
) -> tuple[Sequence[ResourceT], int]:
    """
    Get some resources according to search criteria.

    Args:
        session: An SQLAlchemy session
        snap_class: A ResourceSnapshot subclass, which represents which type
            of resource to get
        sortable_fields: Determines the legal values for the "sort_by"
            argument.  This is a dict which maps a legal sort_by value to
            an attribute corresponding to a table column to sort by.
        searchable_fields: Determines the legal filters in the "filters"
            argument.  This is a dict which maps from a search field name to a
            function of one argument which transforms a query string to an
            SQLAlchemy expression usable in the WHERE clause of a SELECT
            statement, i.e. to filter table rows.  The query string will be
            an SQL "LIKE" pattern.
        group: Limit resources to those owned by this group; None to not limit
            the search
        filters: Search criteria, see parse_search_text()
        page_start: Zero-based row index where the page should start
        page_length: Maximum number of rows in the page; use <= 0 for
            unlimited length
        sort_by: Sort criterion; must be a key of sortable_fields.  None
            to sort in an implementation-dependent way.
        descending: Whether to sort in descending order; only applicable
            if sort_by is given
        deletion_policy: Whether to look at deleted resources, non-deleted
            resources, or all resources
        unique_results: Whether to deduplicate the scalar result; required for
            snapshots with joined-eager collection relationships

    Returns:
        A 2-tuple including the page of resources and total count of matching
        resources which exist

    Raises:
        SearchParseError: if filters includes a non-searchable field
        SortParameterValidationError: if sort_by is a non-sortable field
        EntityDoesNotExistError: if the given group does not exist
        EntityDeletedError: if the given group is deleted
    """
    sql_filter = construct_sql_query_filters(filters, searchable_fields)
    if sort_by and sort_by not in sortable_fields:
        raise e.SortParameterValidationError("resource", sort_by)

    group_id = None if group is None else get_group_id(group)

    if group_id is not None:
        assert_group_exists(session, group_id, DeletionPolicy.NOT_DELETED)

    count_stmt = (
        sa.select(sa.func.count())
        .select_from(snap_class)
        .join(m.Resource)
        .where(snap_class.resource_snapshot_id == m.Resource.latest_snapshot_id)
    )

    if group_id is not None:
        count_stmt = count_stmt.where(m.Resource.group_id == group_id)

    if sql_filter is not None:
        count_stmt = count_stmt.where(sql_filter)

    count_stmt = apply_resource_deletion_policy(count_stmt, deletion_policy)

    count_stmt = _apply_query_terms(count_stmt, additional_query_terms)

    current_count = session.scalar(count_stmt)

    # For mypy: a "SELECT count(*)..." query should never return NULL.
    assert current_count is not None

    snaps: Sequence[ResourceT]
    if current_count == 0:
        snaps = []
    else:
        page_stmt = (
            sa.select(snap_class)
            .join(m.Resource)
            .where(snap_class.resource_snapshot_id == m.Resource.latest_snapshot_id)
        )

        if group_id is not None:
            page_stmt = page_stmt.where(m.Resource.group_id == group_id)

        if sql_filter is not None:
            page_stmt = page_stmt.where(sql_filter)

        page_stmt = apply_resource_deletion_policy(page_stmt, deletion_policy)

        if sort_by:
            sort_criteria = sortable_fields[sort_by]
            if descending:
                sort_criteria = sort_criteria.desc()
        else:
            # *must* enforce a sort order for consistent paging
            sort_criteria = snap_class.resource_snapshot_id
        page_stmt = page_stmt.order_by(sort_criteria)

        page_stmt = page_stmt.offset(page_start)

        if page_length > 0:
            page_stmt = page_stmt.limit(page_length)

        page_stmt = _apply_query_terms(page_stmt, additional_query_terms)

        scalar_result = session.scalars(page_stmt)
        if unique_results:
            scalar_result = scalar_result.unique()
        snaps = scalar_result.all()

    return snaps, current_count


def _apply_query_terms(
    stmt: sa.Select,
    query_terms: typing.Iterable[typing.Callable[[sa.Select], sa.Select]],
) -> sa.Select:
    for query_term in query_terms:
        stmt = query_term(stmt)
    return stmt


__all__ = [
    "ResourceLockType",
    "ResourceT",
    "add_resource_lock_types",
    "append_resource_children",
    "apply_resource_deletion_policy",
    "create_resource_children",
    "delete_resource",
    "get_by_filters_paged",
    "get_latest_child_snapshots",
    "get_latest_snapshots",
    "get_latest_snapshots_where",
    "get_exact_latest_snapshots",
    "get_one_latest_child_snapshot",
    "get_one_latest_snapshot",
    "get_one_resource",
    "get_one_snapshot",
    "get_snapshots_paged",
    "get_resource_lock_types",
    "get_snapshot_by_name",
    "set_resource_children",
    "unlink_parents",
    "unlink_child",
    "unlink_children",
]
