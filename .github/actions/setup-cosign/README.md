# Set up Cosign

Select the Cosign release shared by Dioptra image signing and verification. By default, the action uses the Sigstore installer to install the verification binary on `PATH`.

## Usage

Run the action after checking out the Dioptra workflow source. Use its default settings to verify images with Cosign.

```yaml
- uses: ./.github/actions/setup-cosign
```

To build a FIPS signing binary, read the settings and pass the outputs to the signing action.

```yaml
- uses: ./.github/actions/setup-cosign
  id: cosign
  with:
    install: "false"
```

## Input

| Input | Meaning |
| --- | --- |
| `install` | Set to `"true"` to install Cosign or `"false"` to return the settings alone. Defaults to `"true"`. |

## Outputs

| Output | Meaning |
| --- | --- |
| `cosign-release` | Cosign release to install or build from source. |
| `go-version` | Go toolchain used to build Cosign for FIPS signing. |
| `gofips140-version` | Frozen Go Cryptographic Module version for the FIPS build. |

The action selects a specific Cosign release so signing and verification use the same release. When changing the selection, verify the FIPS build and signing path and check that the released binary verifies image signatures.
