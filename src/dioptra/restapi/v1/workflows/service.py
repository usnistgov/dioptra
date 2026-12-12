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
"""The server-side functions that perform workflows endpoint operations."""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any, Final, cast

import jsonschema
import structlog
import tomli as toml
import yaml
from flask_login import current_user
from injector import inject
from sqlalchemy import select
from structlog.stdlib import BoundLogger
from werkzeug.datastructures import FileStorage

from dioptra.restapi.db import db, models
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.errors import (
    DioptraError,
    DioptraServerError,
    DraftResourceModificationsCommitError,
    EntityDoesNotExistError,
    GitError,
    ImportFailedError,
    UnexpectedImportError,
)
from dioptra.restapi.utils import read_json_file, validate_resource_name
from dioptra.restapi.v1.entity_types import EntityType
from dioptra.restapi.v1.entrypoints.service import (
    EntrypointIdService,
    EntrypointNameService,
    EntrypointService,
)
from dioptra.restapi.v1.plugin_parameter_types.service import (
    BuiltinPluginParameterTypeService,
    PluginParameterTypeIdService,
    PluginParameterTypeNameService,
    PluginParameterTypeService,
)
from dioptra.restapi.v1.plugins.schema import ALLOWED_PLUGIN_FILENAME_REGEX
from dioptra.restapi.v1.plugins.service import (
    PluginIdFileIdService,
    PluginIdFileService,
    PluginIdService,
    PluginNameService,
    PluginService,
)
from dioptra.restapi.v1.shared import views
from dioptra.restapi.v1.shared.io_file_service import (
    CHUNK_SIZE,
    MAX_ARCHIVE_BYTES,
    MAX_ENTRIES,
    MAX_TOTAL_BYTES,
    IOFileService,
)
from dioptra.restapi.v1.shared.resource_service import (
    ResourceIdService,
    ResourceService,
)
from dioptra.restapi.v1.shared.signature_analysis import (
    _type_definitions_match,
    get_plugin_signatures,
)
from dioptra.restapi.v1.utils import PluginParameterTypeDict, PluginWithFilesDict

from .lib.download_repository_archive import download_repository_archive
from .schema import (
    ResourceImportResolveNameConflictsStrategy,
    ResourceImportSourceTypes,
)

LOGGER: BoundLogger = structlog.stdlib.get_logger()

DIOPTRA_RESOURCES_SCHEMA: Final[dict] = read_json_file(
    "dioptra.restapi.v1.workflows", "dioptra-resources.schema.json"
)

VALID_ENTRYPOINT_PARAM_TYPES: Final[set[str]] = {
    "string",
    "float",
    "integer",
    "boolean",
    "list",
    "mapping",
}


class SignatureAnalysisService(object):
    """The service methods for performing signature analysis on a file."""

    @inject
    def __init__(
        self, plugin_parameter_type_service: PluginParameterTypeService
    ) -> None:
        """Initialize signature analysis with the parameter type lookup service."""
        self._plugin_parameter_type_service = plugin_parameter_type_service

    def post(self, python_code: str, **kwargs) -> dict[str, list[dict[str, Any]]]:
        """Perform signature analysis on a file.

        Args:
            python_code: The contents of the file.

        Returns:
            A dictionary containing the signature analysis.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug(
            "Performing signature analysis",
            python_source=python_code,
        )
        endpoint_analyses = [
            _create_endpoint_analysis_dict(
                signature, self._plugin_parameter_type_service, log=log
            )
            for signature in get_plugin_signatures(python_source=python_code)
        ]
        return {"tasks": endpoint_analyses}


def _create_endpoint_analysis_dict(
    signature: dict[str, Any],
    plugin_parameter_type_service: PluginParameterTypeService,
    **kwargs,
) -> dict[str, Any]:
    """Create an endpoint analysis dictionary from a signature analysis.
    Args:
        signature: The signature analysis.
        plugin_parameter_type_service: The service used to retrieve matching types.
    Returns:
        The endpoint analysis dictionary.
    """
    analysis: dict[str, Any] = {"name": signature["name"]}
    for direction in ("inputs", "outputs"):
        params = []
        for parameter in signature[direction]:
            param = parameter.copy()
            param["suggestion"] = _suggested_type_lookup(
                parameter["suggestion"], plugin_parameter_type_service, **kwargs
            )
            params.append(param)
        analysis[direction] = params
    return analysis


def _suggested_type_lookup(
    suggested_type: dict[str, Any],
    plugin_parameter_type_service: PluginParameterTypeService,
    group_id: int | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Find existing types with exactly the inferred name and definition.

    Args:
        suggested_type: The parameter's inferred name, annotation, and definition.
        plugin_parameter_type_service: The service used to retrieve candidates.
        group_id: Restrict candidates to this group, or None for all groups.

    Returns:
        A suggestion with kind and name, plus a description when annotated.
        Matching suggestions also contain resource_ids; missing suggestions
        omit that field.
    """
    name = suggested_type["suggestion"]
    inferred_definition = suggested_type["type_definition"]
    suggestion: dict[str, Any] = {
        "kind": "missing",
        "name": name,
    }
    if suggested_type.get("type_annotation") is not None:
        suggestion["description"] = suggested_type["type_annotation"]
    if inferred_definition is None:
        return suggestion

    candidates, _ = plugin_parameter_type_service.get(
        group_id=group_id,
        search_string=f"name:{name}",
        page_index=0,
        page_length=0,
        sort_by_string="name",
        descending=False,
        show_deleted=False,
        **kwargs,
    )

    resource_ids = []
    for candidate in candidates:
        existing = candidate["plugin_task_parameter_type"]

        if existing.name != name:
            continue

        existing_definition = (
            existing.name if existing.structure is None else existing.structure
        )

        if _type_definitions_match(inferred_definition, existing_definition):
            resource_ids.append(existing.resource_id)

    if resource_ids:
        suggestion["kind"] = "proposed"
        suggestion["resource_ids"] = resource_ids

    return suggestion


class ResourceImportService(object):
    """Import resource definitions from a safely populated temporary directory."""

    @inject
    def __init__(
        self,
        plugin_service: PluginService,
        plugin_id_service: PluginIdService,
        plugin_name_service: PluginNameService,
        plugin_id_file_id_service: PluginIdFileIdService,
        plugin_id_file_service: PluginIdFileService,
        plugin_parameter_type_service: PluginParameterTypeService,
        plugin_parameter_type_id_service: PluginParameterTypeIdService,
        plugin_parameter_type_name_service: PluginParameterTypeNameService,
        builtin_plugin_parameter_type_service: BuiltinPluginParameterTypeService,
        entrypoint_service: EntrypointService,
        entrypoint_id_service: EntrypointIdService,
        entrypoint_name_service: EntrypointNameService,
        io_file_service: IOFileService,
    ) -> None:
        """Initialize the resource import service.

        All arguments are provided via dependency injection.

        Args:
            plugin_service: A PluginService object,
            plugin_name_service: A PluginNameService object.
            plugin_id_service: A PluginIdService object.
            plugin_id_file_id_service: PluginIdFileIdService,
            plugin_id_file_service: A PluginIdFileService object.
            plugin_parameter_type_service: A PluginParameterTypeService object.
            plugin_parameter_type_id_service: A PluginParameterTypeIdService object.
            plugin_parameter_type_name_service: A PluginParameterTypeNameService object.
            builtin_plugin_parameter_type_service: A BuiltinPluginParameterTypeService
                object.
            entrypoint_service: An EntrypointService object.
            entrypoint_id_service: An EntrypointIdService object.
            entrypoint_name_service: An EntrypointNameService object.
            io_file_service: An IOFileService object.
        """
        self._plugin_service = plugin_service
        self._plugin_id_service = plugin_id_service
        self._plugin_name_service = plugin_name_service
        self._plugin_id_file_id_service = plugin_id_file_id_service
        self._plugin_id_file_service = plugin_id_file_service
        self._plugin_parameter_type_service = plugin_parameter_type_service
        self._plugin_parameter_type_id_service = plugin_parameter_type_id_service
        self._plugin_parameter_type_name_service = plugin_parameter_type_name_service
        self._builtin_plugin_parameter_type_service = (
            builtin_plugin_parameter_type_service
        )
        self._entrypoint_service = entrypoint_service
        self._entrypoint_id_service = entrypoint_id_service
        self._entrypoint_name_service = entrypoint_name_service
        self._io_file_service = io_file_service

    def _resolve_resource_path(
        self, root: Path, name: str, *, base: Path | None = None
    ) -> Path:
        try:
            return self._io_file_service.resolve_import_path(root, name, base=base)
        except (ValueError, OSError, RuntimeError) as error:
            raise ImportFailedError(
                "Invalid import resource path", reason=str(error)
            ) from error

    def import_resources(
        self,
        group_id: int,
        source_type: str,
        git_url: str | None,
        archive_file: FileStorage | None,
        files: list[FileStorage] | None,
        config_path: str,
        conflict_strat: ResourceImportResolveNameConflictsStrategy,
        **kwargs,
    ) -> dict[str, Any]:
        """Import resources from a archive file or git repository

        Commit the entire import together. On failure, roll back all resource
        creations, updates, and overwrite deletions from this import.

        Args:
            group_id: The group to import resources into
            source_type: The source to import from (either "upload" or "git")
            git_url: The url to the git repository if source_type is "git"
            archive_file: The contents of the upload if source_type is "upload_archive"
            files: The contents of the upload if source_type is "upload_files"
            config_path: The path to the toml configuration file in the import source.
            conflict_strat: The strategy for resolving name conflicts.

        Returns:
            A message summarizing imported resources
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("Import resources", group_id=group_id)

        # The import owns the transaction: nested services must defer all commits,
        # including overwrite deletes, so a later failure restores the whole batch.
        try:
            with TemporaryDirectory() as tmp_dir:
                working_dir = Path(tmp_dir)

                if source_type == ResourceImportSourceTypes.UPLOAD_ARCHIVE:
                    hash: str = self._read_from_archive(archive_file, working_dir)
                elif source_type == ResourceImportSourceTypes.UPLOAD_FILES:
                    hash = self._read_from_files(files, working_dir)
                elif source_type == ResourceImportSourceTypes.GIT:
                    hash = self._read_from_git(git_url, working_dir)

                config_file = self._resolve_resource_path(working_dir, config_path)
                config = self._load_config_file(config_file)

                # Resource references are relative to the config, not process cwd.
                param_types = self._register_plugin_param_types(
                    group_id,
                    config.get("plugin_param_types", []),
                    conflict_strat,
                    log=log,
                )
                plugins = self._register_plugins(
                    group_id,
                    config.get("plugins", []),
                    param_types,
                    conflict_strat,
                    log=log,
                    import_root=working_dir,
                    config_dir=config_file.parent,
                )
                entrypoints = self._register_entrypoints(
                    group_id,
                    config.get("entrypoints", []),
                    plugins,
                    param_types,
                    conflict_strat,
                    log=log,
                    import_root=working_dir,
                    config_dir=config_file.parent,
                )

            result = {
                "message": "successfully imported",
                "hash": hash,
                "resources": {
                    "plugins": {
                        plugin.name: plugin.resource_id for plugin in plugins.values()
                    },
                    "plugin_param_types": {
                        param_type.name: param_type.resource_id
                        for param_type in param_types.values()
                    },
                    "entrypoints": {
                        entrypoint.name: entrypoint.resource_id
                        for entrypoint in entrypoints.values()
                    },
                },
            }
            db.session.commit()
        except Exception as error:
            try:
                db.session.rollback()
            except Exception as rollback_error:
                log.exception("Resource import rollback failed")
                raise UnexpectedImportError() from rollback_error

            if isinstance(error, DioptraError):
                raise

            log.exception("Unexpected resource import failure")
            raise UnexpectedImportError() from error

        return result

    def _read_from_archive(self, archive_file: FileStorage, destination: Path) -> str:
        """
        Reads resources from an archive file.

        Args:
            archive_file: A FileStorage object containing the uploaded archive.
            destination: The path to extract the archive to.

        Returns:
            The hash of the uploaded file.

        Raises:
            ImportFailedError: If the archive cannot be read and unpacked for any reason
        """

        hash = sha256()
        try:
            with TemporaryFile() as archive:
                size = 0
                while chunk := archive_file.stream.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > MAX_ARCHIVE_BYTES:
                        raise ValueError(
                            "Import archive exceeds the download/upload size limit."
                        )
                    archive.write(chunk)
                    hash.update(chunk)
                archive.seek(0)
                self._io_file_service.safe_extract_archive(
                    destination, archive_fileobj=archive, preserve_paths=True
                )
        except Exception as e:
            raise ImportFailedError(
                "Failed to read uploaded tarfile", reason=str(e)
            ) from e

        return hash.hexdigest()

    def _read_from_files(self, files: list[FileStorage], destination: Path) -> str:
        """
        Reads resources from a multi-file upload.

        Args:
            files: A list of FileStorage objects containing the uploaded files.
            destination: The path to save the files to.

        Returns:
            The hash of the uploaded files.

        Raises:
            ImportFailedError: If the archive cannot be read and unpacked for any reason
        """

        hash = sha256()
        total_bytes = 0
        try:
            if len(files) > MAX_ENTRIES:
                raise ValueError("Import contains too many entries.")
            # Preserve content hashing order without resolving against process cwd.
            ordered = sorted(
                files,
                key=lambda file: self._io_file_service.relative_import_path(
                    file.filename or ""
                ),
            )
            for file in ordered:
                total_bytes += self._io_file_service.write_file(
                    destination,
                    file.filename or "",
                    file.stream,
                    remaining_bytes=MAX_TOTAL_BYTES - total_bytes,
                    on_chunk=hash.update,
                )
        except Exception as e:
            raise ImportFailedError(
                "Failed to read uploaded files", reason=str(e)
            ) from e
        return hash.hexdigest()

    def _read_from_git(self, git_url: str, destination: Path) -> str:
        """
        Downloads a public GitHub/GitLab repository snapshot over HTTPS.

        Args:
            git_url: A url to the git repository
            destination: The path to extract the repository snapshot into.

        Returns:
            The resolved commit ID of the imported snapshot.

        Raises:
            GitError: If the repository archive cannot be downloaded or extracted.
        """

        try:
            with TemporaryFile() as archive:
                commit = download_repository_archive(git_url, archive)
                self._io_file_service.safe_extract_archive(
                    destination,
                    archive_fileobj=archive,
                    preserve_paths=True,
                    strip_root=True,
                )
                return commit
        except Exception as e:
            raise GitError(f"Failed to download repository archive: {e}") from e

    def _load_config_file(self, config_path: Path) -> dict[str, Any]:
        """
        Loads and validates the dioptra toml config

        Args:
            config_path: The path to the config file

        Returns:
            A dictionary containing the configuration
        """

        try:
            with open(config_path, "rb") as f:
                config = toml.load(f)
        except toml.TOMLDecodeError as e:
            raise ImportFailedError(
                f"Failed to load resource import config from {config_path}.",
                reason=f"Could not decode config: {e}",
            ) from e
        except FileNotFoundError as e:
            raise ImportFailedError(
                f"Failed to load resource import config from {config_path}.",
                reason="File not found.",
            ) from e
        except Exception as e:
            raise ImportFailedError(
                f"Failed to load resource import config from {config_path}."
            ) from e

        try:
            jsonschema.validate(config, DIOPTRA_RESOURCES_SCHEMA)
        except jsonschema.ValidationError as e:
            raise ImportFailedError(
                f"Failed to validate config file from {config_path}.",
                reason=str(e),
            ) from e

        return config

    def _register_plugin_param_types(
        self,
        group_id: int,
        param_types_config: list[dict[str, Any]],
        conflict_strat: ResourceImportResolveNameConflictsStrategy,
        log: BoundLogger,
    ) -> dict[str, models.PluginTaskParameterType]:
        """
        Registers a list of PluginParameterTypes.

        Args:
            group_id: The identifier of the group that will manage imported resources
            param_types_config: A list of dictionaries describing a plugin param types
            conflict_strat: The strategy for resolving name conflicts.

        Returns:
            A dictionary mapping newly registered PluginParameterType names to the ORM
            object
        """

        param_types = {}
        for param_type in param_types_config:
            validate_resource_name(
                param_type["name"], EntityType.PLUGIN_TASK_PARAMETER_TYPE
            )
            if conflict_strat == ResourceImportResolveNameConflictsStrategy.FAIL:
                param_type_dict = self._plugin_parameter_type_service.create(
                    name=param_type["name"],
                    description=param_type.get("description", None),
                    structure=param_type.get("structure", None),
                    group_id=group_id,
                    commit=False,
                    log=log,
                )
            elif conflict_strat == ResourceImportResolveNameConflictsStrategy.UPDATE:
                existing = self._plugin_parameter_type_name_service.get(
                    param_type["name"], group_id=group_id, log=log
                )
                if existing:
                    param_type_dict = cast(
                        PluginParameterTypeDict,
                        self._plugin_parameter_type_id_service.modify(
                            plugin_parameter_type_id=existing.resource_id,
                            name=param_type["name"],
                            description=param_type.get("description", None),
                            structure=param_type.get("structure", None),
                            group_id=group_id,
                            error_if_not_found=True,
                            commit=False,
                            log=log,
                        ),
                    )
                else:
                    param_type_dict = self._plugin_parameter_type_service.create(
                        name=param_type["name"],
                        description=param_type.get("description", None),
                        structure=param_type.get("structure", None),
                        group_id=group_id,
                        commit=False,
                        log=log,
                    )
            elif conflict_strat == ResourceImportResolveNameConflictsStrategy.OVERWRITE:
                existing = self._plugin_parameter_type_name_service.get(
                    param_type["name"], group_id=group_id, log=log
                )
                if existing:
                    self._plugin_parameter_type_id_service.delete(
                        plugin_parameter_type_id=existing.resource_id,
                        commit=False,
                        log=log,
                    )
                    # Make the name available without committing the deletion.
                    db.session.flush()
                param_type_dict = self._plugin_parameter_type_service.create(
                    name=param_type["name"],
                    description=param_type.get("description", None),
                    structure=param_type.get("structure", None),
                    group_id=group_id,
                    commit=False,
                    log=log,
                )

            param_types[param_type["name"]] = param_type_dict[
                "plugin_task_parameter_type"
            ]

        db.session.flush()

        return param_types

    def _register_plugins(
        self,
        group_id: int,
        plugins_config: list[dict[str, Any]],
        param_types: dict[str, models.PluginTaskParameterType],
        conflict_strat: ResourceImportResolveNameConflictsStrategy,
        log: BoundLogger,
        *,
        import_root: Path,
        config_dir: Path,
    ) -> dict[str, models.PluginTaskParameterType]:
        """
        Registers a list of Plugins and their PluginFiles.

        Args:
            group_id: The identifier of the group that will manage imported resources
            plugins_config: A list of dictionaries describing a plugin and its tasks
            param_types: A dictionary mapping param type name to the ORM object
            conflict_strat: The strategy for resolving name conflicts.
            import_root: The temporary directory containing the imported files.
            config_dir: The directory containing the import configuration.

        Returns:
            A dictionary mapping newly registered Plugin names to the ORM objects
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=plugins_config, named_object_type="plugin", key="path"
        )

        param_types = param_types.copy()
        builtin_param_types = self._builtin_plugin_parameter_type_service.get(
            group_id=group_id, error_if_not_found=False, log=log
        )
        param_types.update(
            {param_type.name: param_type for param_type in builtin_param_types}
        )

        plugins = {}
        for plugin in plugins_config:
            validate_resource_name(Path(plugin["path"]).stem, EntityType.PLUGIN)
            plugin_root = self._resolve_resource_path(
                import_root, plugin["path"], base=config_dir
            )
            if not plugin_root.is_dir():
                raise ImportFailedError(
                    "Plugin path must refer to an imported directory."
                )
            existing_files = {}
            if conflict_strat == ResourceImportResolveNameConflictsStrategy.FAIL:
                plugin_dict = self._plugin_service.create(
                    name=Path(plugin["path"]).stem,
                    description=plugin.get("description", None),
                    group_id=group_id,
                    commit=False,
                    log=log,
                )
            if conflict_strat == ResourceImportResolveNameConflictsStrategy.UPDATE:
                existing = self._plugin_name_service.get(
                    Path(plugin["path"]).stem, group_id=group_id
                )
                if existing:
                    plugin_dict = cast(
                        PluginWithFilesDict,
                        self._plugin_id_service.modify(
                            plugin_id=existing.resource_id,
                            name=Path(plugin["path"]).stem,
                            description=plugin.get("description", None),
                            group_id=group_id,
                            error_if_not_found=True,
                            commit=False,
                            log=log,
                        ),
                    )
                    latest_plugin_files_stmt = (
                        select(models.PluginFile)
                        .join(models.Resource)
                        .where(
                            models.PluginFile.plugin_id == existing.resource_id,
                            models.Resource.is_deleted == False,  # noqa: E712
                            models.Resource.latest_snapshot_id
                            == models.PluginFile.resource_snapshot_id,
                        )
                    )
                    existing_files = {
                        plugin_file.filename: plugin_file
                        for plugin_file in db.session.scalars(
                            latest_plugin_files_stmt
                        ).unique()
                    }
                else:
                    plugin_dict = self._plugin_service.create(
                        name=Path(plugin["path"]).stem,
                        description=plugin.get("description", None),
                        group_id=group_id,
                        commit=False,
                        log=log,
                    )
            elif conflict_strat == ResourceImportResolveNameConflictsStrategy.OVERWRITE:
                existing = self._plugin_name_service.get(
                    Path(plugin["path"]).stem, group_id=group_id
                )
                if existing:
                    self._plugin_id_service.delete(
                        plugin_id=existing.resource_id,
                        commit=False,
                        log=log,
                    )
                    db.session.flush()
                plugin_dict = self._plugin_service.create(
                    name=Path(plugin["path"]).stem,
                    description=plugin.get("description", None),
                    group_id=group_id,
                    commit=False,
                    log=log,
                )

            plugins[plugin_dict["plugin"].name] = plugin_dict["plugin"]

            db.session.flush()

            task_config = plugin.get("tasks", {})
            function_tasks = ResourceImportService._build_tasks(
                tasks_config=task_config.get("functions", []),
                param_types=param_types,
                is_function_task=True,
            )
            artifact_tasks = ResourceImportService._build_tasks(
                tasks_config=task_config.get("artifacts", []),
                param_types=param_types,
                is_function_task=False,
            )
            for plugin_file_path in plugin_root.rglob("[!.]*.py"):
                filename = plugin_file_path.relative_to(plugin_root).as_posix()
                if not ALLOWED_PLUGIN_FILENAME_REGEX.fullmatch(filename):
                    raise ImportFailedError(
                        f"Failed to read plugin file from {filename}",
                        reason="File is not a valid python filename.",
                    )

                try:
                    contents = self._resolve_resource_path(
                        import_root, filename, base=plugin_root
                    ).read_text()
                except FileNotFoundError as e:
                    raise ImportFailedError(
                        f"Failed to read plugin file from {plugin_file_path}",
                        reason="File not found.",
                    ) from e
                except Exception as e:
                    raise ImportFailedError(
                        f"Failed to read plugin file from {plugin_file_path}",
                        reason=str(e),
                    ) from e

                self._register_plugin_file(
                    plugin_dict["plugin"].resource_id,
                    filename,
                    contents,
                    function_tasks[filename],
                    artifact_tasks[filename],
                    conflict_strat,
                    existing_files,
                    log,
                )

        db.session.flush()

        return plugins

    def _register_plugin_file(
        self,
        plugin_id: int,
        filename: str,
        contents: str,
        function_tasks: list,
        artifact_tasks: list,
        conflict_strat,
        existing_plugin_files,
        log: BoundLogger,
    ):
        """Registers a PluginFile according to the spcified conflict strategy.

        Args:
            plugin_id: The identifier of the Plugin this file belongs to
            filename: The python filename
            contents: The contents of the python file
            function_tasks: The function task definitions from the toml config file.
            function_tasks: The artifact task definitions from the toml config file.
            conflict_strat: The strategy for resolving name conflicts

        Returns:
            The registered PluginFile ORM object
        """
        if (
            conflict_strat == ResourceImportResolveNameConflictsStrategy.FAIL
            or conflict_strat == ResourceImportResolveNameConflictsStrategy.OVERWRITE
        ):
            return self._plugin_id_file_service.create(
                plugin_id=plugin_id,
                filename=filename,
                contents=contents,
                description=None,
                function_tasks=function_tasks,
                artifact_tasks=artifact_tasks,
                commit=False,
                log=log,
            )
        elif conflict_strat == ResourceImportResolveNameConflictsStrategy.UPDATE:
            existing = existing_plugin_files.get(filename, None)
            if existing:
                return self._plugin_id_file_id_service.modify(
                    plugin_id=plugin_id,
                    plugin_file_id=existing.resource_id,
                    filename=filename,
                    contents=contents,
                    description=existing.description,
                    function_tasks=function_tasks,
                    artifact_tasks=artifact_tasks,
                    commit=False,
                    log=log,
                )
            else:
                return self._plugin_id_file_service.create(
                    plugin_id=plugin_id,
                    filename=filename,
                    contents=contents,
                    description=None,
                    function_tasks=function_tasks,
                    artifact_tasks=artifact_tasks,
                    commit=False,
                    log=log,
                )

    def _register_entrypoints(  # noqa: C901
        self,
        group_id: int,
        entrypoints_config: list[dict[str, Any]],
        plugins,
        param_types,
        conflict_strat: ResourceImportResolveNameConflictsStrategy,
        log: BoundLogger,
        *,
        import_root: Path,
        config_dir: Path,
    ) -> dict[str, models.EntryPoint]:
        """
        Registers a list of Entrypoints

        Args:
            group_id: The identifier of the group that will manage imported resources
            entrypoints_config: A list of dictionaries describing entrypoints
            plugins: A dictionary mapping Plugin names to the ORM objects
            param_types: A dictionary mapping param type name to the ORM object
            conflict_strat: The strategy for resolving name conflicts.

        Returns:
            A dictionary mapping newly registered Entrypoint names to ORM object
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=entrypoints_config, named_object_type="entrypoint"
        )

        param_types = param_types.copy()
        builtin_param_types = self._builtin_plugin_parameter_type_service.get(
            group_id=group_id, error_if_not_found=False, log=log
        )
        param_types.update(
            {param_type.name: param_type for param_type in builtin_param_types}
        )

        entrypoints = {}

        for entrypoint in entrypoints_config:
            validate_resource_name(
                entrypoint.get("name", Path(entrypoint["path"]).stem),
                EntityType.ENTRY_POINT,
            )
            try:
                entrypoint_path = self._resolve_resource_path(
                    import_root, entrypoint["path"], base=config_dir
                )
                contents = yaml.safe_load(entrypoint_path.read_text())
                task_graph = contents.get("graph", "")
                task_graph = (
                    yaml.dump(task_graph, sort_keys=False, default_flow_style=False)
                    if task_graph
                    else ""
                )
                artifact_graph = contents.get("artifacts", "")
                artifact_graph = (
                    yaml.dump(artifact_graph, sort_keys=False, default_flow_style=False)
                    if artifact_graph
                    else ""
                )
            except FileNotFoundError as e:
                raise ImportFailedError(
                    f"Failed to read entrypoint file from {entrypoint['path']}",
                    reason="File not found.",
                ) from e
            except Exception as e:
                raise ImportFailedError(
                    f"Failed to read entrypoint file from {entrypoint['path']}",
                    reason=str(e),
                ) from e

            params = ResourceImportService._build_entrypoint_params_list(
                entrypoint.get("params", [])
            )

            artifact_params = ResourceImportService._build_artifacts_params_list(
                entrypoint.get("artifact_params", []), param_types
            )

            errors = []
            plugin_ids = []
            for plugin in entrypoint.get("plugins", []):
                if plugin in plugins:
                    plugin_ids.append(plugins[plugin].resource_id)
                else:
                    errors.append(plugin)
            if len(errors) > 0:
                raise ImportFailedError(
                    f"Plugins {errors} used but not declared.",
                    reason="Plugin used but undeclared.",
                )

            errors = []
            artifact_plugin_ids = []
            for plugin in entrypoint.get("artifact_plugins", []):
                if plugin in plugins:
                    artifact_plugin_ids.append(plugins[plugin].resource_id)
                else:
                    errors.append(plugin)
            if len(errors) > 0:
                raise ImportFailedError(
                    f"Artifact plugins {errors} used but not declared.",
                    reason="Artifact plugin used but undeclared.",
                )

            if conflict_strat == ResourceImportResolveNameConflictsStrategy.FAIL:
                entrypoint_dict = self._entrypoint_service.create(
                    name=entrypoint.get("name", Path(entrypoint["path"]).stem),
                    description=entrypoint.get("description", None),
                    task_graph=task_graph,
                    artifact_graph=artifact_graph,
                    parameters=params,
                    artifact_parameters=artifact_params,
                    plugin_ids=plugin_ids,
                    artifact_plugin_ids=artifact_plugin_ids,
                    queue_ids=[],
                    group_id=group_id,
                    commit=False,
                    on_save=True,
                    log=log,
                )
            elif conflict_strat == ResourceImportResolveNameConflictsStrategy.OVERWRITE:
                existing = self._entrypoint_name_service.get(
                    entrypoint["name"], group_id=group_id, log=log
                )
                if existing:
                    self._entrypoint_id_service.delete(
                        entrypoint_id=existing.resource_id,
                        commit=False,
                        log=log,
                    )
                    db.session.flush()
                entrypoint_dict = self._entrypoint_service.create(
                    name=entrypoint.get("name", Path(entrypoint["path"]).stem),
                    description=entrypoint.get("description", None),
                    task_graph=task_graph,
                    artifact_graph=artifact_graph,
                    parameters=params,
                    artifact_parameters=artifact_params,
                    plugin_ids=plugin_ids,
                    artifact_plugin_ids=artifact_plugin_ids,
                    queue_ids=[],
                    group_id=group_id,
                    commit=False,
                    on_save=True,
                    log=log,
                )
            elif conflict_strat == ResourceImportResolveNameConflictsStrategy.UPDATE:
                existing = self._entrypoint_name_service.get(
                    entrypoint["name"], group_id=group_id, log=log
                )
                if existing:
                    queue_ids = [
                        r.resource_id
                        for r in existing.resource.children
                        if r.resource_type == "queue"
                    ]
                    entrypoint_dict = self._entrypoint_id_service.modify(
                        entrypoint_id=existing.resource_id,
                        name=entrypoint.get("name", Path(entrypoint["path"]).stem),
                        description=entrypoint.get("description", None),
                        task_graph=task_graph,
                        artifact_graph=artifact_graph,
                        parameters=params,
                        artifact_parameters=artifact_params,
                        plugin_ids=plugin_ids,
                        artifact_plugin_ids=artifact_plugin_ids,
                        queue_ids=queue_ids,
                        group_id=group_id,
                        commit=False,
                        on_save=True,
                        log=log,
                    )
                else:
                    entrypoint_dict = self._entrypoint_service.create(
                        name=entrypoint.get("name", Path(entrypoint["path"]).stem),
                        description=entrypoint.get("description", None),
                        task_graph=task_graph,
                        artifact_graph=artifact_graph,
                        parameters=params,
                        artifact_parameters=artifact_params,
                        plugin_ids=plugin_ids,
                        artifact_plugin_ids=artifact_plugin_ids,
                        queue_ids=[],
                        group_id=group_id,
                        commit=False,
                        on_save=True,
                        log=log,
                    )

            entrypoints[entrypoint_dict["entry_point"].name] = entrypoint_dict[
                "entry_point"
            ]

        db.session.flush()

        return entrypoints

    @staticmethod
    def _build_tasks(
        tasks_config: list[dict[str, Any]],
        param_types: dict[str, models.PluginTaskParameterType],
        is_function_task: bool,
    ) -> dict[str, list]:
        """
        Builds dictionaries describing plugin tasks from a configuration file

        Args:
            tasks_config: A list of dictionaries describing plugin tasks
            param_types: A dictionary mapping param type name to the ORM object
            is_function_task: True if the task is a function task, false otherwise

        Returns:
            A dictionary mapping PluginFile name to a list of tasks
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=tasks_config, named_object_type="plugin task"
        )

        tasks = defaultdict(list)

        for task in tasks_config:
            entry = {
                "name": task["name"],
                "description": task.get("description", None),
                "output_params": ResourceImportService._build_params_list(
                    task["output_params"], param_types, include_required=False
                ),
            }
            if is_function_task:
                entry["input_params"] = ResourceImportService._build_params_list(
                    task["input_params"], param_types, include_required=True
                )
            tasks[task["filename"]].append(entry)
        return tasks

    @staticmethod
    def _build_entrypoint_params_list(
        entrypoint_params: list[dict[str, Any]],
    ):
        """
        Verifies the param types are valid and and constructs a list of dictionaries in
        the structure expected by the Entrypoint ORM object.

        Args:
            params: A list of dictionaries describing task parameters

        Raises:
            ImportFailedError: If a parameter type is not valid
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=entrypoint_params, named_object_type="entrypoint parameter"
        )

        for param in entrypoint_params:
            if param["type"] not in VALID_ENTRYPOINT_PARAM_TYPES:
                raise ImportFailedError(
                    "Invalid entrypoint parameter type provided.",
                    reason=f"Found '{param['type']}' but must be one of "
                    f"{VALID_ENTRYPOINT_PARAM_TYPES}.",
                )

        return [
            {
                "name": param["name"],
                "parameter_type": param["type"],
                "default_value": param.get("default_value", None),
            }
            for param in entrypoint_params
        ]

    @staticmethod
    def _build_params_list(
        params: list[dict[str, Any]],
        param_types: dict[str, models.PluginTaskParameterType],
        include_required: bool = False,
    ):
        """
        Looks up the plugin parameter types specified in the config and constructs a
        list of dictionaries in the structure expected by the Entrypoint ORM object.

        Args:
            params: A list of dictionaries describing task parameters
            param_types: A dictionary mapping param type name to the ORM object
            include_required: Whether to include the 'required' field

        Raises:
            ImportFailedError: If a plugin parameter type cannot be found
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=params, named_object_type="plugin parameter"
        )

        try:
            return [
                {
                    "name": param["name"],
                    "parameter_type_id": param_types[param["type"]].resource_id,
                    **(
                        {"required": param.get("required", False)}
                        if include_required
                        else {}
                    ),
                }
                for param in params
            ]
        except KeyError as e:
            raise ImportFailedError(
                "Plugin parameter type specified in task parameters not found.",
                reason=f"Parameter type named {e} not does not exist and "
                "is not defined in provided toml config.",
            ) from e

    @staticmethod
    def _build_artifacts_params_list(
        artifact_params: list[dict[str, Any]],
        param_types: dict[str, models.PluginTaskParameterType],
    ):
        """
        Looks up the plugin parameter types specified in the config and constructs a
        list of dictionaries in the structure expected by the Entrypoint ORM object.

        Args:
            artifact_params: A list of dictionaries describing artifact parameters
            param_types: A dictionary mapping param type name to the ORM object

        Raises:
            ImportFailedError: If a plugin parameter type cannot be found
        """
        ResourceImportService._check_for_duplicate_names(
            named_objects=artifact_params, named_object_type="artifact parameter"
        )

        for artifact in artifact_params:
            ResourceImportService._check_for_duplicate_names(
                named_objects=artifact["output_params"],
                named_object_type="artifact output parameter",
            )

        try:
            return [
                {
                    "name": artifact["name"],
                    "output_params": [
                        {
                            "name": param["name"],
                            "parameter_type_id": param_types[param["type"]].resource_id,
                        }
                        for param in artifact["output_params"]
                    ],
                }
                for artifact in artifact_params
            ]
        except KeyError as e:
            raise ImportFailedError(
                "Plugin parameter type specified in artifact parameters not found.",
                reason=f"Parameter type named {e} not does not exist and "
                "is not defined in provided toml config.",
            ) from e

    @staticmethod
    def _check_for_duplicate_names(
        named_objects: list[dict[str, Any]],
        named_object_type: str,
        key: str = "name",
    ):
        encountered_names = set()
        duplicates = set()
        for named_object in named_objects:
            if named_object[key] not in encountered_names:
                encountered_names.add(named_object[key])
            else:
                duplicates.add(named_object[key])
        if len(duplicates) > 0:
            raise ImportFailedError(
                f"Failed to import {named_object_type}(s) {list(duplicates)}.",
                reason="Duplicate names encountered in TOML file.",
            )


class DraftCommitService(object):
    """The service methods for commiting a Draft as a new ResourceSnapshot."""

    @inject
    def __init__(
        self,
        resource_service: ResourceService,
        resource_id_service: ResourceIdService,
        uow: UnitOfWork,
    ) -> None:
        """Initialize the draft commit service.

        All arguments are provided via dependency injection.

        Args:
            resource_service: A ResourceService object.
            resource_id_service: A ResourceIdService object.
            uow: A UnitOfWork object.
        """
        self._resource_service = resource_service
        self._resource_id_service = resource_id_service
        self._uow = uow

    def commit_draft(self, draft_id: int, **kwargs) -> dict:
        """Commit the Draft as a new ResourceSnapshot

        Args:
            draft_id: The identifier of the draft.

        Returns:
            The packaged job files returned as a named temporary file.
        """
        log: BoundLogger = kwargs.get("log", LOGGER.new())
        log.debug("commit draft", draft_id=draft_id)

        try:
            draft = self._uow.drafts_repo.get_one(
                draft_id, creator=current_user.user_id
            )
        except TypeError as error:
            log.exception("Draft commit lookup failed", draft_resource_id=draft_id)
            raise DioptraServerError(
                "The server could not commit the draft. Contact the administrator."
            ) from error

        if draft.payload["resource_id"] is None:
            resource_ids = (
                [draft.payload["base_resource_id"]]
                if draft.payload["base_resource_id"] is not None
                else []
            )

            resource_dict = self._resource_service.create(
                *resource_ids,
                resource_type=draft.resource_type,
                resource_data=draft.payload["resource_data"],
                group_id=draft.group_id,
                commit=False,
                log=log,
            )
        else:  # the draft contains modifications to an existing resource
            resource = views.get_resource(draft.payload["resource_id"])
            if resource is None:
                raise EntityDoesNotExistError(
                    EntityType.get_from_db_table_name(draft.resource_type),
                    resource_id=draft.payload["resource_id"],
                )

            # if the underlying resource was modified since the draft was created,
            # raise an error with the information necessary to reconcile the draft.
            if draft.payload["resource_snapshot_id"] != resource.latest_snapshot_id:
                base_snapshot = views.get_resource_snapshot(
                    draft.resource_type, draft.payload["resource_snapshot_id"]
                )
                if base_snapshot is None:
                    raise EntityDoesNotExistError(
                        EntityType.get_from_db_table_name(draft.resource_type),
                        snapshot_id=draft.payload["resource_snapshot_id"],
                    )

                curr_snapshot = views.get_resource_snapshot(
                    draft.resource_type, cast(int, resource.latest_snapshot_id)
                )
                if curr_snapshot is None:
                    raise EntityDoesNotExistError(
                        EntityType.get_from_db_table_name(draft.resource_type),
                        resource_id=draft.payload["resource_id"],
                    )

                raise DraftResourceModificationsCommitError(
                    resource_type=draft.resource_type,
                    resource_id=draft.payload["resource_id"],
                    draft=draft,
                    base_snapshot=base_snapshot,
                    curr_snapshot=curr_snapshot,
                )

            resource_ids = [draft.payload["resource_id"]]
            if draft.payload["base_resource_id"] is not None:
                resource_ids = [draft.payload["base_resource_id"]] + resource_ids

            resource_dict = self._resource_id_service.modify(
                *resource_ids,
                resource_type=draft.resource_type,
                resource_data=draft.payload["resource_data"],
                group_id=draft.group_id,
                commit=False,
                log=log,
            )

        try:
            self._uow.drafts_repo.delete(draft, creator=current_user.user_id)
        except TypeError as error:
            self._uow.rollback()
            log.exception("Draft commit deletion failed", draft_resource_id=draft_id)
            raise DioptraServerError(
                "The server could not commit the draft. Contact the administrator."
            ) from error
        self._uow.commit()

        resource_ids = [resource_dict[draft.resource_type].resource_id]
        if draft.payload["base_resource_id"] is not None:
            resource_ids = [draft.payload["base_resource_id"]] + resource_ids
        return {"status": "Success", "id": resource_ids}
