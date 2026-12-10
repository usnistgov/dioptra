# registry.py

Use `registry.py` from a workflow or a local Dioptra checkout to discover numbered image builds in GHCR, inspect and verify their indexes, or apply a tag to a signed index.

## Syntax

```text
uv run --script .github/scripts/registry.py COMMAND --owner OWNER [ARGUMENTS]
```

Run the examples from the Dioptra repository root. Uppercase words stand for caller-supplied values. Square brackets enclose optional arguments. With HTTPX installed, you can also run the script with Python.

## Requirements

- Python 3.11 or later with HTTPX 0.28 or later.
- HTTPS access to GHCR for anonymous pulls, including blob downloads.
- For `verify`, `classify` and `tag`, Cosign 2.6.6 or later on `PATH`, a readable Dioptra public key, Sigstore network access and a writable Cosign trust cache.
- For `tag` without `--dry-run`, crane 0.20.7 or later on `PATH` and Docker credentials with write access to the service repository in GHCR.

## Command Summary

| Command | Description |
| --- | --- |
| [list-tags](#list-tags) | Lists numbered tags for each service. |
| [resolve](#resolve) | Returns an image index digest. |
| [labels](#labels) | Reads the release labels for each platform in an index. |
| [verify](#verify) | Verifies the signature on a tag or digest. |
| [classify](#classify) | Checks build completeness and reports the highest observed build number. |
| [tag](#tag) | Applies a tag to a signed index and verifies the result. |

## Arguments

### SERVICE

Selects a repository under `ghcr.io/<owner>/dioptra/`. The `--owner` option supplies the owner. The service names are `nginx`, `mlflow-tracking`, `restapi`, `pytorch-cpu`, `tensorflow2-cpu`, `pytorch-gpu` and `tensorflow2-gpu`.

### REFERENCE

Identifies an image index in the service repository by tag or by its full `sha256:` digest.

### VERSION

Identifies an exact package version. Stable versions use `X.Y.Z`, such as `1.2.4`. Development versions use `X.Y.ZdevN`, such as `1.3.0dev1`.

## Common Options

### --owner OWNER

Required for every subcommand. Supply the GitHub login of the account that owns the GHCR repositories. Use 1 to 39 ASCII letters, digits or hyphens, starting with a letter or digit. The command lowercases the login when it builds repository names.

### --public-key PATH

Required for `verify`, `classify` and `tag`, including dry runs. Supply the path to the public key trusted to verify Dioptra image signatures. Relative paths are resolved from the current working directory. From the Dioptra repository root, use `--public-key keys/dioptra.pub`.

### --help

Displays help for the script or the selected command and exits.

## list-tags

Lists numbered build tags across all seven services.

### Syntax

```text
list-tags --owner OWNER [--version VERSION]
```

### Options

#### --version VERSION

Limits results to one exact package version. Omitting this option includes all package versions.

### Output and Exit Status

The `tags` object contains one array per service. Build numbers within each version are sorted numerically. The `repositories` object maps each service to its full repository name in GHCR. The `exact_versions` array lists exact package version tags seen on at least one service, including versions without numbered tags. In this example, six repositories have a tag for build 2 and the GPU image for PyTorch has no numbered tag for the selected version.

```json
{
  "exact_versions": ["1.2.4"],
  "repositories": {
    "nginx": "ghcr.io/usnistgov/dioptra/nginx",
    "mlflow-tracking": "ghcr.io/usnistgov/dioptra/mlflow-tracking",
    "restapi": "ghcr.io/usnistgov/dioptra/restapi",
    "pytorch-cpu": "ghcr.io/usnistgov/dioptra/pytorch-cpu",
    "tensorflow2-cpu": "ghcr.io/usnistgov/dioptra/tensorflow2-cpu",
    "pytorch-gpu": "ghcr.io/usnistgov/dioptra/pytorch-gpu",
    "tensorflow2-gpu": "ghcr.io/usnistgov/dioptra/tensorflow2-gpu"
  },
  "tags": {
    "nginx": ["1.2.4-build2"],
    "mlflow-tracking": ["1.2.4-build2"],
    "restapi": ["1.2.4-build2"],
    "pytorch-cpu": ["1.2.4-build2"],
    "tensorflow2-cpu": ["1.2.4-build2"],
    "pytorch-gpu": [],
    "tensorflow2-gpu": ["1.2.4-build2"]
  }
}
```

## resolve

Resolves a reference to the digest of the complete OCI image index or Docker manifest list.

### Syntax

```text
resolve SERVICE REFERENCE --owner OWNER
```

### Output and Exit Status

`service_image` names the repository, `reference` repeats the requested tag or digest, and `digest` identifies the index returned by GHCR.

```json
{
  "service_image": "ghcr.io/usnistgov/dioptra/restapi",
  "reference": "1.2.4",
  "digest": "sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e"
}
```

## labels

Reads the revision, creation time and package version from each platform image in an index. BuildKit attestations are skipped.

### Syntax

```text
labels SERVICE REFERENCE --owner OWNER
```

### Output and Exit Status

`digest` identifies the complete index. Each entry in `platforms` pairs a platform with its own OCI image labels. Creation times can differ between platforms. A missing required label fails the command.

```json
{
  "digest": "sha256:95328eb94f470617420f2fcc9f8bec4cd4af2e2c0a33fbfb5e4dca83da66d038",
  "platforms": [
    {
      "platform": {"architecture": "amd64", "os": "linux"},
      "labels": {
        "org.opencontainers.image.revision": "d28451cb0027fd07aa1cda7c52a0e891be4a6030",
        "org.opencontainers.image.created": "2026-02-19T03:16:07.576Z",
        "org.opencontainers.image.version": "1.1.0"
      }
    }
  ]
}
```

## verify

Verifies the image signature through the supplied reference. For a tag, the signed digest must match the index read through that tag.

### Syntax

```text
verify SERVICE REFERENCE --owner OWNER --public-key PATH
```

### Examples

```bash
uv run --script .github/scripts/registry.py verify restapi 1.2.4 \
  --owner usnistgov --public-key keys/dioptra.pub
```

### Output and Exit Status

Success returns the same fields as [resolve](#resolve), with `digest` identifying the verified index. A failed signature check returns status 1.

```json
{
  "service_image": "ghcr.io/usnistgov/dioptra/restapi",
  "reference": "1.2.4",
  "digest": "sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e"
}
```

## classify

Checks which numbered builds of a package version are complete. A complete build has the same tag on all seven services and a verified signature for each service's index.

### Syntax

```text
classify VERSION --owner OWNER --public-key PATH [--build NUMBER]
```

### Options

#### --build NUMBER

Checks only the specified positive build number, including a number absent from every service. By default, the command classifies every observed build for the version in numeric order.

### Examples

```bash
uv run --script .github/scripts/registry.py classify 1.2.4 --build 2 \
  --owner usnistgov --public-key keys/dioptra.pub
```

### Output and Exit Status

The [list-tags example](#list-tags) would yield this classification for build 2.

```json
{
  "version": "1.2.4",
  "highest_build": 2,
  "builds": [
    {
      "tag": "1.2.4-build2",
      "number": 2,
      "complete": false,
      "missing": ["pytorch-gpu"],
      "digests": {},
      "signature_failures": {}
    }
  ]
}
```

`highest_build` counts numbered tags found on any service, including partial builds and builds outside the `--build` selection. It is zero if the version has no numbered tags.

`missing` lists the services that lack the tag. Once all seven tags exist, `digests` maps each service name to its index digest, and `signature_failures` maps each service that failed verification to a diagnostic. An incomplete build returns status 0 with `complete` set to `false`. A registry or tool error that prevents classification returns status 1.

## tag

Applies a tag to an existing signed index in the same service repository. A numbered build tag is immutable. A moving alias, such as an exact package version, can be updated.

### Syntax

```text
tag SERVICE DIGEST TAG --owner OWNER --public-key PATH [--dry-run] [--keep-existing]
```

### Arguments

#### DIGEST

The complete SHA-256 digest of the source index, including the `sha256:` prefix.

#### TAG

The destination tag name within the selected service repository.

### Options

#### --dry-run

Checks the source signature and the existing destination using anonymous reads.

#### --keep-existing

Preserve a non-numbered destination tag that already points to a different digest. The command still verifies the source. An existing conflict reports `kept` with the destination's current digest. The command still rejects a conflicting numbered build tag.

### Examples

This command previews a tag on the index published as `restapi:1.2.4`.

```bash
uv run --script .github/scripts/registry.py tag restapi \
  sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e \
  1.2.4-build1 --owner usnistgov --public-key keys/dioptra.pub --dry-run
```

This command previews an immutable commit SHA tag. If it already identifies another index, the command reports its existing digest.

```bash
uv run --script .github/scripts/registry.py tag restapi \
  sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e \
  93266a850ed1c7e17b140eedf6dfb2468ff2c02c --owner usnistgov \
  --public-key keys/dioptra.pub --keep-existing --dry-run
```

### Output and Exit Status

```json
{
  "service_image": "ghcr.io/usnistgov/dioptra/restapi",
  "tag": "1.2.4-build1",
  "digest": "sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e",
  "action": "would_tag"
}
```

| Action | Meaning |
| --- | --- |
| `would_tag` | The dry run found that the destination would be created or moved. |
| `tagged` | The command wrote the tag, confirmed its digest, and verified the signature through the new name. |
| `unchanged` | The destination already had the requested digest and its signature verified. |
| `kept` | With `--keep-existing`, the destination pointed to a different digest. The `existing_digest` field gives that digest, while `digest` identifies the requested source. |

A failure after a write can leave the tag present. Retry with the same digest. Workflows must serialize writers to the same tag because reading its current digest and writing the tag are separate registry operations.

## Output and Exit Status

| Status | Output |
| --- | --- |
| 0 | The command writes one JSON result to standard output. With `--help`, it prints usage text instead. |
| 1 | The command writes one JSON object with an `error` string to standard error. |
| 2 | Invalid arguments produce usage information on standard error. |

Redirect standard output to save a successful result as a file. A missing executable produces a diagnostic like this one on standard error.

```json
{"error": "verify requires cosign on PATH"}
```

## Local Tests

Run the focused tests from the repository root. They substitute the registry HTTP responses and external commands.

```bash
uv run --locked --group dev python -m pytest -q .github/scripts/tests
```
