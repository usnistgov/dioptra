# This Software (Dioptra) is being made available as a public service by the
# National Institute of Standards and Technology (NIST), an Agency of the United
# States Department of Commerce. This software was developed in part by employees of
# NIST and in part by NIST contractors. Copyright in portions of this software that
# were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
# to Title 17 United States Code Section 105, works of NIST employees are not
# subject to copyright protection in the United States. However, NIST may hold
# international copyright in software created by its employees and domestic
# copyright (or licensing rights) in portions of software that were assigned or
# licensed to NIST. To the extent that NIST holds copyright in this software, it is
# being made available under the Creative Commons Attribution 4.0 International
# license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
# of the software developed or licensed by NIST.
#
# ACCESS THE FULL CC BY 4.0 LICENSE HERE:
# https://creativecommons.org/licenses/by/4.0/legalcode
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28"]
# ///
"""Report a workflow outcome through a labeled GitHub issue."""

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import quote, urlsplit

import httpx

LABEL = "workflow-failure"
LABEL_PATH = f"labels/{LABEL}"


@dataclass(frozen=True)
class RunReport:
    """Describe the workflow run and the issue it reports.

    Attributes:
        outcome: Failure or success.
        category: Key stored in the issue's hidden marker.
        title: Title for a new issue.
        assignees: GitHub logins to assign to a new issue.
        run_url: Link to the reporting workflow run.
    """

    outcome: Literal["failure", "success"]
    category: str
    title: str
    assignees: list[str]
    run_url: str


class Result(NamedTuple):
    """State the operation performed or previewed.

    Attributes:
        action: The outcome written to the action output.
        issue_number: Number of the existing or newly created issue, if known.
    """

    action: Literal["created", "commented", "closed", "none"]
    issue_number: int | None = None


def find_open_issue(client: httpx.Client, marker: str) -> int | None:
    """Find an open issue with the workflow failure label and exact marker.

    This query reads the repository's issue list so a report can find a newly
    created issue without waiting for the search index.

    Args:
        client: HTTP client scoped to the repository API.
        marker: Complete hidden category marker.

    Returns:
        The matching issue number, or None if no open issue matches.

    Raises:
        ValueError: The response does not contain an issue list.
    """
    page = 1
    while True:
        response = client.get(
            "issues",
            params={"state": "open", "labels": LABEL, "per_page": 100, "page": page},
        )
        response.raise_for_status()
        issues = response.json()
        if not isinstance(issues, list):
            raise ValueError("Expected a GitHub issue list")
        for issue in issues:
            body = issue["body"]
            if (
                "pull_request" not in issue
                and issue["state"] == "open"
                and isinstance(body, str)
                and marker in body
            ):
                return int(issue["number"])
        if "next" not in response.links:
            return None
        page += 1


def ensure_label(client: httpx.Client, dry_run: bool) -> None:
    """Check the failure label and create it if necessary.

    Args:
        client: HTTP client scoped to the repository API.
        dry_run: Preview creation of a missing label.
    """
    response = client.get(LABEL_PATH)
    if response.status_code != 404:
        response.raise_for_status()
        return
    if dry_run:
        print(f"Would create label {LABEL}.", file=sys.stderr)
        return

    created = client.post(
        "labels",
        json={
            "name": LABEL,
            "color": "d73a4a",
            "description": "An unattended workflow run failed.",
        },
    )
    if created.status_code == 422 and client.get(LABEL_PATH).is_success:
        # The label may have been created since the initial lookup.
        return
    created.raise_for_status()


def create_issue(
    client: httpx.Client, report: RunReport, body: str, dry_run: bool
) -> Result:
    """Create or preview a labeled issue with the requested assignees.

    Args:
        client: HTTP client scoped to the repository API.
        report: Report describing the issue and its assignees.
        body: Issue body containing the run link and category marker.
        dry_run: Check prerequisites and report creation without writing.

    Returns:
        The creation result and the number returned by GitHub, if created.

    Raises:
        ValueError: A requested assignee is unavailable or GitHub omits a requested
            label or assignee from the issue it creates.
    """
    for login in report.assignees:
        eligibility = client.get(f"assignees/{quote(login, safe='')}")
        if eligibility.status_code == 404:
            raise ValueError(
                f"GitHub login {login!r} cannot be assigned in this repository"
            )
        eligibility.raise_for_status()

    ensure_label(client, dry_run)
    if dry_run:
        return Result("created")

    response = client.post(
        "issues",
        json={
            "title": report.title,
            "body": body,
            "labels": [LABEL],
            "assignees": report.assignees,
        },
    )
    response.raise_for_status()
    issue = response.json()
    number = int(issue["number"])
    if LABEL not in {label["name"] for label in issue["labels"]}:
        raise ValueError(f"GitHub created issue #{number} without the {LABEL} label")
    assigned = {user["login"].casefold() for user in issue["assignees"]}
    missing = [login for login in report.assignees if login.casefold() not in assigned]
    if missing:
        raise ValueError(
            f"GitHub created issue #{number} without assigning {', '.join(missing)}"
        )
    return Result("created", number)


def publish_report(client: httpx.Client, report: RunReport, dry_run: bool) -> Result:
    """Create, update, or close the open issue for the workflow category.

    Args:
        client: HTTP client scoped to the repository API.
        report: Outcome and identifying information for the workflow.
        dry_run: Read current issues and preview the selected operation.

    Returns:
        The action taken and the issue number when available.
    """
    marker = f"<!-- workflow-failure-category: {report.category} -->"
    number = find_open_issue(client, marker)
    succeeded = report.outcome == "success"
    if number is None and succeeded:
        return Result("none")

    description = (
        "The workflow run succeeded." if succeeded else "The workflow run failed."
    )
    comment = f"{description} <{report.run_url}>"
    if number is None:
        return create_issue(client, report, f"{marker}\n\n{comment}", dry_run)

    if not dry_run:
        client.post(
            f"issues/{number}/comments", json={"body": comment}
        ).raise_for_status()
        if succeeded:
            # Leave the issue open if recording the successful run fails.
            client.patch(
                f"issues/{number}",
                json={"state": "closed", "state_reason": "completed"},
            ).raise_for_status()
    return Result("closed" if succeeded else "commented", number)


def write_result(result: Result) -> None:
    """Write the result as JSON and, in Actions, as step outputs.

    Args:
        result: Operation and issue number to report.
    """
    outputs = {
        "action": result.action,
        "issue-number": str(result.issue_number)
        if result.issue_number is not None
        else "",
    }
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as file:
            for key, value in outputs.items():
                file.write(f"{key}={value}\n")
    print(json.dumps(outputs))


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the action's command line before contacting GitHub.

    Args:
        argv: Command-line arguments, defaulting to the process command line.

    Returns:
        Parsed repository, reporting inputs, and dry-run setting.

    Raises:
        SystemExit: The caller requests help or passes invalid arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repository", required=True, help="GitHub repository as owner/name"
    )
    parser.add_argument("--outcome", required=True, choices=("failure", "success"))
    parser.add_argument("--category", required=True, help="failure issue category key")
    parser.add_argument(
        "--title", required=True, help="title used when creating an issue"
    )
    parser.add_argument("--assignees", default="", help="comma-separated GitHub logins")
    parser.add_argument(
        "--run-url", required=True, help="URL of the reporting workflow run"
    )
    parser.add_argument(
        "--dry-run",
        nargs="?",
        const="true",
        default="false",
        type=str.lower,
        choices=("true", "false"),
        help="preview the operation without writing to GitHub",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", args.repository
    ) or args.repository.split("/")[1] in {".", ".."}:
        parser.error("--repository must be a GitHub repository in owner/name form")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.category):
        parser.error(
            "--category must start with a letter or digit and use letters, digits, . _ -"
        )
    if not args.title.strip():
        parser.error("--title must not be empty")
    if not re.fullmatch(r"https://[^/\s<>]+/[^\s<>]+", args.run_url):
        parser.error("--run-url must be an HTTPS link to the workflow run")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Report a workflow result to the caller's repository.

    Args:
        argv: Command-line arguments, defaulting to the process command line.

    Returns:
        Zero after reporting a result, or one if the report could not be made.
    """
    args = parse_args(argv)
    dry_run = args.dry_run == "true"
    try:
        token = os.environ.get("GH_TOKEN")
        if not token and not dry_run:
            raise ValueError("Set GH_TOKEN to a GitHub token with issues: write")
        api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        parsed = urlsplit(api_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("GITHUB_API_URL must be an HTTPS URL")

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        report = RunReport(
            args.outcome,
            args.category,
            args.title,
            [login.strip() for login in args.assignees.split(",") if login.strip()],
            args.run_url,
        )
        with httpx.Client(
            base_url=f"{api_url.rstrip('/')}/repos/{args.repository}/",
            headers=headers,
            timeout=30,
        ) as client:
            result = publish_report(client, report, dry_run)
        write_result(result)
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        print(f"Workflow failure reporting failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
