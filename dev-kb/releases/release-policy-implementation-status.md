# Release Policy Implementation Status

This temporary table tracks which rules of the [release and maintenance policy](release-and-maintenance-policy.md) are currently in effect. Remove this document once every row applies.

| Policy rule | Applies now (manual) | Applies now (automated) | Waiting on prerequisite | Current mechanism or prerequisite |
| --- | :---: | :---: | :---: | --- |
| [Version classification](release-and-maintenance-policy.md#version-changes) | ✓ | | | Applied by the release owner during preparation. |
| [Stable approval and exact-commit tagging](release-and-maintenance-policy.md#release-timing-and-approval) | | ✓ | | [release.yml](../../.github/workflows/release.yml) tags the reviewed commit adopted on `main` after its tests and image builds pass. |
| [Branch responsibilities and fix propagation](release-and-maintenance-policy.md#branch-responsibilities) | ✓ | | | Fix owners carry changes between `main` and `dev`. |
| [Patch preparation from `main`](release-and-maintenance-policy.md#candidate-preparation) | ✓ | | | [How to Create a Patch Release](how-to-create-a-patch-release.md). |
| [Major and minor preparation](release-and-maintenance-policy.md#candidate-preparation) | ✓ | | | [How to Merge Dev into Main](how-to-merge-dev-into-main.md). |
| [`uv.lock` refresh PRs on `dev`](release-and-maintenance-policy.md#dependency-maintenance) | | ✓ | | [refresh-uv-lock.yml](../../.github/workflows/refresh-uv-lock.yml) opens a weekly PR targeting `dev`. |
| [`uv.lock` refresh PRs on `main`](release-and-maintenance-policy.md#dependency-maintenance) | | ✓ | | [refresh-uv-lock.yml](../../.github/workflows/refresh-uv-lock.yml) schedules independent weekly PRs for `main` and `dev`; manual dispatch also supports regeneration. |
| [npm refresh PRs on `dev`, `main` patches only](release-and-maintenance-policy.md#dependency-maintenance) | ✓ | | | Opened manually by maintainers; Dependabot currently covers only GitHub Actions. |
| [Development targets and snapshots](release-and-maintenance-policy.md#development-versions) | | ✓ | | [release.yml](../../.github/workflows/release.yml) publishes a development snapshot when the version advances on `dev`, including the `dev0` for a new target. |
| [Release and maintenance owners](release-and-maintenance-policy.md#ownership-and-recovery) | ✓ | | | Assigned per release and for ongoing maintenance. |
| [Forward database migrations](release-and-maintenance-policy.md#upgrades-and-downgrades) | | ✓ | | The REST API container runs `dioptra-db autoupgrade` on startup. |
| [Routine documentation republication from `main`](release-and-maintenance-policy.md#documentation-publication) | | ✓ | | [sphinx-docs.yml](../../.github/workflows/sphinx-docs.yml) deploys `main` builds to `nist-pages`. |
| [Frontend packaged with the Python distribution](release-and-maintenance-policy.md#version-changes) | | | ✓ | Requires building and packaging the frontend into the wheel/sdist. Deployments currently build the frontend from the branch during initialization. |
| [Numbered build tags (`-buildN`) and moving version tag](release-and-maintenance-policy.md#image-identities-and-completed-builds) | | ✓ | | [release.yml](../../.github/workflows/release.yml) and [maintenance-images.yml](../../.github/workflows/maintenance-images.yml) assign numbered tags and advance the version tag when an image build completes. |
| [Container maintenance builds](release-and-maintenance-policy.md#container-maintenance-builds) | | ✓ | | [maintenance-images.yml](../../.github/workflows/maintenance-images.yml) rebuilds the latest eligible stable release on its weekly schedule and after lockfile changes on `main`. |
| [Completed-build records and discovery](release-and-maintenance-policy.md#completed-build-discovery) | | ✓ | | The release workflows publish indexes of completed builds to NIST Pages and GitHub Releases. |
| [Release documentation timing and record preservation](release-and-maintenance-policy.md#documentation-publication) | | ✓ | | [sphinx-docs.yml](../../.github/workflows/sphinx-docs.yml) deploys after the current stable version has a completed image build and regenerates the release indexes with the site. |
| [Per-stage status reporting and bounded retries](release-and-maintenance-policy.md#ownership-and-recovery) | | ✓ | | [release.yml](../../.github/workflows/release.yml) and [maintenance-images.yml](../../.github/workflows/maintenance-images.yml) report failures, and `release.yml` and [reusable-build-images.yml](../../.github/workflows/reusable-build-images.yml) limit publication retries. |
