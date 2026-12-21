"""Authorized historical snapshot reads."""

from collections.abc import Callable
from typing import Any, TypeVar

from sqlalchemy import func, select

from dioptra.restapi.authorization.decorators import (
    ResourceTarget,
    authorize,
    validate_authorization_declarations,
)
from dioptra.restapi.authorization.policy import Action
from dioptra.restapi.db import models as m
from dioptra.restapi.db.repository import utils
from dioptra.restapi.errors import EntityDoesNotExistError
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.shared.search_parser import construct_sql_query_filters

Snapshot = TypeVar("Snapshot", bound=m.ResourceSnapshot)


class SnapshotRepository:
    def __init__(self, session: utils.CompatibleSession[utils.S]) -> None:
        self.session = session

    def _resource(
        self, resource_id: int, resource_type: EntityType, error_if_not_found: bool
    ) -> m.Resource | None:
        resource = self.session.scalar(
            select(m.Resource).where(
                m.Resource.resource_id == resource_id,
                m.Resource.resource_type == resource_type.db_table_name,
            )
        )
        if resource is None and error_if_not_found:
            raise EntityDoesNotExistError(resource_type, resource_id=resource_id)
        return resource

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_by_filters_paged(
        self,
        resource_id: int,
        model: type[Snapshot],
        resource_type: EntityType,
        searchable_fields: dict[str, Callable[..., Any]],
        search_string: str,
        page_start: int,
        page_length: int,
        error_if_not_found: bool = False,
    ) -> tuple[list[Snapshot], int] | None:
        """Page an authorized resource's history, including deleted resources.

        A missing or mismatched resource returns None unless error_if_not_found
        requests an exception. Authorization failures always raise.
        """
        if self._resource(resource_id, resource_type, error_if_not_found) is None:
            return None
        filters = [model.resource_id == resource_id]
        if search_string:
            filters.append(
                construct_sql_query_filters(search_string, searchable_fields)
            )
        count = self.session.scalar(
            select(func.count(model.resource_id)).where(*filters)
        )
        stmt = (
            select(model)
            .where(*filters)
            .order_by(model.created_on)
            .offset(page_start)
            .limit(page_length)
        )
        return list(self.session.scalars(stmt).unique()), count

    @authorize(Action.READ, target=ResourceTarget("resource_id"))
    def get_one(
        self,
        resource_id: int,
        snapshot_id: int,
        model: type[Snapshot],
        resource_type: EntityType,
        error_if_not_found: bool = False,
    ) -> Snapshot | None:
        """Read a snapshot of the authorized resource, including its history.

        Missing resources or snapshots return None unless error_if_not_found
        requests an exception. The snapshot must belong to resource_id.
        """
        if self._resource(resource_id, resource_type, error_if_not_found) is None:
            return None
        snapshot = self.session.scalar(
            select(model).where(
                model.resource_id == resource_id,
                model.resource_snapshot_id == snapshot_id,
            )
        )
        if snapshot is None and error_if_not_found:
            raise EntityDoesNotExistError(resource_type, snapshot_id=snapshot_id)
        return snapshot


validate_authorization_declarations(SnapshotRepository)
