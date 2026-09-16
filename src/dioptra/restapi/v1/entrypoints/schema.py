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
"""The schemas for serializing/deserializing Entrypoint resources."""

from typing import Any

from flask import has_request_context, request
from marshmallow import Schema, fields, pre_load, validate, validates
from marshmallow.exceptions import ValidationError

from dioptra.restapi.errors import InputParameterNotUniqueError
from dioptra.restapi.utils import find_non_unique
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.plugins.schema import (
    ALLOWED_PLUGIN_TASK_PARAMETER_REGEX,
    PluginSnapshotRefSchema,
    PluginTaskContainerSchema,
    PluginTaskParameterSchema,
)
from dioptra.restapi.v1.queues.schema import QueueRefSchema
from dioptra.restapi.v1.schemas import (
    BasePageSchema,
    GroupIdQueryParametersSchema,
    PagingQueryParametersSchema,
    ResourceNameSchema,
    SearchQueryParametersSchema,
    ShowDeletedQueryParametersSchema,
    SortByGetQueryParametersSchema,
    generate_base_resource_ref_schema,
    generate_base_resource_schema,
)
from dioptra.restapi.v1.shared.drafts.schema import generate_draft_response_schemas


class EntrypointPluginFileSchema(Schema):
    """The schema for the data stored in a Entrypoint PluginFile snapshot."""

    id = fields.Integer(
        attribute="id",
        metadata={"description": "ID for the PluginFile resource."},
    )
    filename = fields.String(
        attribute="filename",
        metadata={"description": "Filename of the PluginFile resource."},
    )
    snapshotId = fields.Integer(
        attribute="snapshot_id",
        metadata={"description": "Snapshot ID for the PluginFile resource."},
    )
    url = fields.Url(
        attribute="url",
        metadata={"description": "URL for accessing the full PluginFile snapshot."},
        relative=True,
    )
    tasks = fields.Nested(
        PluginTaskContainerSchema,
        attribute="tasks",
        metadata={"description": "Tasks associated with the PluginFile resource."},
        many=False,
    )


class EntrypointPluginSchema(Schema):
    """The schema for the data stored in a Entrypoint Plugin snapshot."""

    id = fields.Integer(
        attribute="id",
        metadata={"description": "ID for the Plugin resource."},
    )
    name = fields.String(
        attribute="name",
        metadata={"description": "Name of the Plugin resource."},
    )
    snapshotId = fields.Integer(
        attribute="snapshot_id",
        metadata={"description": "Snapshot ID for the Plugin resource."},
    )
    latestSnapshot = fields.Boolean(
        attribute="latest_snapshot",
        metadata={"description": "Whether or not the Plugin is the latest version."},
    )
    url = fields.Url(
        attribute="url",
        metadata={"description": "URL for accessing the full Plugin snapshot."},
        relative=True,
    )
    files = fields.Nested(
        EntrypointPluginFileSchema,
        attribute="files",
        many=True,
        metadata={"description": "List of parameters for the entrypoint."},
    )


class EntrypointParameterSchema(Schema):
    """The schema for the data stored in a Entrypoint parameter resource."""

    name = fields.String(
        attribute="name",
        metadata={"description": "Name of the Entrypoint parameter resource."},
        required=True,
    )
    defaultValue = fields.String(
        attribute="default_value",
        metadata={"description": "Default value of the Entrypoint parameter."},
        load_default=None,
    )
    parameterType = fields.String(
        attribute="parameter_type",
        metadata={"description": "Data type of the Entrypoint parameter."},
        required=True,
        validate=validate.OneOf(
            ["string", "float", "integer", "boolean", "list", "mapping"]
        ),
    )


class ArtifactOutputParameterSchema(PluginTaskParameterSchema):
    """The schema for the data stored in a ArtifactOutputParameterSchema"""


class EntrypointArtifactSchema(Schema):
    """The schema for the data stored in a Entrypoint artifact resource."""

    name = fields.String(
        attribute="name",
        metadata={"description": "Name of the Entrypoint artifact resource."},
        required=True,
        validate=validate.Regexp(
            ALLOWED_PLUGIN_TASK_PARAMETER_REGEX,
            error=(
                "'{input}' is not a compatible name for a Python function "
                "parameter. A Python function parameter must start with a letter or "
                "underscore, followed by letters, numbers, or underscores. In "
                "addition, '_' is not a valid Python function parameter."
            ),
        ),
    )
    outputParams = fields.Nested(
        ArtifactOutputParameterSchema,
        attribute="output_params",
        many=True,
        metadata={
            "description": "List of output ArtifactOutputParameters that the artifact is"
            "expected to produce."
        },
    )


EntrypointRefBaseSchema = generate_base_resource_ref_schema("Entrypoint")
EntrypointSnapshotRefBaseSchema = generate_base_resource_ref_schema(
    "Entrypoint", keep_snapshot_id=True
)


class EntrypointRefSchema(EntrypointRefBaseSchema):  # type: ignore
    """The reference schema for the data stored in a Entrypoint resource."""

    name = fields.String(
        attribute="name",
        metadata={"description": "Name of the Entrypoint resource."},
    )


class EntrypointSnapshotRefSchema(EntrypointSnapshotRefBaseSchema):  # type: ignore
    """The snapshot reference schema for the data stored in a Entrypoint resource."""

    name = fields.String(
        attribute="name",
        metadata={"description": "Name of the Entrypoint resource."},
    )


class EntrypointMutableFieldsSchema(ResourceNameSchema):
    """The fields schema for the mutable data in a Entrypoint resource."""

    resource_type = EntityType.ENTRY_POINT

    description = fields.String(
        attribute="description",
        metadata={"description": "Description of the Entrypoint resource."},
        load_default=None,
    )
    taskGraph = fields.String(
        attribute="task_graph",
        metadata={"description": "Task graph of the Entrypoint resource."},
        required=True,
    )
    artifactGraph = fields.String(
        attribute="artifact_graph",
        metadata={"description": "Artifact graph of the Entrypoint resource."},
    )
    parameters = fields.Nested(
        EntrypointParameterSchema,
        attribute="parameters",
        many=True,
        metadata={"description": "List of parameters for the entrypoint."},
        load_default=list,
    )
    artifactParameters = fields.Nested(
        EntrypointArtifactSchema,
        attribute="artifact_parameters",
        many=True,
        metadata={"description": "List of artifacts for the entrypoint."},
        load_default=list,
    )
    queueIds = fields.List(
        fields.Integer(),
        attribute="queue_ids",
        data_key="queues",
        metadata={"description": "The queue for the entrypoint."},
        load_only=True,
        load_default=list,
    )

    @validates("parameters")
    def validate_parameters(self, parameters: list[dict[str, Any]]):
        duplicates = find_non_unique("name", parameters)
        if len(duplicates) > 0:
            raise InputParameterNotUniqueError("Entrypoint", duplicates=duplicates)

    @validates("artifactParameters")
    def validate_artifact_parameters(self, parameters: list[dict[str, Any]]):
        duplicates = find_non_unique("name", parameters)
        if len(duplicates) > 0:
            raise InputParameterNotUniqueError(
                "Entrypoint Artifact", duplicates=duplicates
            )
        for parameter in parameters:
            duplicates = find_non_unique("name", parameter["output_params"])
            if len(duplicates) > 0:
                raise InputParameterNotUniqueError(
                    "Entrypoint Artifact Output",
                    artifact_name=parameter["name"],
                    duplicates=duplicates,
                )


class EntrypointUpdateSchema(EntrypointMutableFieldsSchema):
    """Complete content and exact plugin bindings for an entrypoint PUT."""

    pluginSnapshotIds = fields.List(
        fields.Integer(),
        attribute="plugin_snapshot_ids",
        required=True,
        metadata={
            "description": "Complete list of task-plugin resource snapshot IDs. "
            "Select each plugin's currently bound or latest snapshot; new "
            "associations require latest. Omitted plugins are removed; an empty "
            "list removes all task plugins, subject to graph validation."
        },
    )
    artifactPluginSnapshotIds = fields.List(
        fields.Integer(),
        attribute="artifact_plugin_snapshot_ids",
        required=True,
        metadata={
            "description": "Complete list of artifact-plugin resource snapshot IDs. "
            "Select each plugin's currently bound or latest snapshot; new "
            "associations require latest. Omitted plugins are removed; an empty "
            "list removes all artifact plugins, subject to graph validation."
        },
    )


class ValidateOnlySchema(Schema):
    validateOnly = fields.Bool(
        attribute="validate_only",
        data_key="validateOnly",
        load_default=False,
        metadata={
            "description": "If true, perform the same checks as saving, then roll back without committing changes. Return the entrypoint representation, omitting generated IDs and timestamps."
        },
    )


class EntrypointPluginMutableFieldsSchema(Schema):
    pluginIds = fields.List(
        fields.Integer(),
        attribute="plugin_ids",
        data_key="plugins",
        metadata={"description": "List of plugin files for the entrypoint."},
        load_only=True,
        load_default=list,
    )


class EntrypointArtifactPluginMutableFieldsSchema(Schema):
    artifactPluginIds = fields.List(
        fields.Integer(),
        attribute="artifact_plugin_ids",
        data_key="artifactPlugins",
        metadata={"description": "List of artifact_plugin files for the entrypoint."},
        load_only=True,
    )


EntrypointBaseSchema = generate_base_resource_schema("Entrypoint", snapshot=True)


class EntrypointSchema(
    EntrypointArtifactPluginMutableFieldsSchema,
    EntrypointPluginMutableFieldsSchema,
    EntrypointMutableFieldsSchema,
    EntrypointBaseSchema,  # type: ignore
):
    """The schema for the data stored in a Entrypoint resource."""

    plugins = fields.Nested(
        EntrypointPluginSchema,
        attribute="plugins",
        many=True,
        metadata={"description": "List of plugins for the entrypoint."},
        dump_only=True,
    )
    artifactPlugins = fields.Nested(
        EntrypointPluginSchema,
        attribute="artifact_plugins",
        many=True,
        metadata={"description": "List of artifact plugins for the entrypoint."},
        dump_only=True,
    )
    queues = fields.Nested(
        QueueRefSchema,
        attribute="queues",
        many=True,
        metadata={"description": "The queue for the entrypoint."},
        dump_only=True,
    )


EntrypointDraftResponseSchema, EntrypointDraftPageSchema = (
    generate_draft_response_schemas(
        EntrypointSchema,
        payload_fields=(
            "name",
            "description",
            "group",
            "taskGraph",
            "artifactGraph",
            "parameters",
            "artifactParameters",
            "queues",
            "plugins",
            "artifactPlugins",
        ),
    )
)


class EntrypointDraftSchema(
    EntrypointArtifactPluginMutableFieldsSchema,
    EntrypointPluginMutableFieldsSchema,
    EntrypointMutableFieldsSchema,
    EntrypointBaseSchema,  # type: ignore
):
    """The schema for the data stored in a Entrypoint resource."""

    pluginIds = fields.List(
        fields.Integer(),
        attribute="plugin_ids",
        data_key="plugins",
        metadata={"description": "List of plugin files for the entrypoint."},
    )

    artifactPluginIds = fields.List(
        fields.Integer(),
        attribute="artifact_plugin_ids",
        data_key="artifactPlugins",
        metadata={"description": "List of artifact plugin files for the entrypoint."},
    )

    queueIds = fields.List(
        fields.Integer(),
        attribute="queue_ids",
        data_key="queues",
        metadata={"description": "The queue for the entrypoint."},
    )


class EntrypointPageSchema(BasePageSchema):
    """The paged schema for the data stored in a Entrypoint resource."""

    data = fields.Nested(
        EntrypointSchema,
        many=True,
        metadata={"description": "List of Entrypoint resources in the current page."},
    )


class EntrypointGetQueryParameters(
    PagingQueryParametersSchema,
    GroupIdQueryParametersSchema,
    SearchQueryParametersSchema,
    SortByGetQueryParametersSchema,
    ShowDeletedQueryParametersSchema,
):
    """The query parameters for the GET method of the /entrypoints endpoint."""


class DelimitedValues(fields.Field):
    def __init__(
        self,
        *,
        delimiter: str = ",",
        **additional_metadata,
    ) -> None:
        super().__init__(**additional_metadata)
        self.delimiter = delimiter

    def _deserialize(self, value, attr, data, **kwargs) -> list[str]:
        try:
            if value == "":
                return []
            return [s.strip() for s in value.split(self.delimiter) if s.strip()]
        except Exception as e:
            raise ValidationError(
                f"{attr} is not a delimited list {value}. List format should be value1{self.delimiter}value2{self.delimiter}value3."
            ) from e


class EntrypointLintIssueSchema(Schema):
    path = fields.String(required=True)
    message = fields.String(required=True)


class EntrypointLintResponseSchema(Schema):
    valid = fields.Boolean(required=True)
    issues = fields.List(fields.Nested(EntrypointLintIssueSchema), required=True)


class SwapChoiceRequestSchema(Schema):
    swaps = fields.Dict(
        keys=fields.String(),
        values=fields.String(),
        load_default=dict,
        attribute="swaps",
        data_key="swaps",
        metadata={
            "description": (
                "Swap choices encoded as deepObject query parameters: "
                "swaps[method]=attack%3Av2&swaps[secondary]=attack%2Cv3. "
                "Each swap key must occur exactly once. Omit for no selections."
            )
        },
    )

    @pre_load
    def parse_swap_choices(self, data, **kwargs):
        # flask_accepts flattens request.args before calling Schema.load().
        # Read the original MultiDict to detect duplicate selections.
        query = request.args if has_request_context() else data
        if "swaps" in query:
            raise ValidationError(
                {"swaps": ["Use swaps[name]=alias query parameters."]}
            )

        parsed = dict(data)
        choices = {}
        for key in query:
            if not key.startswith("swaps["):
                continue
            if not key.endswith("]") or not key[6:-1]:
                raise ValidationError({"swaps": [f"Invalid swap parameter: {key}"]})
            values = query.getlist(key) if hasattr(query, "getlist") else [query[key]]
            if len(values) != 1:
                raise ValidationError(
                    {"swaps": [f"Provide exactly one alias for {key}."]}
                )
            choices[key[6:-1]] = values[0]
            parsed.pop(key, None)
        parsed["swaps"] = choices
        return parsed


class EntrypointConfigRequestSchema(SwapChoiceRequestSchema):
    sections = DelimitedValues(
        attribute="sections",
        data_key="sections",
        metadata={"description": "A list of sections to include in the response."},
    )

    partial = fields.Bool(
        attribute="partial",
        data_key="partial",
        metadata={
            "description": "If true, allow partial rendering of the task graph from this endpoint."
        },
    )  #  type: ignore

    @validates("sections")
    def validate_sections(self, sections: list[str]) -> None:
        invalid_sections = (
            set(sections) - EntrypointConfigResponseSchema().fields.keys()
        )
        if invalid_sections:
            raise ValidationError(
                f"Invalid config sections: {sorted(invalid_sections)}."
            )


class DynamicGlobalParametersResponseSchema(Schema):
    globalParameters = fields.Nested(
        EntrypointParameterSchema,
        attribute="entrypoint_params",
        data_key="entrypointParams",
        many=True,
        metadata={
            "description": (
                "A list of global parameters used in the entrypoint task graph."
            )
        },
    )
    topologicalSort = fields.List(
        fields.String(),
        attribute="topological_sort",
        data_key="topologicalSort",
        metadata={
            "description": ("A list of task names topologically sorted by dependency.")
        },
    )
    activePlugins = fields.Nested(
        PluginSnapshotRefSchema,
        attribute="active_plugins",
        data_key="activePlugins",
        metadata={"description": ("A list of plugin objects used in the entrypoint.")},
        many=True,
    )


class SwapInfoSchema(Schema):
    """Schema representing a single swap option (SwapInfo)."""

    swapName = fields.String(
        attribute="swap_name",
        metadata={"description": "The name of the swap this definition belongs to."},
        required=True,
    )
    taskAlias = fields.String(
        attribute="task_alias",
        metadata={"description": "Alias for the task definition."},
        required=True,
    )
    taskName = fields.String(
        attribute="task_name",
        metadata={"description": "Name of the task that can be swapped in."},
        required=True,
    )
    entrypointKeywordArgs = fields.List(
        fields.String(),
        attribute="entrypoint_keyword_args",
        metadata={
            "description": "A list of the keyword arguments that need to be specified for this task."
        },
        required=True,
    )
    pluginFileResourceSnapshotId = fields.Integer(
        attribute="plugin_file_resource_snapshot_id",
        metadata={
            "description": "Resource snapshot ID of the plugin file containing the task."
        },
        required=True,
    )


class EntrypointConfigResponseSchema(Schema):
    types = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="types",
        allow_none=True,
        metadata={
            "description": "A dictionary of types defined for this experiment.",
        },
        load_default=dict,
    )
    parameters = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="parameters",
        allow_none=True,
        metadata={
            "description": "A dictionary of parameters defined for this experiment.",
        },
        load_default=dict,
    )
    tasks = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="tasks",
        allow_none=True,
        metadata={
            "description": "A dictionary of tasks defined for this experiment.",
        },
        load_default=dict,
    )
    graph = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="graph",
        allow_none=True,
        metadata={
            "description": (
                "The task graph using registered task names. Selected swaps retain "
                "their ?outputs interface and only the selected alias; unresolved "
                "partial swaps retain all aliases."
            ),
        },
        load_default=dict,
    )
    artifact_outputs = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="artifact_outputs",
        allow_none=True,
        metadata={
            "description": "A dictionary representing the artifact outputs for this experiment.",
        },
        load_default=dict,
    )
    artifact_inputs = fields.Dict(
        keys=fields.String(),
        values=fields.Raw(),
        attribute="artifact_inputs",
        allow_none=True,
        metadata={
            "description": "A dictionary representing the artifact inputs for this experiment.",
        },
        load_default=dict,
    )
