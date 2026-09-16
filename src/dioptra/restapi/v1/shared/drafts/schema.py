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
"""Common schemas for serializing/deserializing resources."""

from collections.abc import Sequence
from copy import deepcopy

from marshmallow import Schema, fields

from dioptra.restapi.v1.schemas import (
    BasePageSchema,
    DraftTypeQueryParametersSchema,
    GroupIdQueryParametersSchema,
    PagingQueryParametersSchema,
)


class DraftRefSchema(Schema):
    """The reference schema for the data stored in a Draft."""

    id = fields.Integer(
        attribute="id",
        metadata={"description": "ID for the Draft."},
        dump_only=True,
    )
    resourceType = fields.String(
        attribute="resource_type",
        metadata={"description": "The resource type of the Draft."},
    )
    url = fields.Url(
        attribute="url",
        metadata={"description": "URL for accessing the full Draft."},
        relative=True,
    )


class DraftSchema(Schema):
    """A base schema for a draft of a resource."""

    from dioptra.restapi.v1.groups.schema import GroupRefSchema
    from dioptra.restapi.v1.users.schema import UserRefSchema

    id = fields.Integer(
        attribute="id",
        metadata={"description": "ID of the Draft."},
        dump_only=True,
    )
    group = fields.Nested(
        GroupRefSchema,
        attribute="group",
        metadata={"description": "Group that owns the draft resource."},
        dump_only=True,
    )
    user = fields.Nested(
        UserRefSchema,
        attribute="user",
        metadata={"description": "User that created the draft resource."},
        dump_only=True,
    )
    payload = fields.Dict(
        attribute="payload",
        metadata={"description": "The contents of the draft resource."},
        dump_only=True,
    )
    createdOn = fields.DateTime(
        attribute="created_on",
        metadata={"description": "Timestamp when the draft resource was created."},
        dump_only=True,
    )
    lastModifiedOn = fields.DateTime(
        attribute="last_modified_on",
        metadata={
            "description": "Timestamp when the draft resource was last modified."
        },
        dump_only=True,
    )
    resourceType = fields.String(
        attribute="resource_type",
        metadata={"description": "The type of resource of this draft."},
        dump_only=True,
    )
    resource = fields.Integer(
        attribute="resource_id",
        metadata={"description": "ID of the resource this draft modifies."},
        dump_only=True,
    )
    resourceSnapshot = fields.Integer(
        attribute="resource_snapshot_id",
        metadata={"description": "ID of the resource snapshot this draft modifies."},
        dump_only=True,
        allow_none=True,
    )
    metadata = fields.Dict(
        attribute="metadata",
        metadata={"description": "Additional metadata about the draft"},
        dump_only=True,
    )


def generate_draft_response_schemas(
    resource_schema: type[Schema],
    *,
    payload_fields: Sequence[str],
) -> tuple[type[Schema], type[Schema]]:
    """Reuse selected resource response fields as a form-ready draft payload.

    Field names are schema field names, not external data keys. Selecting an unknown
    or load-only field is a configuration error. Copies preserve the resource's
    response representation without changing its field definitions.
    """
    name = resource_schema.__name__.removesuffix("Schema")
    resource_fields = resource_schema().fields
    selected_fields = {}
    for field_name in payload_fields:
        if field_name not in resource_fields:
            raise ValueError(
                f"Unknown field {field_name!r} in {resource_schema.__name__}"
            )
        field = resource_fields[field_name]
        if field.load_only:
            raise ValueError(
                f"Load-only field {field_name!r} cannot be used in a draft response"
            )
        selected_fields[field_name] = deepcopy(field)
    payload_schema = Schema.from_dict(selected_fields, name=f"{name}DraftPayloadSchema")
    response_schema = type(
        f"{name}DraftResponseSchema",
        (DraftSchema,),
        {"payload": fields.Nested(payload_schema, dump_only=True)},
    )
    page_schema = type(
        f"{name}DraftPageSchema",
        (BasePageSchema,),
        {"data": fields.Nested(response_schema, many=True)},
    )
    return response_schema, page_schema


class ModifyDraftBaseSchema(Schema):
    resourceSnapshot = fields.Integer(
        attribute="resource_snapshot_id",
        metadata={"description": "ID of the resource snapshot this draft modifies."},
    )


class DraftPageSchema(BasePageSchema):
    """The paged schema for the data stored in a Draft."""

    data = fields.Nested(
        DraftSchema,
        many=True,
        metadata={"description": "List of Drafts in the current page."},
    )


class DraftGetQueryParameters(
    PagingQueryParametersSchema,
    GroupIdQueryParametersSchema,
    DraftTypeQueryParametersSchema,
):
    """The query parameters for the GET method of the /<resource>/drafts endpoint."""
