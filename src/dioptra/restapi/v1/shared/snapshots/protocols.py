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
"""Service contracts used by the generated snapshot endpoints."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol


class SnapshotListServiceProtocol(Protocol):
    """History reads that return complete inputs for resource builders."""

    def get(
        self,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs: Any,
    ) -> tuple[Sequence[Mapping[str, Any]], int]: ...


class SnapshotDetailServiceProtocol(Protocol):
    """Snapshot detail reads that return complete inputs for resource builders."""

    def get(
        self, resource_id: int, snapshot_id: int, **kwargs: Any
    ) -> Mapping[str, Any]: ...


class NestedSnapshotListServiceProtocol(Protocol):
    """History reads scoped to an explicit parent resource."""

    def get(
        self,
        parent_resource_id: int,
        resource_id: int,
        search_string: str,
        page_index: int,
        page_length: int,
        **kwargs: Any,
    ) -> tuple[Sequence[Mapping[str, Any]], int]: ...


class NestedSnapshotDetailServiceProtocol(Protocol):
    """Snapshot detail reads scoped to an explicit parent resource."""

    def get(
        self,
        parent_resource_id: int,
        resource_id: int,
        snapshot_id: int,
        **kwargs: Any,
    ) -> Mapping[str, Any]: ...
