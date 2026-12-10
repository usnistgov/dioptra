# How to Import a Historical Build

Use this guide to assign `<version>-build1` to the seven existing service images for a stable release or development snapshot published before numbered builds. Once those tags verify, the next release index update can include the build.

-   [Prerequisites](#prerequisites)
-   [Step 1: Retrieve the Image Index Digests](#step-1-retrieve-the-image-index-digests)
-   [Step 2: Assemble the Digest File](#step-2-assemble-the-digest-file)
-   [Step 3: Preview the Tags](#step-3-preview-the-tags)
-   [Step 4: Apply and Verify the Tags](#step-4-apply-and-verify-the-tags)
-   [If Tagging Was Interrupted](#if-tagging-was-interrupted)

## Prerequisites

-   A local Dioptra checkout.
-   uv installed.
-   jq installed.
-   The GitHub CLI (`gh`) installed.
-   An authenticated GitHub CLI session.
-   Access to run workflows in `usnistgov/dioptra`.
-   Access to read workflow logs in `usnistgov/dioptra`.
-   `packages: write` permission for the import workflow token.
-   The exact package version tag on all seven service images.
-   No numbered tags for that package version on any service image.

Run the commands in the same shell from the checkout root.

## Step 1: Retrieve the Image Index Digests

Set `RELEASE_VERSION` to the Git release tag you are importing. The following command looks up that exact package version tag in each service’s GHCR repository and saves one registry response per line.

```sh
RELEASE_VERSION=1.2.4
for service in nginx mlflow-tracking restapi pytorch-cpu tensorflow2-cpu \
               pytorch-gpu tensorflow2-gpu; do
    uv run --script .github/scripts/registry.py resolve --owner usnistgov "$service" "$RELEASE_VERSION" || break
done > "$RELEASE_VERSION-images.jsonl"
```

Each response contains the repository name and the digest of its complete image index. If a lookup fails, rerun this step after resolving the error.

## Step 2: Assemble the Digest File

The import workflow expects a JSON object mapping short service names to digests. Use jq to build it from the saved responses. This command displays the result and saves the same JSON for both the preview and the import.

```sh
DIGEST_FILE="$RELEASE_VERSION-digests.json"
jq --slurp --sort-keys '
    map({key: (.service_image | split("/") | last), value: .digest}) | from_entries
' "$RELEASE_VERSION-images.jsonl" | tee "$DIGEST_FILE"
```

The output should contain all seven services, as in this example for `1.2.4`.

```json
{
  "mlflow-tracking": "sha256:12bc6ae6dc4805476b07c5314e8f87c3149f2c62dcecdbb04c14b344b6ef99f8",
  "nginx": "sha256:c530653a54860ec9d25c57299b74524e555b85009eb9baedf89ea286580d066d",
  "pytorch-cpu": "sha256:d8176a64f46a9f8a2c1912a337b085290b8a4693966f035ef906d0530fe1e4ef",
  "pytorch-gpu": "sha256:f75a102a56ee4c9b0185234194de2b35acc64b2a17b93d4a2571fd86f9f1499f",
  "restapi": "sha256:b921ea8e69022579277eb70c5491f3a5cd36c910d6daa79c1d37e6e973c48c2e",
  "tensorflow2-cpu": "sha256:0fa4bb8683b27ca736796583f6f29bd8e40bb7ea53f01f6d3b9470a6b9af6df3",
  "tensorflow2-gpu": "sha256:a52a17217281dac313003004adaa075c9a45029ee7fdbe185a8f56b0182eb85f"
}
```

## Step 3: Preview the Tags

Run a preview to check that the signed images match the saved digests and the Git release commit before writing any tags to GHCR. The workflow reads its `digests` input from the file you just created.

```sh
gh workflow run import-historical-build.yml --repo usnistgov/dioptra --ref main \
    -f version="$RELEASE_VERSION" -F "digests=@$DIGEST_FILE" -f dry_run=true
```

The command starts the run and returns to the shell. List the workflow runs to find your preview and its status. If the dispatch printed a run URL, its final number is the run ID. Otherwise, use the start time to identify your run.

```sh
gh run list --repo usnistgov/dioptra --workflow import-historical-build.yml --branch main
```

If the preview is still running, repeat the list command. Once it succeeds, replace `PREVIEW_RUN_ID` below with its numeric ID. Check that the seven `Would tag` lines name the intended version and show the digests saved for those services.

```sh
gh run view PREVIEW_RUN_ID --repo usnistgov/dioptra --log | grep -F 'Would tag '
```

## Step 4: Apply and Verify the Tags

Apply the tags using the same version and digest file you previewed. Setting `dry_run=false` writes the numbered tags to GHCR.

```sh
gh workflow run import-historical-build.yml --repo usnistgov/dioptra --ref main \
    -f version="$RELEASE_VERSION" -F "digests=@$DIGEST_FILE" -f dry_run=false
```

Use the run list from Step 3 to follow this new run. When it succeeds, use its numeric ID in place of `IMPORT_RUN_ID` to display the confirmation.

```sh
gh run view IMPORT_RUN_ID --repo usnistgov/dioptra --log | grep -F 'Verified completed build'
```

`Verified completed build 1.2.4-build1 against all supplied digests.` confirms that all seven numbered tags for the example release match the file and their signatures verify.

## If Tagging Was Interrupted

Inspect the numbered tags for build 1. For the tools needed to run this check locally, see the [registry command requirements](../../.github/scripts/docs/registry-reference.md#requirements).

```sh
uv run --script .github/scripts/registry.py classify --owner usnistgov "$RELEASE_VERSION" \
    --build 1 --public-key keys/dioptra.pub
```

If `complete` is `true` and the seven digests match your file, the import is complete. If `highest_build` is zero, fix the reported failure and retry. An incomplete build with existing numbered tags prevents a retry. Use `missing` and `signature_failures` to identify the affected services.

For local previews and the script’s error messages, see the [historical build import command reference](../../.github/scripts/docs/import-historical-build.md).
