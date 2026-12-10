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
# Report workflow failure

Track a workflow failure in a GitHub issue. The action reuses the open issue for the failure category and closes it after a successful run.

## Usage

Run the action after checking out the repository that contains it. Give the job token `issues: write` in the repository that runs the workflow. When several jobs can report to the repository, use a shared concurrency group so they check and update issues in series.

Pass the result of the work you want to report as `outcome`. Choose a `category` that stays the same across failures and recoveries for that work. Give the issue a `title` that identifies the work that failed.

### Reporting a job result

Add the following reporting job under `jobs` in your workflow. Replace `build` in `needs` and in the expressions with the ID of the job you want to monitor. The `if` condition runs the reporter after either a failure or a success and skips canceled or skipped work.

```yaml
report:
  needs: build
  if: ${{ !cancelled() && (needs.build.result == 'success' || needs.build.result == 'failure') }}
  runs-on: ubuntu-24.04
  permissions:
    contents: read
    issues: write
  concurrency:
    group: workflow-failure-report
  steps:
    - uses: actions/checkout@v7
    - uses: ./.github/actions/report-workflow-failure
      id: report
      with:
        outcome: ${{ needs.build.result }}
        category: container-build
        title: Container image build failed
        run-url: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}
        token: ${{ github.token }}
```

### Choosing a category per version

Use a fixed category when runs for an operation should share the same open issue. Include a version in the category when each version should have its own issue. In a workflow triggered by a version tag, `github.ref_name` gives the tag name. For `v1.3.0`, the following `with` entries produce the category `release-v1.3.0` and the title `Release v1.3.0 publication failed`.

```yaml
category: ${{ format('release-{0}', github.ref_name) }}
title: ${{ format('Release {0} publication failed', github.ref_name) }}
```

## Inputs

| Input | Required | Meaning |
| --- | --- | --- |
| `outcome` | Yes | Result of the work being reported. `failure` opens or comments on an issue. `success` closes a matching open issue when one exists. |
| `category` | Yes | Key used to find the same open issue across runs, such as `container-build` or `release-v1.3.0`. Start the key with a letter or digit and use letters, digits, periods, underscores and hyphens. |
| `title` | Yes | Display title used when opening a new issue. |
| `assignees` | No | Comma-separated GitHub logins assignable in the repository. Leave empty to create an unassigned issue. |
| `run-url` | Yes | HTTPS link to the run that reported the outcome. |
| `token` | Yes | GitHub token with `issues: write` in the workflow's repository. |
| `dry-run` | No | Set to `true` to preview the operation using read-only requests. Defaults to `false`. |

## Issue handling

The action looks for an open issue with the label `workflow-failure` and the hidden body marker `<!-- workflow-failure-category: CATEGORY -->`, where `CATEGORY` is the exact input key.

- A failure adds a comment linking the run to the matching open issue and preserves its assignees. If there is no match, the action checks assignee eligibility, creates the label if needed, and opens the issue with the requested title and assignees.
- A success comments on the matching open issue with a link to the successful run and closes it as completed. With no match, it returns `none`.

## Outputs

| Output | Meaning |
| --- | --- |
| `action` | `created`, `commented`, `closed` or `none`. A dry run reports what it would do. |
| `issue-number` | Number of the issue created or found. The value is empty for `none` and when a dry run previews creation. |

The script exits with a nonzero status if it cannot complete the requested operation.

## Local checks

Run the focused tests from the repository root. The tests substitute responses from GitHub.

```bash
uv run --locked --group dev python -m pytest -q \
  .github/actions/report-workflow-failure/test_report.py
```

Direct script use requires Python 3.11 or later and HTTPX 0.28 or later. Run the examples with uv 0.13.12 or later to install the script's dependencies automatically. Set `GH_TOKEN` for writes and for reads that require authentication. An anonymous dry run can use a public repository.

```bash
uv run --no-project --script .github/actions/report-workflow-failure/report.py \
  --repository usnistgov/dioptra --outcome failure --category failure-report-dry-run \
  --title "Preview a workflow failure" \
  --run-url https://github.com/usnistgov/dioptra/actions/runs/1234 --dry-run
```
