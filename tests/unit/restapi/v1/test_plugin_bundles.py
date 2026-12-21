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
"""Test suite for the plugin bundle endpoints.

Workers download the plugin code for a job as archives from three endpoints: the
task plugins and the artifact plugins bound to an entrypoint snapshot, and the files
of a single plugin snapshot. The tests in this module specify which files, at which
snapshots, each archive contains and how the archive presents them. They use only
the REST API so that they remain valid when the way plugin membership is stored
changes.
"""

import json
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.client.utils import FileTypes
from dioptra.restapi.db import models
from dioptra.restapi.db.repository.plugins import PluginRepository

DownloadBundle = Callable[[str, int, int, FileTypes], Path]


# -- Helpers ---------------------------------------------------------------------------


def read_bundle(path: Path, file_type: FileTypes) -> dict[str, bytes]:
    """Read every entry of a downloaded bundle archive.

    Args:
        path: The location of the downloaded archive.
        file_type: The archive format that was requested.

    Returns:
        A dictionary that maps each entry name to its contents.

    Raises:
        AssertionError: If the archive contains two entries with the same name.
    """
    if file_type is FileTypes.ZIP:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            entries = {name: archive.read(name) for name in names}

    else:
        with tarfile.open(path, mode="r:gz") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            entries = {}

            for member in members:
                extracted = archive.extractfile(member)
                assert extracted is not None
                entries[member.name] = extracted.read()

    assert len(names) == len(set(names)), "the bundle has duplicate entries"
    return entries


def bundle_files(entries: dict[str, bytes]) -> dict[str, bytes]:
    """Return the plugin file entries of a bundle, without its manifest.

    Args:
        entries: The entries of a bundle, as returned by read_bundle.

    Returns:
        A dictionary that maps each plugin file entry name to its contents.

    Raises:
        AssertionError: If the bundle has no manifest.json entry.
    """
    assert "manifest.json" in entries
    return {name: data for name, data in entries.items() if name != "manifest.json"}


def bundle_manifest(entries: dict[str, bytes]) -> dict[str, Any]:
    """Return the decoded manifest of a bundle.

    Args:
        entries: The entries of a bundle, as returned by read_bundle.

    Returns:
        The decoded contents of the manifest.json entry.
    """
    manifest: dict[str, Any] = json.loads(entries["manifest.json"])
    return manifest


def normalize_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Sort the task names in a manifest, whose order is not part of its contract.

    Args:
        manifest: A bundle manifest.

    Returns:
        A copy of the manifest in which each file's task names are sorted.
    """
    normalized: dict[str, Any] = {}

    for plugin_name, plugin_entry in manifest.items():
        normalized[plugin_name] = {}

        for key, value in plugin_entry.items():
            if isinstance(value, dict):
                value = {**value, "tasks": sorted(value["tasks"])}

            normalized[plugin_name][key] = value

    return normalized


def expected_manifest(plugins: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the manifest that bundles of the given plugin snapshots should contain.

    Args:
        plugins: Plugin snapshots as an entrypoint reports them, each with its name,
            snapshot ID and files.

    Returns:
        A manifest whose file task names are sorted.
    """
    manifest: dict[str, Any] = {}

    for plugin in plugins:
        entry: dict[str, Any] = {"plugin_resource_snapshot_id": plugin["snapshotId"]}

        for plugin_file in plugin["files"]:
            tasks = plugin_file["tasks"]
            entry[plugin_file["filename"]] = {
                "plugin_file_resource_snapshot_id": plugin_file["snapshotId"],
                "tasks": sorted(
                    task["name"] for task in tasks["functions"] + tasks["artifacts"]
                ),
            }

        manifest[plugin["name"]] = entry

    return manifest


def function_task(name: str, type_id: int) -> dict[str, Any]:
    """Build a function task registration with one string output.

    Args:
        name: The task name.
        type_id: The ID of the string plugin parameter type.

    Returns:
        The task registration for a plugin file request.
    """
    return {
        "name": name,
        "inputParams": [],
        "outputParams": [{"name": "message", "parameterType": type_id}],
    }


# -- Fixtures --------------------------------------------------------------------------


@pytest.fixture
def plugin_history(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    """Register a plugin and change its files, recording a snapshot after each change.

    The plugin starts with alpha.py and beta.py. Then alpha.py is modified, beta.py
    is deleted, and gamma.py is added. The returned "snapshots" maps each stage
    (initial, modified, deleted, added) to the plugin snapshot ID after it.
    """
    string_type = registered_plugin_parameter_types["string"]["id"]
    plugin = dioptra_client.plugins.create(
        group_id=auth_account["default_group_id"], name="history_plugin"
    ).json()
    plugin_id = plugin["id"]

    def latest_snapshot() -> int:
        current = dioptra_client.plugins.get_by_id(plugin_id).json()
        snapshot_id: int = current["snapshot"]
        return snapshot_id

    alpha = dioptra_client.plugins.files.create(
        plugin_id,
        filename="alpha.py",
        contents="ALPHA = 1\n",
        function_tasks=[function_task("alpha_task", string_type)],
    ).json()
    beta = dioptra_client.plugins.files.create(
        plugin_id,
        filename="beta.py",
        contents="BETA = 1\n",
        function_tasks=[function_task("beta_task", string_type)],
    ).json()
    snapshots = {"initial": latest_snapshot()}

    modified_alpha = dioptra_client.plugins.files.modify_by_id(
        plugin_id,
        alpha["id"],
        filename="alpha.py",
        contents="ALPHA = 2\n",
        function_tasks=[function_task("alpha_task", string_type)],
    ).json()
    snapshots["modified"] = latest_snapshot()

    dioptra_client.plugins.files.delete_by_id(plugin_id, beta["id"])
    snapshots["deleted"] = latest_snapshot()

    dioptra_client.plugins.files.create(
        plugin_id,
        filename="gamma.py",
        contents="GAMMA = 1\n",
        function_tasks=[function_task("gamma_task", string_type)],
    )
    snapshots["added"] = latest_snapshot()

    return {
        "plugin": plugin,
        "snapshots": snapshots,
        "file_snapshots": {
            "alpha_modified": modified_alpha["snapshot"],
            "beta": beta["snapshot"],
        },
    }


@pytest.fixture
def bundled_entrypoint(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    auth_account: dict[str, Any],
    registered_plugin_parameter_types: dict[str, Any],
) -> dict[str, Any]:
    """Register an entrypoint bound to two task plugins and one artifact plugin.

    Each task plugin has one file with one function task, and the artifact plugin has
    one file with one artifact task. The returned "entrypoint" is the registration
    response, which reports the plugin and file snapshots bound to the entrypoint
    snapshot. The returned "task_plugin_file" identifies the file of task_plugin_one
    so that a test can modify it.
    """
    group_id = auth_account["default_group_id"]
    string_type = registered_plugin_parameter_types["string"]["id"]
    task_plugin_ids = []
    task_plugin_files = []

    for name in ("one", "two"):
        plugin = dioptra_client.plugins.create(
            group_id=group_id, name=f"task_plugin_{name}"
        ).json()
        plugin_file = dioptra_client.plugins.files.create(
            plugin["id"],
            filename=f"tasks_{name}.py",
            contents=f"TASKS = {name!r}\n",
            function_tasks=[function_task(f"task_{name}", string_type)],
        ).json()
        task_plugin_ids.append(plugin["id"])
        task_plugin_files.append(plugin_file)

    artifact_plugin = dioptra_client.plugins.create(
        group_id=group_id, name="artifact_plugin"
    ).json()
    dioptra_client.plugins.files.create(
        artifact_plugin["id"],
        filename="serializers.py",
        contents="SERIALIZERS = 1\n",
        artifact_tasks=[
            {
                "name": "TextArtifactTask",
                "outputParams": [{"name": "contents", "parameterType": string_type}],
            }
        ],
    )
    entrypoint = dioptra_client.entrypoints.create(
        group_id=group_id,
        name="bundled_entrypoint",
        task_graph="first:\n  task_one: {}\nsecond:\n  task_two: {}\n",
        plugins=task_plugin_ids,
        artifact_plugins=[artifact_plugin["id"]],
    ).json()

    return {
        "entrypoint": entrypoint,
        "task_plugin_id": task_plugin_ids[0],
        "task_plugin_file": task_plugin_files[0],
        "string_type": string_type,
    }


@pytest.fixture
def download_bundle(
    tmp_path: Path, dioptra_client: DioptraClient[DioptraResponseProtocol]
) -> DownloadBundle:
    """Return a function that downloads one bundle into its own directory.

    The function takes the bundle endpoint ("plugin_files", "entrypoint_plugins" or
    "entrypoint_artifact_plugins"), the resource ID, the snapshot ID and the file
    type, and returns the path of the downloaded archive.
    """

    def download(
        endpoint: str, resource_id: int, snapshot_id: int, file_type: FileTypes
    ) -> Path:
        output_dir = Path(tempfile.mkdtemp(dir=tmp_path))

        if endpoint == "plugin_files":
            return dioptra_client.plugins.snapshots.get_files_bundle(
                resource_id, snapshot_id, file_type=file_type, output_dir=output_dir
            )

        if endpoint == "entrypoint_plugins":
            return dioptra_client.entrypoints.snapshots.get_plugins_bundle(
                resource_id, snapshot_id, file_type=file_type, output_dir=output_dir
            )

        return dioptra_client.entrypoints.snapshots.get_artifact_plugins_bundle(
            resource_id, snapshot_id, file_type=file_type, output_dir=output_dir
        )

    return download


# -- Tests -----------------------------------------------------------------------------


@pytest.mark.parametrize("edit_existing", [False, True], ids=["add-add", "edit-add"])
def test_stale_plugin_write_has_consistent_recoverable_membership(
    dioptra_client,
    auth_account,
    registered_plugin_with_files,
    db_session,
    client,
    monkeypatch,
    download_bundle,
    edit_existing,
):
    """Force a stale second write and verify membership stays consistent and repairable."""
    plugin_id = registered_plugin_with_files["plugin"]["id"]

    def upload(name):
        return dioptra_client.plugins.files.create(
            plugin_id, filename=name, contents=f"# {name}", function_tasks=[]
        )

    if edit_existing:
        original_file = upload("x.py")
        assert original_file.status_code == HTTPStatus.OK

    base_json = dioptra_client.plugins.get_by_id(plugin_id).json()
    base = db_session.scalar(
        select(models.Plugin).where(
            models.Plugin.resource_snapshot_id == base_json["snapshot"]
        )
    )
    assert base is not None
    original_names = {file.filename for file in base.plugin_files}
    winning_names = original_names | {"y.py"}

    def filenames(endpoint, resource_id, snapshot_id):
        archive = download_bundle(endpoint, resource_id, snapshot_id, FileTypes.ZIP)
        return {
            Path(name).name
            for name in bundle_files(read_bundle(archive, FileTypes.ZIP))
        }

    # Force an add or edit followed by an upload from the same base snapshot.
    displaced_file = (
        dioptra_client.plugins.files.modify_by_id(
            plugin_id,
            original_file.json()["id"],
            filename="x.py",
            contents="# edited",
            function_tasks=[],
        )
        if edit_existing
        else upload("x.py")
    )
    assert displaced_file.status_code == HTTPStatus.OK
    displaced_file_id = displaced_file.json()["id"]
    historical_snapshot_id = dioptra_client.plugins.get_by_id(plugin_id).json()[
        "snapshot"
    ]
    get_one = PluginRepository.get_one

    def stale_lookup(repo, resource_id, *args, **kwargs):
        if resource_id == plugin_id:
            return repo.session.get(models.Plugin, base_json["snapshot"])
        return get_one(repo, resource_id, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(PluginRepository, "get_one", stale_lookup)
        winning_file = upload("y.py")
    assert winning_file.status_code == HTTPStatus.OK
    winning_file_id = winning_file.json()["id"]
    winning_snapshot_id = dioptra_client.plugins.get_by_id(plugin_id).json()["snapshot"]

    # An added file is displaced; an edited file remains a member by resource ID.
    for show_deleted in (False, True):
        response = client.get(
            f"/api/v1/plugins/{plugin_id}/files",
            query_string={"showDeleted": str(show_deleted).lower()},
        )
        assert response.status_code == HTTPStatus.OK
        listing = response.json
        assert {file["filename"] for file in listing["data"]} == winning_names
        assert listing["totalNumResults"] == len(winning_names)
    response = dioptra_client.plugins.files.get_by_id(plugin_id, displaced_file_id)
    if edit_existing:
        assert response.status_code == HTTPStatus.OK
        assert response.json()["snapshot"] == displaced_file.json()["snapshot"]
        assert upload("x.py").status_code == HTTPStatus.CONFLICT
        current = dioptra_client.plugins.get_by_id(plugin_id).json()
        # The stale writer retained the old binding, not the edited file snapshot.
        bound = db_session.get(models.Plugin, current["snapshot"])
        assert (
            next(
                f.resource_snapshot_id
                for f in bound.plugin_files
                if f.resource_id == displaced_file_id
            )
            == original_file.json()["snapshot"]
        )
    else:
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert (
            dioptra_client.plugins.files.modify_by_id(
                plugin_id,
                displaced_file_id,
                filename="x.py",
                contents="# update",
                function_tasks=[],
            ).status_code
            == HTTPStatus.NOT_FOUND
        )
        assert (
            dioptra_client.plugins.files.delete_by_id(
                plugin_id, displaced_file_id
            ).status_code
            == HTTPStatus.NOT_FOUND
        )

    # Bundles preserve exact bindings, including the stale edit when it remains bound.
    assert filenames(
        "plugin_files", plugin_id, historical_snapshot_id
    ) == original_names | {"x.py"}
    assert filenames("plugin_files", plugin_id, winning_snapshot_id) == winning_names
    entrypoint = dioptra_client.entrypoints.create(
        group_id=auth_account["default_group_id"],
        name="stale-file-bundle",
        task_graph="message:\n  hello_world: world\n",
        plugins=[plugin_id],
        artifact_plugins=[plugin_id],
    )
    assert entrypoint.status_code == HTTPStatus.OK, entrypoint.text
    for endpoint in ("entrypoint_plugins", "entrypoint_artifact_plugins"):
        assert (
            filenames(endpoint, entrypoint.json()["id"], entrypoint.json()["snapshot"])
            == winning_names
        )

    # Repair an edit by saving again; repair a displaced addition by re-uploading.
    replacement = (
        dioptra_client.plugins.files.modify_by_id(
            plugin_id,
            displaced_file_id,
            filename="x.py",
            contents="# repaired",
            function_tasks=[],
        )
        if edit_existing
        else upload("x.py")
    )
    assert replacement.status_code == HTTPStatus.OK
    if edit_existing:
        assert replacement.json()["id"] == displaced_file_id
        repaired_snapshot = dioptra_client.plugins.get_by_id(plugin_id).json()[
            "snapshot"
        ]
        archive = download_bundle(
            "plugin_files", plugin_id, repaired_snapshot, FileTypes.ZIP
        )
        entries = bundle_files(read_bundle(archive, FileTypes.ZIP))
        assert [
            contents for name, contents in entries.items() if Path(name).name == "x.py"
        ] == [b"# repaired"]
    else:
        assert replacement.json()["id"] != displaced_file_id
    assert (
        dioptra_client.plugins.files.modify_by_id(
            plugin_id,
            winning_file_id,
            filename="x.py",
            contents="# duplicate",
            function_tasks=[],
        ).status_code
        == HTTPStatus.CONFLICT
    )
    if edit_existing:
        assert (
            dioptra_client.plugins.files.delete_by_id(
                plugin_id, displaced_file_id
            ).status_code
            == HTTPStatus.OK
        )
    assert dioptra_client.plugins.delete_by_id(plugin_id).status_code == HTTPStatus.OK
    for file_id in (winning_file_id, replacement.json()["id"]):
        response = dioptra_client.plugins.files.get_by_id(plugin_id, file_id)
        assert response.status_code == HTTPStatus.OK
        assert response.json()["deleted"] is True


@pytest.mark.parametrize(
    "stage, expected_files",
    [
        (
            "initial",
            {
                "history_plugin/alpha.py": b"ALPHA = 1\n",
                "history_plugin/beta.py": b"BETA = 1\n",
            },
        ),
        (
            "modified",
            {
                "history_plugin/alpha.py": b"ALPHA = 2\n",
                "history_plugin/beta.py": b"BETA = 1\n",
            },
        ),
        ("deleted", {"history_plugin/alpha.py": b"ALPHA = 2\n"}),
        (
            "added",
            {
                "history_plugin/alpha.py": b"ALPHA = 2\n",
                "history_plugin/gamma.py": b"GAMMA = 1\n",
            },
        ),
    ],
)
def test_plugin_files_bundle_contains_the_files_at_its_snapshot(
    plugin_history: dict[str, Any],
    download_bundle: DownloadBundle,
    stage: str,
    expected_files: dict[str, bytes],
) -> None:
    """A plugin snapshot's bundle holds exactly the files that existed at that snapshot.

    The plugin's files are modified, deleted and added before any bundle is
    downloaded. Each earlier snapshot must still bundle the contents it had, keep a
    file that was deleted later, and leave out a file that was added later, because
    workers use these bundles to run artifact tasks at the plugin snapshot a job
    recorded.
    """
    plugin_id = plugin_history["plugin"]["id"]
    snapshot_id = plugin_history["snapshots"][stage]

    path = download_bundle("plugin_files", plugin_id, snapshot_id, FileTypes.TAR_GZ)

    assert bundle_files(read_bundle(path, FileTypes.TAR_GZ)) == expected_files


def test_plugin_files_bundle_manifest_describes_its_snapshot(
    plugin_history: dict[str, Any],
    download_bundle: DownloadBundle,
) -> None:
    """A plugin snapshot's manifest names that snapshot and the file snapshots in it.

    The bundle of the snapshot taken after alpha.py was modified must report the
    plugin snapshot that was requested, the modified alpha.py snapshot, the original
    beta.py snapshot, and each file's task names, so that a consumer can tell which
    versions it received.
    """
    plugin_id = plugin_history["plugin"]["id"]
    snapshot_id = plugin_history["snapshots"]["modified"]
    file_snapshots = plugin_history["file_snapshots"]

    path = download_bundle("plugin_files", plugin_id, snapshot_id, FileTypes.TAR_GZ)

    assert normalize_manifest(bundle_manifest(read_bundle(path, FileTypes.TAR_GZ))) == {
        "history_plugin": {
            "plugin_resource_snapshot_id": snapshot_id,
            "alpha.py": {
                "plugin_file_resource_snapshot_id": file_snapshots["alpha_modified"],
                "tasks": ["alpha_task"],
            },
            "beta.py": {
                "plugin_file_resource_snapshot_id": file_snapshots["beta"],
                "tasks": ["beta_task"],
            },
        }
    }


def test_entrypoint_plugins_bundle_contains_only_task_plugins(
    bundled_entrypoint: dict[str, Any],
    download_bundle: DownloadBundle,
) -> None:
    """An entrypoint snapshot's plugins bundle holds its task plugins and nothing else.

    The entrypoint is bound to two task plugins and one artifact plugin. Workers
    unpack this bundle as the job's task code, so it must contain the files of both
    task plugins and none of the artifact plugin's files.
    """
    entrypoint = bundled_entrypoint["entrypoint"]

    path = download_bundle(
        "entrypoint_plugins", entrypoint["id"], entrypoint["snapshot"], FileTypes.TAR_GZ
    )

    assert bundle_files(read_bundle(path, FileTypes.TAR_GZ)) == {
        "task_plugin_one/tasks_one.py": b"TASKS = 'one'\n",
        "task_plugin_two/tasks_two.py": b"TASKS = 'two'\n",
    }


def test_entrypoint_plugins_bundle_keeps_the_bound_plugin_snapshot(
    dioptra_client: DioptraClient[DioptraResponseProtocol],
    bundled_entrypoint: dict[str, Any],
    download_bundle: DownloadBundle,
) -> None:
    """Changing a bound plugin does not change an existing entrypoint snapshot's bundle.

    After the entrypoint is registered, a file of one of its task plugins is
    modified, which creates a new plugin snapshot. The existing entrypoint snapshot
    must still bundle the plugin snapshot it was bound to, so that a job runs the
    code its entrypoint snapshot recorded.
    """
    entrypoint = bundled_entrypoint["entrypoint"]
    plugin_file = bundled_entrypoint["task_plugin_file"]
    dioptra_client.plugins.files.modify_by_id(
        bundled_entrypoint["task_plugin_id"],
        plugin_file["id"],
        filename=plugin_file["filename"],
        contents="TASKS = 'changed'\n",
        function_tasks=[function_task("task_one", bundled_entrypoint["string_type"])],
    )

    path = download_bundle(
        "entrypoint_plugins", entrypoint["id"], entrypoint["snapshot"], FileTypes.TAR_GZ
    )

    files = bundle_files(read_bundle(path, FileTypes.TAR_GZ))
    assert files["task_plugin_one/tasks_one.py"] == b"TASKS = 'one'\n"


def test_entrypoint_artifact_plugins_bundle_contains_only_artifact_plugins(
    bundled_entrypoint: dict[str, Any],
    download_bundle: DownloadBundle,
) -> None:
    """An entrypoint snapshot's artifact plugins bundle holds only its artifact plugins.

    Workers unpack this bundle as the serializers for the job's artifacts, so it must
    contain the artifact plugin's file and none of the task plugins' files.
    """
    entrypoint = bundled_entrypoint["entrypoint"]

    path = download_bundle(
        "entrypoint_artifact_plugins",
        entrypoint["id"],
        entrypoint["snapshot"],
        FileTypes.TAR_GZ,
    )

    assert bundle_files(read_bundle(path, FileTypes.TAR_GZ)) == {
        "artifact_plugin/serializers.py": b"SERIALIZERS = 1\n",
    }


@pytest.mark.parametrize(
    "endpoint, plugins_field",
    [
        ("entrypoint_plugins", "plugins"),
        ("entrypoint_artifact_plugins", "artifactPlugins"),
    ],
)
def test_entrypoint_bundle_manifest_matches_the_entrypoint_snapshot(
    bundled_entrypoint: dict[str, Any],
    download_bundle: DownloadBundle,
    endpoint: str,
    plugins_field: str,
) -> None:
    """An entrypoint bundle's manifest agrees with the snapshots the API reports.

    The entrypoint registration response lists the plugin snapshots bound to the
    entrypoint snapshot and the file snapshots and task names in each. The manifest
    of the corresponding bundle must report the same plugins, snapshots and tasks.
    """
    entrypoint = bundled_entrypoint["entrypoint"]

    path = download_bundle(
        endpoint, entrypoint["id"], entrypoint["snapshot"], FileTypes.TAR_GZ
    )

    manifest = bundle_manifest(read_bundle(path, FileTypes.TAR_GZ))
    assert normalize_manifest(manifest) == expected_manifest(entrypoint[plugins_field])


@pytest.mark.parametrize(
    "endpoint",
    ["plugin_files", "entrypoint_plugins", "entrypoint_artifact_plugins"],
)
def test_bundle_formats_contain_the_same_entries(
    plugin_history: dict[str, Any],
    bundled_entrypoint: dict[str, Any],
    download_bundle: DownloadBundle,
    endpoint: str,
) -> None:
    """Every accepted file type packages the same bundle entries.

    Workers request tar.gz archives, but the endpoints also accept zip. Both formats
    must contain the same entry names with the same contents, including the
    manifest.
    """
    if endpoint == "plugin_files":
        resource_id = plugin_history["plugin"]["id"]
        snapshot_id = plugin_history["snapshots"]["modified"]

    else:
        resource_id = bundled_entrypoint["entrypoint"]["id"]
        snapshot_id = bundled_entrypoint["entrypoint"]["snapshot"]

    bundles = {
        file_type: read_bundle(
            download_bundle(endpoint, resource_id, snapshot_id, file_type), file_type
        )
        for file_type in FileTypes
    }

    reference = bundles[FileTypes.TAR_GZ]
    assert bundle_files(reference)
    assert all(entries == reference for entries in bundles.values())
