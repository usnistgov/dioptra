# import_historical_build.py

Verify the seven service images for a historical Dioptra release and preview or apply their first numbered tag, `<version>-build1`.

## Syntax

```text
uv run --no-project --script .github/scripts/import_historical_build.py \
  --version VERSION --digests JSON --registry-script PATH --owner OWNER --public-key PATH [--apply]
```

Run the command from the Dioptra repository root. Uppercase words stand for caller-supplied values. Square brackets mark the optional switch.

## Requirements

-   Python 3.11 or later and uv 0.13.12 or later.
-   Git 2.2.0 or later on `PATH` and a local checkout containing the Git release tag.
-   The [registry verification requirements](registry-reference.md#requirements), including access to GHCR and Sigstore.
-   With `--apply`, crane 0.20.7 or later on `PATH` and Docker credentials with write access to all seven GHCR service repositories.
-   With `--apply`, exclusive access to assign numbered tags for the version during the import.

## Options

### --version VERSION

Required. The exact package version from the Git release tag, such as `1.2.4` or `1.3.0dev1`. The command stops if any service already has a numbered tag for this version.

### --digests JSON

Required. Pass a JSON object with one entry for each of the seven [service names](registry-reference.md#service). Each value is the digest of the service’s complete image index, written as `sha256:` followed by 64 lowercase hexadecimal digits. Each exact version tag must resolve to its supplied digest.

### --registry-script PATH

Required. Path to the [registry command](registry-reference.md) used to inspect, verify, and tag the images. From the repository root, use `.github/scripts/registry.py`.

### --owner OWNER

Required. GitHub login of the account that owns the image repositories. The importer passes this value to the registry CLI for all operations.

### --public-key PATH

Required. Path to the trusted public key for verifying Dioptra image signatures. From the repository root, use `keys/dioptra.pub`.

### --apply

Write the numbered tags to GHCR after all seven images pass verification. By default, the command verifies the images and previews the tags.

### -h, --help

Print usage information and exit.

## Examples

Preview the import for `1.2.4` using the seven expected index digests saved as a JSON object in `release-digests.json`.

```bash
uv run --no-project --script .github/scripts/import_historical_build.py \
  --version 1.2.4 --digests "$(cat release-digests.json)" \
  --registry-script .github/scripts/registry.py --owner usnistgov --public-key keys/dioptra.pub
```

## Output and Exit Status

The command reports verification progress on standard output. It checks signatures through both the exact version tag and the supplied digest and compares each platform’s revision with the Git release tag’s commit. A successful preview then prints one line per proposed tag, as shown here for `restapi`.

```text
Would tag restapi:1.2.4-build1 at sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e
```

With `--apply`, the command reports each tag as it writes and verifies it. The final `Verified completed build` message confirms that all seven numbered tags have valid signatures and match the supplied digests.

| Exit status | Meaning |
| --- | --- |
| 0 | The preview or import succeeded, or the command displayed help. |
| 1 | The import failed. Standard error gives the reason, such as a malformed digest, an existing numbered tag, or a digest mismatch. |
| 2 | The command line is invalid. Standard error shows the usage and argument error. |

If verification fails before tagging begins, the command leaves all tags untouched. If it fails after tagging begins, tags already written remain in GHCR and prevent another import. The [registry `classify` command](registry-reference.md#classify) identifies services missing the tag and checks signatures once all seven tags exist.
