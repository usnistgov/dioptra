# Workflow scripts

This directory contains scripts shared by Dioptra's GitHub Actions and workflows.

| Script | Description | Documentation |
| --- | --- | --- |
| [import_historical_build.py](import_historical_build.py) | Verifies a historical release and previews or applies its first numbered build tag. | [Historical build import command reference](docs/import-historical-build.md) |
| [publish_release_asset.py](publish_release_asset.py) | Publishes one generated release index to an existing GitHub Release. | [Release asset command reference](docs/publish-release-asset.md) |
| [registry.py](registry.py) | Use `registry.py` from a workflow or a local Dioptra checkout to discover numbered image builds in GHCR, inspect and verify their indexes, or apply a tag to a signed index. | [Registry command reference](docs/registry-reference.md) |
| [release_version.py](release_version.py) | Determines whether to publish a release or build maintenance images from the project version and Git tags. | [Release version command reference](docs/release-version.md) |
