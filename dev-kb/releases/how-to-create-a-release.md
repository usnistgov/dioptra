# How to Create a Release

Use this guide to follow the release that starts when a newer version is adopted on `main` or `dev`, recover a failed job, and verify the published package and images.

-   [Prerequisites](#prerequisites)
-   [Step 1: Find the Release Run](#step-1-find-the-release-run)
-   [Step 2: Check the Release Jobs](#step-2-check-the-release-jobs)
-   [Step 3: Verify Published Artifacts](#step-3-verify-published-artifacts)
    -   [Python Package](#python-package)
    -   [Docker Images](#docker-images)
-   [Troubleshooting](#troubleshooting)
    -   [Transient Failures](#workflow-failed-due-to-transient-issues)
    -   [Release Detection Failures](#workflow-failed-due-to-version-mismatch)
    -   [Code or Configuration Failures](#workflow-failed-due-to-code-or-configuration-issues)
    -   [Partial Publication](#partial-failure-one-workflow-succeeded-one-failed)

## Prerequisites

-   The release commit adopted on `main` for a stable release or `dev` for a development snapshot.
-   The commit SHA and project version of that release.
-   Write access to the repository if you need to rerun a failed job.

To prepare the release commit, follow [How to Merge Dev into Main](how-to-merge-dev-into-main.md) for a major or minor release, [How to Create a Patch Release](how-to-create-a-patch-release.md) for a patch release, or [How to Bump the Dev Branch Version](how-to-bump-dev-branch-version.md) for a development snapshot.

## Step 1: Find the Release Run

Open [Release Dioptra](https://github.com/usnistgov/dioptra/actions/workflows/release.yml) in GitHub Actions. Select the run for the push to `main` or `dev` whose commit SHA matches the adopted release commit.

## Step 2: Check the Release Jobs

Follow the jobs in the run summary. The `test` and `build` jobs run in parallel.

| Job | What to check | If it fails |
| --- | --- | --- |
| `detect` | Check for a `release` decision with the expected version and channel. | If detection fails or reports `none` for an expected release, see [Release Detection Failures](#workflow-failed-due-to-version-mismatch). |
| `test` | Runs unit tests on the release commit. | Fix the cause of the test failure before adopting the corrected commit. See [Code or Configuration Failures](#workflow-failed-due-to-code-or-configuration-issues). |
| `build` | Builds all service images and signs their indexes. | Retry a transient build or signing failure. Fix persistent errors before adopting the corrected commit. |
| `tag` | Creates an annotated Git tag for the version on the tested commit. | If the version tag points to a different commit, prepare a new version for the intended release. Retry transient failures on the same commit. |
| `upload` | Publishes the wheel and source archive to PyPI or TestPyPI. | Check the upload error and the target environment, then follow [Partial Publication](#partial-failure-one-workflow-succeeded-one-failed). |
| `complete` | Assigns the numbered build tag and updates the applicable version tags. | Read the reported error and rerun the failed job to finish tagging the same images. |
| `publish` | Requests release index and documentation publication for a new build. | Rerun this job if a dispatch fails. If a dispatched workflow fails, see [How to Repair Release Indexes](how-to-repair-release-indexes.md). |
| `report` | Opens or updates a failure issue, or closes it after success. | Check the error in the reporting job and rerun it after correcting the issue. |

<a id="step-4-verify-published-artifacts"></a>

## Step 3: Verify Published Artifacts

Once the release run succeeds, verify that both the Python distributions and the container images are available.

### Python Package

-   For a stable release, confirm that the wheel (`.whl`) and source archive (`.tar.gz`) appear on [PyPI](https://pypi.org/project/dioptra-platform/).
-   For a development snapshot, confirm that the wheel and source archive appear on [TestPyPI](https://test.pypi.org/project/dioptra-platform/). TestPyPI normalizes development versions (`1.3.0dev0` appears as `1.3.0.dev0`). See [Version spellings](release-workflow-reference.md#version-spellings).

### Docker Images

Check [GitHub Packages](https://github.com/orgs/usnistgov/packages?repo_name=dioptra) for the `<version>-build1` and exact version tags across all seven service images. Verify the expected architectures listed in [Service images and platforms](release-workflow-reference.md#service-images-and-platforms).

Optionally, pull an image by its numbered tag, replacing `<version>` with the release version.

```sh
docker pull ghcr.io/usnistgov/dioptra/restapi:<version>-build1
```

## Troubleshooting

<a id="workflow-failed-due-to-transient-issues"></a>

### Transient Failures

If a job fails because of a temporary network or registry error, open the failed run and select **Re-run jobs**, then **Re-run failed jobs**. Confirm the rerun and check its result in the same workflow run.

<a id="workflow-failed-due-to-version-mismatch"></a>

### Release Detection Failures

Read the reason in the `detect` summary or log. A stable release on `main` must use a version newer than the highest stable tag. A snapshot on `dev` must use a development version newer than all version tags. Correct an older or invalid version on the target branch through its release preparation procedure.

A decision of `none` means the version matches the latest applicable tag. If the package or images are missing, find the original run for that version and follow [Partial Publication](#partial-failure-one-workflow-succeeded-one-failed).

<a id="workflow-failed-due-to-code-or-configuration-issues"></a>

### Code or Configuration Failures

If the release tag has yet to be created, fix the problem and adopt the corrected commit on the target branch. Keep the intended version if it is still eligible for release.

If the release tag exists and recovery requires changes to the tagged source or dependency requirements, prepare and review a new release version. If the original commit and inputs are usable after a registry or repository configuration fix, rerun its failed jobs.

<a id="partial-failure-one-workflow-succeeded-one-failed"></a>

### Partial Publication

Keep the release tag and published artifacts in place. Open the original run and select **Re-run failed jobs** after resolving the error. The upload skips matching files that are already published, and completion reuses the build number for the same image digests. If the fix requires a different commit after tagging, follow [Code or Configuration Failures](#workflow-failed-due-to-code-or-configuration-issues).
