# Release Workflow and Metadata Reference

<a id="implementation-status"></a>

This reference describes the GitHub Actions workflows, container image tags, and version metadata files used to prepare and publish Dioptra releases. The [release and maintenance policy](release-and-maintenance-policy.md) states the governing rules, and the [implementation status](release-policy-implementation-status.md) tracks which rules are currently active.

## Published artifacts

| Artifact | Destination | Identity |
| --- | --- | --- |
| Stable Python wheel and source distribution | [PyPI](https://pypi.org/project/dioptra-platform/) | Normalized project version. |
| Development Python wheel and source distribution | [TestPyPI](https://test.pypi.org/project/dioptra-platform/) | Normalized project version. |
| Service container images | [GHCR](https://github.com/orgs/usnistgov/packages?repo_name=dioptra) | Tags listed in the [image tag inventory](#image-tag-inventory). |
| Release indexes | The [`release-indexes` GitHub Release](https://github.com/usnistgov/dioptra/releases/tag/release-indexes) and the `release-indexes/` directory on [NIST Pages](https://pages.nist.gov/dioptra/). | One file per channel, `stable.json` or `development.json` ([release index format](../../.github/actions/update-release-indexes/README.md#release-index-format)). |
| Sphinx documentation site | [NIST Pages](https://pages.nist.gov/dioptra/) (`nist-pages` branch) | Documentation built from `main`. |

Container images are built from the repository source tree and `uv.lock`, not from the PyPI wheel. The source distribution includes `uv.lock`, while the wheel and source metadata publish the version ranges declared in `pyproject.toml`.

## Service images and platforms

| Image (`ghcr.io/usnistgov/dioptra/<service>`) | `linux/amd64` | `linux/arm64` |
| --- | :---: | :---: |
| `nginx` | Yes | Yes |
| `mlflow-tracking` | Yes | Yes |
| `restapi` | Yes | Yes |
| `pytorch-cpu` | Yes | Yes |
| `tensorflow2-cpu` | Yes | Yes |
| `pytorch-gpu` | Yes | No |
| `tensorflow2-gpu` | Yes | No |

[reusable-build-images.yml](../../.github/workflows/reusable-build-images.yml) builds each platform image, pushes it by digest, and assembles a multi-architecture image index (manifest list) for each service.

## Workflow triggers and outcomes

| Workflow | Triggers | Actions | Failure behavior |
| --- | --- | --- | --- |
| [release.yml](../../.github/workflows/release.yml) | Pushes to `main` and `dev`, tag pushes matching `*.*.*` for recovery, and manual dispatch (dry run by default). | Builds images once per push to `main` or `dev` and applies branch and full commit SHA tags. For a release, it runs tests, tags the commit, uploads to PyPI or TestPyPI via trusted publishing, and tags the completed images. | Failed tests or image builds block Git tagging and upload. A failed upload blocks image completion. |
| [pull-request-images.yml](../../.github/workflows/pull-request-images.yml) | PRs targeting `main` or `dev` that change image inputs. | Skips drafts and builds the service images without pushing or signing them. | Reports a failed check on the PR. |
| [reusable-build-images.yml](../../.github/workflows/reusable-build-images.yml) | Called by the release and maintenance workflows. | Builds platform images, publishes and signs service indexes, and returns their digests and build start time. | Retries index publication and signing before failing the caller's build job. |
| [maintenance-images.yml](../../.github/workflows/maintenance-images.yml) | Sundays at 03:00 UTC (`0 3 * * 0`), pushes to `main` that change `uv.lock`, and manual dispatch (dry run by default). | Rebuilds the latest stable release with `main`'s lockfile and Docker build files, then tags the completed images. | Skips while `main` is ahead of the latest stable tag and reports failures of live runs. |
| [tox-tests.yml](../../.github/workflows/tox-tests.yml) | Pushes to `main` and `dev`, tag pushes matching `*.*.*`, PRs targeting `main` or `dev`, manual dispatch, and calls from `scheduled-checks.yml`. | Runs linting, type checks, unit tests, and deployment template tests (`pytest-cookiecutter`). | Reports a failed check on the commit or PR. |
| [sphinx-docs.yml](../../.github/workflows/sphinx-docs.yml) | Pushes to `main` and `dev`, tag pushes matching `*.*.*`, PRs targeting `main` or `dev`, manual dispatch, and build-only calls from `scheduled-checks.yml`. | Builds and archives the Sphinx documentation and OpenAPI spec. On `main`, it generates release indexes and deploys once the current version has a completed image build. | Skips index generation and deployment if a documentation site variable is unset or the version has no completed build. |
| [scheduled-checks.yml](../../.github/workflows/scheduled-checks.yml) | Thursdays at 08:53 UTC (`53 8 * * 4`) and manual dispatch. | Runs tox and Sphinx on `main` and `dev` without deploying documentation. | Reports failures in a separate issue for each affected branch. |
| [publish-release-indexes.yml](../../.github/workflows/publish-release-indexes.yml) | Daily at 06:17 UTC and manual dispatch on `main` (`dry_run`). | Updates GitHub Release assets and dispatches `sphinx-docs.yml` when a documentation site index needs updating. It skips the site dispatch if a documentation site variable is unset. | Generation failures stop both operations. Asset upload failures still allow the site dispatch. Scheduled failures are reported through an issue. |
| [import-historical-build.yml](../../.github/workflows/import-historical-build.yml) | Manual dispatch on `main` (`version`, `digests`, `dry_run`). | The [import script](../../.github/scripts/docs/import-historical-build.md) verifies the seven release images and previews their `<version>-build1` tags by default. Setting `dry_run` to `false` applies the tags in GHCR. | An existing numbered tag or a failed check stops the import. A failure during tagging can leave a partial build. |
| [refresh-uv-lock.yml](../../.github/workflows/refresh-uv-lock.yml) | Mondays at 08:37 UTC (`37 8 * * 1`) and manual dispatch (`target_branch`, `dry_run`). | Refreshes `main` and `dev` independently, opens or updates PRs, removes obsolete candidates, and dispatches tox and Sphinx validation. | Failed or missing validation fails the target job; the other target continues. |

See the [lockfile refresh README](../../.github/actions/refresh-uv-lock/README.md) for inputs, generated resources, validation reporting, and failure recovery.

<a id="release-review-and-main-adoption"></a>

## Release review and adoption

| Event | Behavior |
| --- | --- |
| Push of `release-<version>` branch | No workflows run on the `push` event. An open PR triggers the checks below. |
| Pull request into `main` | Runs `tox-tests.yml`, `sphinx-docs.yml`, and `frontend-e2e.yml`. Frontend changes trigger `frontend-checks.yml`. Changes to image inputs trigger `pull-request-images.yml` on non-draft PRs. Checks use GitHub's temporary merge ref (`refs/pull/<number>/merge`) except for Gitlint, which checks the PR head commit. |
| Pull request with merge conflicts | GitHub skips `pull_request` workflows until conflicts are resolved. |
| Fast-forward of `main` to `release-<version>` | Marks the release PR as **Merged** at the exact reviewed commit. |
| Adoption of a newer stable version on `main` | Runs `release.yml` to tag the adopted commit and publish the stable release to PyPI and GHCR. |
| Adoption of a newer development version on `dev` | Runs `release.yml` to tag the adopted commit and publish the snapshot to TestPyPI and GHCR. |

Stable releases assemble a local `--no-ff` merge commit (`Merge branch 'release-<version>'`) with `main` as the first parent and the release preparation commit as the tip of the second parent, push it to `origin` as `release-<version>`, then fast-forward `main` to that merge commit after PR checks pass. This preserves the reviewed commit hash and individual fix commits, unlike the squash-merge workflow used for ordinary feature PRs in [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Image tag inventory

| Tag | Identifies | Moves | Set by |
| --- | --- | --- | --- |
| `<version>-build<N>` | One complete, signed and verified set of the seven service images. | Never | The completion job for new builds or the historical import for `build1`. |
| Exact version, such as `1.2.4` or `1.3.0dev1` | The highest completed build of that version. | Yes | The completion job. |
| `X.Y`, `X`, `latest` | The highest completed build of the highest stable version in that series, or overall for `latest`. | Yes, including after maintenance builds | The completion job for stable versions. |
| Full commit SHA | The images built when that commit was pushed to a branch. | Never | Builds in `release.yml` for pushes to `main` and `dev`, only when the tag is absent. |
| `main`, `dev` | The images from the latest push to that branch. | Yes | Builds in `release.yml` for pushes to `main` and `dev`. |
| `weekly`, `weekly-YYYYMMDD` | Historical scheduled builds. | Retired | No current workflow. |
| `pr-<number>` | Historical builds of the pull request's merge ref. | Retired | No current workflow. |

## Version validation

On branch pushes, `release.yml` compares the project version in `pyproject.toml` with Git tags in PEP 440 order, using stable tags on `main` and all version tags on `dev`. It releases a newer version of the correct form, skips an equal version, and fails on an older version or a version of the wrong form for the branch.

The [validate-release-tag](../../.github/actions/validate-release-tag/action.yml) action in `release.yml` checks that the pushed Git tag matches `version` in `pyproject.toml`. Tags containing `dev`, `rc`, `a` (alpha), or `b` (beta) route to TestPyPI; stable versions route to PyPI. Release tags do not use a leading `v`.

## Version spellings

| Location | Development example | Stable example |
| --- | --- | --- |
| `pyproject.toml` (`project.version`), `__version__.py` files, Git tag | `1.3.0dev0` | `1.2.1` |
| `uv.lock`, built package metadata, TestPyPI | `1.3.0.dev0` | `1.2.1` |
| `pyproject.toml` (`tool.bumpver.current_version`), `README.md` heading, `docs/source/conf.py` | `1.3.0-dev` | `1.2.1` |
| Same display fields when `N > 0` | `1.3.0-dev2` | Not applicable |

## Version reference locations

Running `uvx tox run -e bumpver` updates `pyproject.toml`, `src/dioptra/{client,pyplugs,restapi,rq,sdk,task_engine,worker}/__version__.py`, the `README.md` version heading, and `docs/source/conf.py`.

The following files are outside bumpver and are updated explicitly during release preparation. `X.Y.Z` is the version being released:

| Location | Stable release value | `dev` branch value |
| --- | --- | --- |
| `uv.lock` (`name = "dioptra-platform"` version) | `X.Y.Z` | `X.Y.Z.devN` |
| `cookiecutter-templates/cookiecutter-dioptra-deployment/cookiecutter.json` (`container_tag`) | `X.Y.Z` | `dev` |
| `tests/cookiecutter_dioptra_deployment/test_cruft_no_prompt.py` (`EXPECTED_DEFAULTS["container_tag"]`) | `X.Y.Z` | `dev` |
| `docs/source/how-to/setup-dioptra/prepare-deployment.rst` (`container_tag` default) | `X.Y.Z` | `dev` |
| `docs/source/how-to/setup-dioptra/reference/deployment-template-reference.rst` (`container_tag` default and prompt) | `X.Y.Z` | `dev` |
| `README.md` (`docker pull` examples) | Latest published stable version | Latest published stable version |
| `examples/examples-setup-requirements.txt` (`dioptra-platform` pin) | `dioptra-platform==X.Y.Z` | Unbounded `dioptra-platform` |

> [!IMPORTANT]
> `tests/cookiecutter_dioptra_deployment/test_cruft_no_prompt.py` runs `cruft create` against the local Git repository's **committed** tree and checks that rendered service images match `EXPECTED_DEFAULTS["container_tag"]`. Always update `test_cruft_no_prompt.py` alongside `cookiecutter.json` and commit the version changes before running `uvx tox run -e pytest-cookiecutter`.

Third-party container tags in the deployment template (`postgres`, `redis`, `minio`, `minio/mc`, `pgadmin4`) are independent of the Dioptra release version and remain unchanged unless an update is explicitly planned.

## Image signing

`reusable-build-images.yml` signs each multi-architecture image index by digest using [`usnistgov/sign-image-fips@v1`](https://github.com/usnistgov/sign-image-fips/blob/v1/action.yml). Release and maintenance builds receive version tags after signing. On pushes to `main` and `dev`, including pushes that adopt a new version, `release.yml` applies the branch tag when it publishes each index and adds the full commit SHA tag after signing if the tag is absent. Pull request builds are neither pushed nor signed. The signing action uses FIPS-mode Cosign, uploads the signing record to Rekor, and verifies the signature. Workflows verify signatures with the key in the `DIOPTRA_PUBLIC_KEY` repository variable. Use [`keys/dioptra.pub`](../../keys/dioptra.pub) to verify signatures outside GitHub Actions.

## Failure reporting

A failed run opens or updates an issue labeled `workflow-failure` for its category. The next successful run in that category closes the issue. The reporting job assigns newly opened issues as shown below.

| Category | Reported by | Assignees |
| --- | --- | --- |
| `release-<version>` | `release.yml` for a detected release | The user who triggered the run. |
| `maintenance` | `maintenance-images.yml` | Maintainers listed in [`MAINTENANCE_OWNERS`](#repository-variables). |
| `release-index-consistency` | Scheduled `publish-release-indexes.yml` runs | Maintainers listed in [`MAINTENANCE_OWNERS`](#repository-variables). |
| `scheduled-checks-main` | `scheduled-checks.yml` for `main` | None. |
| `scheduled-checks-dev` | `scheduled-checks.yml` for `dev` | None. |

## Repository variables

Documentation deployment and documentation site index publication are skipped when `DOCS_SITE_URL` or `DOCS_PUBLISH_BRANCH` is unset.

| Variable | Purpose | Format | Value in `usnistgov/dioptra` |
| --- | --- | --- | --- |
| `DIOPTRA_PUBLIC_KEY` | Public key that workflows trust for image signatures. | PEM content identical to `keys/dioptra.pub`. | The content of [`keys/dioptra.pub`](../../keys/dioptra.pub). |
| `DOCS_SITE_URL` | Documentation site's base URL, under which release indexes are published in `release-indexes/`. | An `https` URL without a trailing slash. | `https://pages.nist.gov/dioptra` |
| `DOCS_PUBLISH_BRANCH` | Branch to which `sphinx-docs.yml` deploys `main` documentation. | A branch name. | `nist-pages` |
| `MAINTENANCE_OWNERS` | Assignees of maintenance and consistency failure issues. | A comma-separated list of GitHub logins. | Set by the maintainers. |

## Maintainer procedures

-   [How to Merge Dev into Main](how-to-merge-dev-into-main.md)
-   [How to Create a Patch Release](how-to-create-a-patch-release.md)
-   [How to Bump the Dev Branch Version](how-to-bump-dev-branch-version.md)
-   [How to Create a Release](how-to-create-a-release.md)
-   [How to Check Published Versions](how-to-check-published-versions.md)
-   [How to Repair Release Indexes](how-to-repair-release-indexes.md)
-   [How to Import a Historical Build](how-to-import-a-historical-build.md)
