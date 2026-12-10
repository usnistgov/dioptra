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
# Publish image index

Publish a Dioptra service image index to GHCR from platform digest artifacts. The action signs the index by digest and can apply a commit SHA tag if the destination is absent.

## Usage

This example publishes the REST API index with a movable `dev` tag and a commit SHA tag. Supply the public key as PEM in `DIOPTRA_PUBLIC_KEY` and the private key as PEM in the `DIOPTRA_PRIVATE_KEY` secret.

```yaml
- name: Publish the REST API index
  id: index
  uses: ./.github/actions/publish-image-index
  with:
    service: restapi
    tags: dev
    sha-tag: ${{ github.sha }}
    public-key: ${{ vars.DIOPTRA_PUBLIC_KEY }}
    private-key: ${{ secrets.DIOPTRA_PRIVATE_KEY }}
```

| Input | Required | Meaning |
| --- | --- | --- |
| `service` | Yes | Dioptra service whose platform digests the action combines. |
| `tags` | No | Newline-separated list of movable index tags. The default publishes the index by digest. |
| `sha-tag` | No | The full 40- or 64-character lowercase hexadecimal commit SHA to apply if it is absent. |
| `public-key` | Yes | PEM content of the public key trusted to verify the index signature. |
| `private-key` | Yes | PEM content of the private key used to sign the index. |
| `owner` | No | GitHub login that owns the image repository. Defaults to `github.repository_owner` and is lowercased in the GHCR name. |
| `dry-run` | No | Set to `true` to preview without publishing or signing. Defaults to `false`. |

## Outputs

| Output | Value |
| --- | --- |
| `digest` | The published index digest, or the computed digest in a dry run. |
| `ref` | The full GHCR image reference qualified by `digest`. |

## Requirements

- Check out the repository at the workflow's revision in the workspace root. The action uses the registry script and the tool setup actions from that checkout.
- Log in to GHCR before invoking the action. The job needs permission to publish to `ghcr.io/<owner>/dioptra/<service>` and read the platform manifests.
- Upload the same run's platform digests in `platform-digest-<service>-*` artifacts, with distinct filenames after download. Each file contains a full SHA-256 digest. [Build platform image](../build-platform-image/README.md)
- Serialize jobs that can apply the same commit SHA tag to the same service. Reading the tag and applying it are separate registry operations.
- For local script use, supply uv 0.13.12 or later, Python 3.11 or later and Docker Buildx 0.39.0 or later. The action sets up uv, Python and Buildx.
- Commit SHA tagging also uses Cosign 2.6.6 or later and, when writing, crane 0.20.7 or later. The action installs those tools through the shared setup actions. [Set up Cosign](../setup-cosign/README.md), [Set up crane](../setup-crane/README.md)

## Publication and verification

Buildx previews the index from platform digests sorted by filename, then publishes it at the requested movable tags or at the preview's digest. The action reads the digest from Buildx's publication metadata and checks that a digest-only publication matches the preview.

The FIPS signing action signs the published digest. After signing, the action applies `sha-tag` when supplied and absent. If that tag already points to a different digest, the action reports `kept` and leaves the tag in place. The action uploads a one-entry JSON object mapping the service to the published digest in the `index-digest-<service>` artifact, retained for one day.

Index publication, signing and commit SHA tagging each get up to three attempts. The action waits two seconds before the second attempt and four seconds before the third. Errors in the supplied platform digests or tags fail before publication.

## Local checks

The `push` dry run prints the planned Buildx command and reports the preview's digest and reference. It reads the existing platform manifests and creates no digest mapping file. An action dry run skips signing and uploading the artifact. If you supply `sha-tag` in that mode, the tag preview still requires a signed index at the preview digest.

Run this example from the repository root after saving REST API platform digests to separate files in `platform-digests/`. Use digests whose manifests can be read from `ghcr.io/usnistgov/dioptra/restapi`.

```bash
uv run --no-project --script .github/actions/publish-image-index/publish.py push \
  --owner usnistgov --service restapi --platform-digests platform-digests \
  --digest-file index-digest/restapi.json --dry-run
```

Run local tests with substituted Buildx and registry commands.

```bash
uv run --locked --group dev python -m pytest -q .github/actions/publish-image-index/test_publish.py
```
