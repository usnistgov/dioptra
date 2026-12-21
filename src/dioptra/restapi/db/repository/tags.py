"""Tag persistence and resource-tag operations."""

import datetime
from collections.abc import Iterable

from sqlalchemy import func, select

from dioptra.restapi.authorization.decorators import (
    CollectionTarget,
    CollectionVisibility,
    GroupTarget,
    ResourceTarget,
    TagTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository import utils
from dioptra.restapi.db.repository.visibility import group_visibility
from dioptra.restapi.errors import (
    EntityDoesNotExistError,
    EntityExistsError,
    SortParameterValidationError,
)
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.shared.search_parser import construct_sql_query_filters


class TagRepository:
    SEARCHABLE_FIELDS = {"name": lambda x: m.Tag.name.like(x)}
    SORTABLE_FIELDS = {
        "name": m.Tag.name,
        "createdOn": m.Tag.created_on,
        "lastModifiedOn": m.Tag.last_modified_on,
    }

    def __init__(self, session: utils.CompatibleSession[utils.S]) -> None:
        self.session = session

    @authorize(Action.CREATE, target=GroupTarget("group_id"))
    def create(self, name: str, group_id: int, creator: m.User) -> m.Tag:
        """Create a uniquely named tag in an authorized, active group."""
        group = self.session.get(m.Group, group_id)
        utils.assert_group_exists(
            self.session, group_id, utils.DeletionPolicy.NOT_DELETED
        )
        self._assert_name_available(name, group_id)
        tag = m.Tag(name=name, owner=group, creator=creator)
        self.session.add(tag)
        return tag

    def _assert_name_available(
        self, name: str, group_id: int, tag_id: int | None = None
    ) -> None:
        duplicate = self.get_by_name(name, group_id)
        if duplicate is not None and duplicate.tag_id != tag_id:
            raise EntityExistsError(
                EntityType.TAG, duplicate.tag_id, name=name, group_id=group_id
            )

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_name(self, name: str, group_id: int) -> m.Tag | None:
        """Return the named tag when its group is visible to the actor."""
        return self.session.scalar(
            select(m.Tag).where(
                m.Tag.name == name,
                m.Tag.group_id == group_id,
                group_visibility(self.session, m.Tag.group_id),
            )
        )

    @authorize(Action.READ, target=TagTarget("tag_id"))
    def get_one(self, tag_id: int) -> m.Tag:
        """Return an authorized tag, raising if it does not exist."""
        tag = self.session.get(m.Tag, tag_id)
        if tag is None:
            raise EntityDoesNotExistError(EntityType.TAG, tag_id=tag_id)
        return tag

    @authorize(Action.UPDATE, target=TagTarget("tag_id"))
    def update(self, tag_id: int, name: str) -> m.Tag:
        """Rename an authorized tag, preserving group-local name uniqueness."""
        tag = self.get_one(tag_id)
        utils.assert_group_exists(
            self.session, tag.group_id, utils.DeletionPolicy.NOT_DELETED
        )
        self._assert_name_available(name, tag.group_id, tag_id)
        tag.name = name
        tag.last_modified_on = datetime.datetime.now(tz=datetime.timezone.utc)
        return tag

    @authorize(Action.DELETE, target=TagTarget("tag_id"))
    def delete(self, tag_id: int) -> None:
        """Delete a tag after checking write authority over its group."""
        self.session.delete(self.get_one(tag_id))

    @authorize(Action.READ, target=CollectionTarget(CollectionVisibility.GROUP))
    def get_by_filters_paged(
        self,
        group_id: int | None,
        search_string: str,
        page_start: int,
        page_length: int,
        sort_by: str,
        descending: bool,
    ) -> tuple[list[m.Tag], int]:
        """Return a visible tag page and its total count before pagination."""
        filters = [group_visibility(self.session, m.Tag.group_id)]
        if group_id is not None:
            filters.append(m.Tag.group_id == group_id)
        if search_string:
            filters.append(
                construct_sql_query_filters(search_string, self.SEARCHABLE_FIELDS)
            )
        count = self.session.scalar(select(func.count(m.Tag.tag_id)).where(*filters))
        stmt = select(m.Tag).where(*filters).offset(page_start).limit(page_length)
        if sort_by:
            if sort_by not in self.SORTABLE_FIELDS:
                raise SortParameterValidationError(
                    EntityType.TAG.db_table_name, sort_by
                )
            column = self.SORTABLE_FIELDS[sort_by]
            stmt = stmt.order_by(column.desc() if descending else column.asc())
        else:
            stmt = stmt.order_by(m.Tag.tag_id)
        return list(self.session.scalars(stmt)), count

    @authorize(Action.READ, target=TagTarget("tag_id"))
    def get_resources(
        self, tag_id: int, resource_type: str | None, page_start: int, page_length: int
    ) -> tuple[list[m.Resource], int]:
        """List visible resources associated with an authorized tag."""
        self.get_one(tag_id)
        filters = [
            m.Resource.tags.any(m.Tag.tag_id == tag_id),
            group_visibility(self.session, m.Resource.group_id),
        ]
        if resource_type is not None:
            filters.append(m.Resource.resource_type == resource_type)
        count = self.session.scalar(
            select(func.count(m.Resource.resource_id)).where(*filters)
        )
        stmt = (
            select(m.Resource)
            .where(*filters)
            .order_by(m.Resource.resource_id)
            .offset(page_start)
            .limit(page_length)
        )
        return list(self.session.scalars(stmt)), count

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_resource(self, resource_id: int, resource_type: str) -> m.Resource:
        """Resolve an authorized, active resource of the requested type."""
        resource = self.session.scalar(
            select(m.Resource).where(
                m.Resource.resource_id == resource_id,
                m.Resource.resource_type == resource_type,
                m.Resource.is_deleted.is_(False),
            )
        )
        if resource is None:
            raise EntityDoesNotExistError(
                EntityType.get_from_db_table_name(resource_type),
                resource_id=resource_id,
            )
        return resource

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_resource_tags(self, resource_id: int, resource_type: str) -> list[m.Tag]:
        """Return visible tags on the authorized resource, ordered by tag ID."""
        self.get_resource(resource_id, resource_type)
        return list(
            self.session.scalars(
                select(m.Tag)
                .where(
                    m.Tag.resources.any(m.Resource.resource_id == resource_id),
                    group_visibility(self.session, m.Tag.group_id),
                )
                .order_by(m.Tag.tag_id)
            )
        )

    @authorize(Action.UPDATE, target=ResourceTarget("resource_id"))
    def set_resource_tags(
        self,
        resource_id: int,
        resource_type: str,
        tag_ids: Iterable[int],
        *,
        append: bool = False,
    ) -> list[m.Tag]:
        """Replace or append visible tags after authorizing the resource update."""
        resource = self.get_resource(resource_id, resource_type)
        tags = [self.get_one(tag_id) for tag_id in dict.fromkeys(tag_ids)]
        if append:
            existing = {tag.tag_id for tag in resource.tags}
            resource.tags.extend(tag for tag in tags if tag.tag_id not in existing)
        else:
            resource.tags = tags
        return list(resource.tags)

    @authorize(Action.UPDATE, target=ResourceTarget("resource_id"))
    def remove_resource_tags(
        self, resource_id: int, resource_type: str, tag_id: int | None = None
    ) -> list[int]:
        """Remove one or all tag links and return the removed tag IDs."""
        resource = self.get_resource(resource_id, resource_type)
        removed = [
            tag.tag_id
            for tag in resource.tags
            if tag_id is None or tag.tag_id == tag_id
        ]
        if tag_id is not None and not removed:
            raise EntityDoesNotExistError(
                EntityType.TAG, resource_id=resource_id, tag_id=tag_id
            )
        resource.tags = [tag for tag in resource.tags if tag.tag_id not in removed]
        return removed


validate_authorization_declarations(TagRepository)
