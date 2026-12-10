# Update release indexes

Generate the stable and development release indexes from signed Dioptra service images and report what each publication host is missing. The action writes local JSON files for a publishing workflow to use. All registry and publication host requests are read-only.

## Usage

Run the action after checking out the trusted Dioptra source. This example generates both files under `release-indexes/` in the runner workspace. Set `DIOPTRA_PUBLIC_KEY` to the trusted public key in PEM format. Set `DOCS_SITE_URL` when you want to compare the generated files with a documentation site.

```yaml
- name: Generate release indexes
  id: indexes
  uses: ./.github/actions/update-release-indexes
  with:
    output-dir: release-indexes
    public-key: ${{ vars.DIOPTRA_PUBLIC_KEY }}
    site-url: ${{ vars.DOCS_SITE_URL }}
```

| Input | Required | Meaning |
| --- | --- | --- |
| `output-dir` | Yes | Directory for `stable.json` and `development.json`. A relative path starts at the working directory. Use a separate directory for each concurrent invocation. |
| `owner` | No | GitHub login of the account that owns the GHCR repositories. Defaults to `github.repository_owner`. |
| `repository` | No | GitHub repository in `OWNER/NAME` form. The action reads from its `release-indexes` release and uses the repository URL as the index source. Defaults to `github.repository`. |
| `site-url` | No | HTTPS base URL of the documentation site. The action reads `<site-url>/release-indexes`. Supply the base URL without a query or fragment. When empty, the action skips that comparison. |
| `public-key` | Yes | PEM content of the public key trusted to verify the service images. |
| `dry-run` | No | Set to `true` to perform discovery, verification and comparison and report the intended paths without writing either index. Defaults to `false`. |
| `full-rebuild` | No | Set to `true` to verify every numbered build and reconstruct records from the registry. Defaults to `false`. |

## Requirements

- A trusted checkout containing this action and the [registry CLI](../../scripts/docs/registry-reference.md).
- Anonymous HTTPS access to GHCR, Sigstore, GitHub Release downloads and their redirect destinations. If you set `site-url`, the action also needs access to that site.
- A writable Cosign trust cache and, for generation, a writable output directory.
- For local use, uv 0.13.12 or later, Python 3.11 or later and Cosign 2.6.6 or later on `PATH`. The action sets up uv and Python and installs Cosign through the [shared setup action](../setup-cosign/README.md). The scripts declare HTTPX 0.28 or later and Pydantic 2.0 or later through inline metadata.

## Outputs

The usage example gives the action step the ID `indexes`. A later workflow step can read an output by name, for example `${{ steps.indexes.outputs.stable-file }}`.

| Output | Value |
| --- | --- |
| `stable-file` | Absolute path to the generated `stable.json`. |
| `development-file` | Absolute path to the generated `development.json`. |
| `site-status` | JSON string comparing each channel's file on the documentation site with the generated index. Empty when `site-url` is empty. |
| `release-status` | JSON string comparing each channel's GitHub Release asset with the generated index. |

In a dry run, the two path outputs give the intended file locations.

For example, `site-status` contains the following JSON when the documentation site's stable index lacks build `1.2.4-build2` and its development index is current.

```json
{
  "stable": {"status": "outdated", "missing_builds": ["1.2.4-build2"]},
  "development": {"status": "current", "missing_builds": []}
}
```

For each channel, `missing_builds` lists build tags present in the generated index and absent from that host. When `site-url` is set, read the site's stable channel status with `${{ fromJSON(steps.indexes.outputs.site-status).stable.status }}`.

| Status | Meaning |
| --- | --- |
| `current` | The published file matches the generated index. |
| `outdated` | The published file needs updating. It can contain every build and still differ in its maintenance fields. |
| `missing` | The host has no file for this channel. Publish the generated file even if `missing_builds` is empty. |
| `unavailable` | During a full rebuild, the action could not read or validate this host's file. Its missing builds are unknown (`null`). Check the published file before replacing it. An ordinary update fails if it cannot read or validate an existing file. |

## Release index format

This example shows how a completed historical build would appear after its numbered tags pass verification.

```json
{
  "format_version": 1,
  "channel": "stable",
  "source": "https://github.com/usnistgov/dioptra",
  "versions": [
    {
      "version": "1.2.4",
      "maintained": true,
      "superseded_by": null,
      "latest_build": 1,
      "builds": {
        "1": {
          "tag": "1.2.4-build1",
          "revision": "93266a850ed1c7e17b140eedf6dfb2468ff2c02c",
          "created": "2026-11-26T00:12:45.376Z",
          "images": {
            "mlflow-tracking": "ghcr.io/usnistgov/dioptra/mlflow-tracking@sha256:12bc6ae6dc4805476b07c5314e8f87c3149f2c62dcecdbb04c14b344b6ef99f8",
            "nginx": "ghcr.io/usnistgov/dioptra/nginx@sha256:c530653a54860ec9d25c57299b74524e555b85009eb9baedf89ea286580d066d",
            "pytorch-cpu": "ghcr.io/usnistgov/dioptra/pytorch-cpu@sha256:d8176a64f46a9f8a2c1912a337b085290b8a4693966f035ef906d0530fe1e4ef",
            "pytorch-gpu": "ghcr.io/usnistgov/dioptra/pytorch-gpu@sha256:f75a102a56ee4c9b0185234194de2b35acc64b2a17b93d4a2571fd86f9f1499f",
            "restapi": "ghcr.io/usnistgov/dioptra/restapi@sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e",
            "tensorflow2-cpu": "ghcr.io/usnistgov/dioptra/tensorflow2-cpu@sha256:0fa4bb8683b27ca736796583f6f29bd8e40bb7ea53f01f6d3b9470a6b9af6df3",
            "tensorflow2-gpu": "ghcr.io/usnistgov/dioptra/tensorflow2-gpu@sha256:a52a17217281dac313003004adaa075c9a45029ee7fdbe185a8f56b0182eb85f"
          }
        }
      }
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `format_version` | Integer identifying the file format. This reference describes version 1. |
| `channel` | Release channel, either `stable` or `development`. |
| `source` | GitHub URL derived from `repository`. Published indexes must match this URL for their build records to be reused. |
| `versions` | One entry per package version with completed builds, newest version first. An empty channel has `"versions": []`. |
| `version` | Package version in registry tag spelling, `X.Y.Z` for stable releases and `X.Y.ZdevN` for development snapshots. |
| `maintained` | True only for the highest stable version. Development snapshots receive no maintenance builds. |
| `superseded_by` | Next higher stable version. The maintained stable version and all development snapshots have a null successor. |
| `latest_build` | Highest completed build number for this version. For a superseded stable version, this is its final build. |
| `builds` | Completed records keyed by positive build number. JSON keys are decimal strings and may have gaps. With builds `"2"` and `"10"`, the latest is 10. |
| `tag` | The numbered tag verified on every service when this build entered the index. A version awaiting historical tagging has no published build record. |
| `revision` | Full Git commit shared by all service images and platforms in the build. |
| `created` | Latest platform creation time across all service images, taken from the OCI creation labels and expressed in UTC with a trailing `Z`. |
| `images` | Seven service names, each mapped to the digest-pinned reference for its complete image index. Use every service from the same build record. |

## Troubleshooting

- If an expected build is absent, check standard error for its numbered tag. An `Excluded` message identifies services missing the tag or failing signature verification. A `No numbered` message means the exact package version exists but no service has its build 1 tag. To check a specific build, use the registry CLI's [classify command](../../scripts/docs/registry-reference.md#classify) with the same public key.
- If the action reports conflicting build records or says a rebuild would drop a published build, compare that tag in the published indexes with the registry's classification. Resolve the discrepancy before publishing a replacement.

## Local checks

### Dry run

Preview generation from the Dioptra repository root. The script supplied with `--registry-script` provides the `list-tags`, `classify` and `labels` commands and their [JSON results](../../scripts/docs/registry-reference.md).

```bash
uv run --script .github/actions/update-release-indexes/update.py \
  --registry-script .github/scripts/registry.py --owner usnistgov \
  --repository usnistgov/dioptra --site-url https://pages.nist.gov/dioptra \
  --output-dir release-indexes --public-key keys/dioptra.pub --dry-run
```

This example shows standard output for a checkout at `/work/dioptra` when only the documentation site's stable index needs updating.

```json
{
  "files": {
    "stable": "/work/dioptra/release-indexes/stable.json",
    "development": "/work/dioptra/release-indexes/development.json"
  },
  "hosts": {
    "site": {
      "stable": {"status": "outdated", "missing_builds": ["1.2.4-build2"]},
      "development": {"status": "current", "missing_builds": []}
    },
    "release": {
      "stable": {"status": "current", "missing_builds": []},
      "development": {"status": "current", "missing_builds": []}
    }
  }
}
```

### Local tests

```bash
uv run --locked --group dev python -m pytest -q \
  .github/actions/update-release-indexes/tests .github/scripts/tests
```
