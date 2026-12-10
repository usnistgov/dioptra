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
"""Exercise failure reporting with a local replacement for the GitHub API."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import httpx
import pytest

REPOSITORY = "usnistgov/dioptra"
BASE_PATH = f"/repos/{REPOSITORY}"
ISSUES_PATH = f"{BASE_PATH}/issues"
LABEL = "workflow-failure"
LABEL_PATH = f"{BASE_PATH}/labels/{LABEL}"
TITLE = "Maintenance workflow failed"
CATEGORY = "maintenance"
MARKER = f"<!-- workflow-failure-category: {CATEGORY} -->"
RUN_URL = f"https://github.com/{REPOSITORY}/actions/runs/1234"
Reply = tuple[int, Any]


@pytest.fixture
def reporter(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the action script as a module for a scoped test.

    Args:
        monkeypatch: Fixture that restores the module table after the test.

    Returns:
        The loaded issue reporting module.
    """
    path = Path(__file__).with_name("report.py")
    spec = importlib.util.spec_from_file_location("report_workflow_failure", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def issue(number: int, **fields: Any) -> dict[str, Any]:
    """Return a labeled workflow issue response.

    Args:
        number: Number to identify the issue.
        **fields: GitHub response fields that differ for the scenario.

    Returns:
        A representative issue API response.
    """
    return {
        "number": number,
        "state": "open",
        "body": MARKER,
        "labels": [{"name": LABEL}],
        "assignees": [],
        **fields,
    }


class Repository:
    """Record requests while returning configurable repository API responses."""

    def __init__(self, reporter: ModuleType) -> None:
        """Initialize a repository with a label and no open issues.

        Args:
            reporter: Issue reporting module under test.
        """
        self.reporter = reporter
        self.pages: list[list[dict[str, Any]]] = [[]]
        self.replies: dict[tuple[str, str], Reply] = {("GET", LABEL_PATH): (200, {})}
        self.requests: list[httpx.Request] = []

    def request(self, request: httpx.Request) -> httpx.Response:
        """Return the configured response for a request.

        Args:
            request: Request issued by the reporter.

        Returns:
            The matching repository issue page or configured response.
        """
        self.requests.append(request)
        method, path = request.method, request.url.path
        if (method, path) == ("GET", ISSUES_PATH):
            assert request.url.params["state"] == "open"
            assert request.url.params["labels"] == LABEL
            page = int(request.url.params["page"])
            headers = {}
            if page < len(self.pages):
                following = request.url.copy_merge_params({"page": page + 1})
                headers["Link"] = f'<{following}>; rel="next"'
            return httpx.Response(200, json=self.pages[page - 1], headers=headers)
        status, payload = self.replies[method, path]
        return httpx.Response(status, json=payload)

    def run(
        self,
        outcome: Literal["failure", "success"],
        *,
        assignees: list[str] | None = None,
        dry_run: bool = False,
    ) -> tuple[str, int | None]:
        """Send a report through the API substitution.

        Args:
            outcome: Result of the workflow run.
            assignees: Logins to assign when opening an issue.
            dry_run: Whether to exercise the read-only mode.

        Returns:
            The operation and its issue number, if known.
        """
        report = self.reporter.RunReport(
            outcome, CATEGORY, TITLE, assignees or [], RUN_URL
        )
        with httpx.Client(
            base_url=f"https://api.github.com{BASE_PATH}/",
            transport=httpx.MockTransport(self.request),
        ) as client:
            result = self.reporter.publish_report(client, report, dry_run)
        return str(result.action), result.issue_number

    def writes(self) -> list[tuple[str, str, Any]]:
        """Collect each attempt to change GitHub state.

        Returns:
            A list of write methods, endpoints, and decoded request bodies.
        """
        return [
            (request.method, request.url.path, json.loads(request.content))
            for request in self.requests
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}
        ]


@pytest.mark.parametrize("assignees", [["maintainer-one", "maintainer-two"], []])
def test_failure_creates_issue(reporter: ModuleType, assignees: list[str]) -> None:
    """Protect issue creation, including all requested assignees or an empty list.

    Args:
        reporter: Issue reporting module under test.
        assignees: Requested GitHub logins for the new issue.
    """
    repo = Repository(reporter)
    for login in assignees:
        repo.replies["GET", f"{BASE_PATH}/assignees/{login}"] = (204, None)
    repo.replies["POST", ISSUES_PATH] = (
        201,
        issue(42, assignees=[{"login": login} for login in assignees]),
    )

    assert repo.run("failure", assignees=assignees) == ("created", 42)
    ((method, path, body),) = repo.writes()
    assert (method, path) == ("POST", ISSUES_PATH)
    assert body["title"] == TITLE
    assert MARKER in body["body"] and RUN_URL in body["body"]
    assert body["labels"] == [LABEL]
    assert set(body["assignees"]) == set(assignees)


def test_failure_comments_on_matching_issue(reporter: ModuleType) -> None:
    """Find the exact category on a later page and preserve current assignees.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.pages = [
        [
            issue(2, state="closed"),
            issue(3, body=MARKER.replace(CATEGORY, "maintenance-preview")),
            issue(4, pull_request={}),
            issue(5, body=None),
        ],
        [issue(17, assignees=[{"login": "existing-maintainer"}])],
    ]
    repo.replies["POST", f"{ISSUES_PATH}/17/comments"] = (201, {})

    assert repo.run("failure", assignees=["other-maintainer"]) == ("commented", 17)
    ((method, path, body),) = repo.writes()
    assert (method, path) == ("POST", f"{ISSUES_PATH}/17/comments")
    assert set(body) == {"body"}
    assert RUN_URL in body["body"]


def test_failure_ignores_closed_issue_and_creates_label(reporter: ModuleType) -> None:
    """Open a new issue after recovery and create the missing label first.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17, state="closed")]]
    repo.replies["GET", LABEL_PATH] = (404, None)
    repo.replies["POST", f"{BASE_PATH}/labels"] = (201, {})
    repo.replies["POST", ISSUES_PATH] = (201, issue(42))

    assert repo.run("failure") == ("created", 42)
    label_request, issue_request = repo.writes()
    assert label_request[:2] == ("POST", f"{BASE_PATH}/labels")
    assert label_request[2]["name"] == LABEL
    assert issue_request[:2] == ("POST", ISSUES_PATH)
    assert issue_request[2]["labels"] == [LABEL]


def test_success_comments_and_closes_open_issue(reporter: ModuleType) -> None:
    """Close only the matching open issue after recording the successful run.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17)]]
    repo.replies["POST", f"{ISSUES_PATH}/17/comments"] = (201, {})
    repo.replies["PATCH", f"{ISSUES_PATH}/17"] = (200, issue(17, state="closed"))

    assert repo.run("success") == ("closed", 17)
    comment_request, update_request = repo.writes()
    assert comment_request[:2] == ("POST", f"{ISSUES_PATH}/17/comments")
    assert RUN_URL in comment_request[2]["body"]
    assert update_request[:2] == ("PATCH", f"{ISSUES_PATH}/17")
    assert update_request[2]["state"] == "closed"


def test_success_with_nothing_open_is_noop(reporter: ModuleType) -> None:
    """Leave the repository untouched when the category has no open issue.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17, state="closed")]]

    assert repo.run("success") == ("none", None)
    assert not repo.writes()


@pytest.mark.parametrize(
    ("outcome", "has_open", "expected"),
    [
        ("failure", False, ("created", None)),
        ("failure", True, ("commented", 17)),
        ("success", True, ("closed", 17)),
        ("success", False, ("none", None)),
    ],
)
def test_dry_run_makes_no_writes(
    reporter: ModuleType,
    outcome: Literal["failure", "success"],
    has_open: bool,
    expected: tuple[str, int | None],
) -> None:
    """Protect both the planned result and read-only behavior in every state.

    Args:
        reporter: Issue reporting module under test.
        outcome: Outcome of the reporting workflow.
        has_open: Whether an open issue matches the category.
        expected: Preview result and issue number.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17)]] if has_open else [[]]
    repo.replies["GET", LABEL_PATH] = (404, None)

    assert repo.run(outcome, dry_run=True) == expected
    assert not repo.writes()
    if expected[0] == "created":
        assert any(request.url.path == LABEL_PATH for request in repo.requests)


def test_unassignable_login_stops_before_creation(reporter: ModuleType) -> None:
    """Avoid creating a new issue that omits a requested assignee.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.replies["GET", f"{BASE_PATH}/assignees/unavailable"] = (404, None)

    with pytest.raises(ValueError, match="cannot be assigned"):
        repo.run("failure", assignees=["unavailable"])
    assert not repo.writes()


def test_failed_success_comment_leaves_issue_open(reporter: ModuleType) -> None:
    """Keep the issue available for retry if recording the successful run fails.

    Args:
        reporter: Issue reporting module under test.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17)]]
    repo.replies["POST", f"{ISSUES_PATH}/17/comments"] = (403, {})

    with pytest.raises(httpx.HTTPStatusError):
        repo.run("success")
    assert [method for method, _, _ in repo.writes()] == ["POST"]


def test_cli_writes_step_outputs(
    reporter: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the anonymous preview and the outputs consumed by Actions.

    Args:
        reporter: Issue reporting module under test.
        monkeypatch: Scoped replacement for GitHub API access and the environment.
        tmp_path: Directory for the action's output file.
        capsys: Fixture that captures the CLI result.
    """
    repo = Repository(reporter)
    repo.pages = [[issue(17)]]
    outputs = tmp_path / "outputs"
    real_client = httpx.Client

    def make_client(**kwargs: Any) -> httpx.Client:
        """Attach the substituted API to the script's HTTP client.

        Args:
            **kwargs: The client settings selected by the script.

        Returns:
            A client that makes requests to the test API.
        """
        assert "Authorization" not in kwargs["headers"]
        return real_client(transport=httpx.MockTransport(repo.request), **kwargs)

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setattr(reporter.httpx, "Client", make_client)

    assert (
        reporter.main(
            [
                "--repository",
                REPOSITORY,
                "--outcome",
                "success",
                "--category",
                CATEGORY,
                "--title",
                TITLE,
                "--run-url",
                RUN_URL,
                "--dry-run",
                "true",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "action": "closed",
        "issue-number": "17",
    }
    assert outputs.read_text().splitlines() == ["action=closed", "issue-number=17"]
    assert not repo.writes()
