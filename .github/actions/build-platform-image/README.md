<!--
This Software (Dioptra) is being made available as a public service by the
National Institute of Standards and Technology (NIST), an Agency of the United
States Department of Commerce. This software was developed in part by employees of
NIST and in part by NIST contractors. Copyright in portions of this software that
were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
to Title 17 United States Code Section 105, works of NIST employees are not
subject to copyright protection in the United States. However, NIST may hold
international copyright in software created by its employees and domestic
copyright (or licensing rights) in portions of software that were assigned or
licensed to NIST. To the extent that NIST holds copyright in this software, it is
being made available under the Creative Commons Attribution 4.0 International
license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
of the software developed or licensed by NIST.

ACCESS THE FULL CC BY 4.0 LICENSE HERE:
https://creativecommons.org/licenses/by/4.0/legalcode
-->
# Build platform image

Build one Dioptra service image for one target platform. By default the action pushes the image to GHCR by digest and uploads the platform digest for an index publisher to download. Set `push` to `"false"` to validate the build using only the build cache.

## Usage

This example builds the REST API image for Linux amd64 from the event commit. Use a runner that can build for the selected platform.

```yaml
- name: Build the REST API platform image
  id: platform
  uses: ./.github/actions/build-platform-image
  with:
    service: restapi
    platform: linux/amd64
    ref: ${{ github.sha }}
    version-label: ${{ github.ref_name }}
    created: ${{ steps.metadata.outputs.created }}
    documentation-url: ${{ vars.DOCS_SITE_URL }}
```

The example takes the creation timestamp from an earlier step with ID `metadata`. Supply the same timestamp when building each platform and service in an image set.

| Input | Required | Meaning |
| --- | --- | --- |
| `service` | Yes | Dioptra service name used in `docker/Dockerfile.<service>` and the image repository name. |
| `platform` | Yes | Build target in OS and architecture form, such as `linux/amd64`. |
| `push` | No | Set to `"true"` to push the platform image and upload its digest, or `"false"` to build for validation. Defaults to `"true"`. |
| `ref` | Yes | Commit or tag of the image source tree. |
| `overlay-ref` | No | Commit whose `docker/` and `uv.lock` replace those paths after checkout. |
| `version-label` | Yes | Version or branch identifier to record in the image. |
| `created` | Yes | ISO 8601 creation timestamp in UTC. |
| `documentation-url` | No | Documentation site URL to record in the image. |
| `owner` | No | GitHub login that owns the image repository. Defaults to `github.repository_owner` and is lowercased in the GHCR name. |
| `repository` | No | GitHub repository in `OWNER/NAME` form for the source and URL labels. Defaults to `github.repository`. |

## Output

When `push` is `"true"`, the `digest` output is the full SHA-256 digest reported by Docker Buildx for the platform image. With `push` set to `"false"`, the output is empty.

## Requirements

- Check out the repository at the workflow's revision in the workspace root. The action checks out the image source in `image-source/` and builds from that directory.
- When `push` is `"true"`, log in to GHCR before invoking the action. The job needs permission to push to `ghcr.io/<owner>/dioptra/<service>`.
- Use a Linux runner with Docker and Git on `PATH`. Restoring an overlay requires Git 2.23 or later. The action installs Docker Buildx.

## Image labels

Each label has the prefix `org.opencontainers.image.`.

| Label suffix | Value |
| --- | --- |
| `title`, `description` | Service name and description derived from `service`. |
| `authors`, `vendor`, `licenses` | Dioptra contributor list, National Institute of Standards and Technology, and `NIST-PD OR CC-BY-4.0`. |
| `source`, `url` | Repository URL built from the GitHub server URL and `repository`. |
| `documentation` | The URL in `documentation-url`, when supplied. |
| `revision` | Commit checked out for `ref`, including when an overlay is applied. |
| `version`, `created` | The supplied `version-label` and `created` inputs. |

## Artifact

When `push` is `"true"`, the action uploads one file named for the platform with `/` replaced by `-`. It contains the full digest and is available for one day in the `platform-digest-<service>-<platform>` artifact. For example, the REST API Linux amd64 artifact is `platform-digest-restapi-linux-amd64`. A build with `push` set to `"false"` skips both the platform digest artifact and the Docker build record upload.
