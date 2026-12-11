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
# release_version.py

Determine whether the working copy's project version calls for a release or a maintenance image build. The command reads `pyproject.toml` and local Git tags.

## Syntax

```text
uv run --no-project --script .github/scripts/release_version.py [--repo PATH] {release|maintenance} [OPTIONS]
```

Square brackets mark optional elements. Braces enclose the choice of subcommand. Uppercase words stand for caller-supplied values. Each subcommand's syntax shows its required options.

## Requirements

- Python 3.11 or later.
- uv 0.13.12 or later.
- Git 2.15.4 or later on `PATH`.
- A local Dioptra checkout with full history and current release tags.
- A PEP 440 version string in `[project].version` in the checkout's `pyproject.toml`.

## Command Summary

| Command | Purpose |
| --- | --- |
| [`release`](#release) | Determine whether a branch version should be published. |
| [`maintenance`](#maintenance) | Determine whether `main` can build maintenance images for the latest stable release. |

## Common Options

### --repo PATH

Select the repository root. The default is the current directory. Put this option before the subcommand. A relative path resolves from the current directory.

### -h, --help

Display usage information and exit. Put this option after a subcommand to view its usage.

## release

Compare the project version with applicable Git tags in PEP 440 order. `main` considers stable tags in `X.Y.Z` form. `dev` considers all PEP 440 tags.

### Syntax

```text
uv run --no-project --script .github/scripts/release_version.py [--repo PATH] release --branch BRANCH
```

### Options

#### --branch BRANCH

Required. Select the branch rules. Use `main` for a stable version in `X.Y.Z` form or `dev` for a development version in `X.Y.ZdevN` form.

### Examples

Evaluate a development version from the root of the `dev` checkout.

```bash
uv run --no-project --script .github/scripts/release_version.py release --branch dev
```

### Output and Exit Status

```json
{
  "decision": "none",
  "reason": "1.3.0dev1 equals existing tag 1.3.0dev1",
  "version": "1.3.0dev1",
  "channel": "development",
  "highest_stable_tag": "1.2.4",
  "highest_tag": "1.3.0dev1"
}
```

`version` is the exact spelling from `pyproject.toml`. `channel` is `development` for prereleases and `stable` for other versions. The branch rules still require the specific Dioptra spelling. The two tag fields preserve each tag's spelling and are `null` when their applicable tag list is empty. `reason` gives the basis for the decision.

| Decision | Condition |
| --- | --- |
| `release` | The version is valid for the branch and is newer than the highest applicable tag, or there is no applicable tag. |
| `none` | The version is valid for the branch and equals the highest applicable tag. |
| `fail` | The version is older than the highest applicable tag, its form is invalid for the branch, or the branch is unsupported. |

## maintenance

Compare `main`'s project version with the highest stable tag. When the versions match, compare the complete local `pyproject.toml` byte for byte with the file at that tag.

### Syntax

```text
uv run --no-project --script .github/scripts/release_version.py [--repo PATH] maintenance
```

### Examples

Evaluate a maintenance build from the root of the `main` checkout.

```bash
uv run --no-project --script .github/scripts/release_version.py maintenance
```

### Output and Exit Status

```json
{
  "decision": "build",
  "reason": "pyproject.toml matches the file at tag 1.2.4",
  "version": "1.2.4",
  "tag": "1.2.4"
}
```

`version` is the exact spelling from `pyproject.toml`. `tag` is the exact highest stable tag, or `null` when there is no stable tag. `reason` gives the basis for the decision.

| Decision | Condition |
| --- | --- |
| `build` | The version equals the highest stable tag and the project files are byte-for-byte identical. |
| `skip` | The version is newer than the highest stable tag. An adopted release is waiting for its tag. |
| `fail` | No stable tag exists, the version is older than the highest stable tag, or the versions match but the project files differ. |

## Output and Exit Status

Both subcommands print one JSON object to standard output when they reach a decision. Git and input errors use standard error.

| Exit status | Meaning |
| --- | --- |
| 0 | The decision is `release`, `none`, `build` or `skip`, or the command displayed help. |
| 1 | The decision is `fail`. Read the JSON `reason` for details. |
| 2 | The command line or input prevented a decision. Read the diagnostic for details, such as a shallow clone or an unreadable project file. |
