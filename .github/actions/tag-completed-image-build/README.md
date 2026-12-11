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
# Tag completed image build

Assign an immutable build number to one set of seven signed Dioptra image indexes in GHCR. The action verifies the numbered tags and moves the aliases that the completed build qualifies for.

## Usage

Pass the exact package version, a JSON object mapping every service to its signed index digest, and the start time of the run that built the indexes. This example reads the trusted public key in PEM format from the `DIOPTRA_PUBLIC_KEY` repository variable.

```yaml
- uses: ./.github/actions/tag-completed-image-build
  id: completion
  with:
    version: ${{ steps.build-metadata.outputs.version }}
    digests: ${{ steps.build-metadata.outputs.digests }}
    started-at: ${{ steps.build-metadata.outputs.started-at }}
    public-key: ${{ vars.DIOPTRA_PUBLIC_KEY }}
    dry-run: "true"
```

The example previews the operation. Set `dry-run` to `false` or omit it to apply tags.

## Inputs

| Input | Required | Meaning |
| --- | --- | --- |
| `version` | Yes | Exact package version as spelled in Git, such as `1.2.4` or `1.3.0dev1`. |
| `digests` | Yes | JSON object with one full `sha256:` index digest for each of the seven [services](../../scripts/docs/registry-reference.md#service). |
| `started-at` | Yes | Start time of the run that built these indexes, such as `2026-12-09T13:00:00Z`. Use ISO 8601 with a UTC offset of zero. |
| `owner` | No | GitHub login of the account that owns the GHCR repositories. Defaults to `github.repository_owner`. |
| `public-key` | Yes | PEM content of the public key trusted to verify the images. |
| `dry-run` | No | `true` verifies and previews registry writes. The default is `false`. |

## Outputs

| Output | Meaning |
| --- | --- |
| `result` | `new` when the action assigns a number, `reused` when it reuses an existing number for the submitted digests, or `refused` when the run started before the latest complete build and has no number to reuse. |
| `build-number` | Selected build number. A refusal returns an empty string. |
| `new-build` | `true` exactly when `result` is `new`. In a dry run this describes the proposed result. |

## Requirements

- A trusted checkout in `GITHUB_WORKSPACE` containing this action, the shared installer actions and the [registry CLI](../../scripts/docs/registry-reference.md).
- The seven signed indexes available in their service repositories in GHCR.
- Network access to GHCR, Sigstore and the package sources used for tool installation.
- A GHCR login with write access to all seven service repositories before running the action with writes enabled.
- Exclusive access for tag writes across the service repositories for the duration of the action. Concurrent invocations can otherwise select the same build number or move an alias between verification requests.

The action sets up Python 3.11 and uv and uses the [shared Cosign installer](../setup-cosign/README.md). When writes are enabled, it also uses the [shared crane installer](../setup-crane/README.md), which sets up Go and installs crane.

Direct script invocations require Python 3.11 or later, uv 0.13.12 or later, and Cosign 2.6.6 or later on `PATH`. Direct invocations that write also require crane 0.20.7 or later on `PATH`. A dry run uses anonymous registry reads and can run without crane or a GHCR login.

## Tag selection

1. Read the registry inventory and require exactly one digest per registered service.
2. Reuse the number when a numbered tag already points to a submitted digest. If an existing tag for that number names a different digest on another service, fail before changing tags.
3. For an unnumbered build, compare its run start time with the latest creation timestamp across the platforms of the highest numbered complete build of that version. Return `refused` without changing tags if the candidate started earlier.
4. Assign one greater than the highest number on any service when a number is needed. The first number is 1. Partial tagging consumes the number for that set of digests.
5. Apply the numbered tag across all services through the registry CLI, which verifies the signed indexes and their tags.
6. Move the exact-version alias when this is the highest numbered complete build of the version. For stable versions, move `X.Y`, `X` and `latest` only where the version is highest among complete stable builds in that minor series, major series or across all versions, respectively.

## Failure behavior

A refusal exits successfully with `result` set to `refused`. Invalid input, registry errors and signature verification failures produce a nonzero exit status. A failure during a write can leave some tags in place. Repeat the operation with the same digests and run start time to reuse the number and finish applying its tags. If another build of the same version has completed with a higher number, repairing the older build preserves the aliases of the higher build.

After a successful write, the action checks the tag immediately. If GHCR still returns the previous digest or explicitly reports that the manifest is missing, the action checks again every five seconds for up to five minutes. The job log reports the read count and elapsed time. A timeout also reports the expected digest and the last observed state.

## Local checks

Run the focused tests from the repository root. They substitute the registry CLI.

```bash
uv run --locked --group dev python -m pytest -q \
  .github/actions/tag-completed-image-build/test_complete.py
```

To verify and preview against GHCR, supply a file containing the seven signed index digests and set the version and start time to those of the build being checked.

```bash
uv run --no-project --script .github/actions/tag-completed-image-build/complete.py \
  --registry-script .github/scripts/registry.py --owner usnistgov \
  --version 1.2.4 --digests "$(cat digests.json)" \
  --started-at 2026-12-09T13:00:00Z --public-key keys/dioptra.pub --dry-run
```

The script reports the disposition of each proposed tag on standard error. Its result on standard output is a JSON object containing the three output values as strings.
