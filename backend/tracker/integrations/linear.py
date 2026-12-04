"""The one place this app talks to Linear's GraphQL API.

Read-only by design: every method here is a query, so no code path — not even a buggy
one — can move, close or comment on an issue in Linear. The cron runs unattended, so
the blast radius of a mistake has to be bounded by the client, not by discipline.

``transport`` is the seam a test swaps (see PLAN crons §3, S3). It is read at call
time and handed to ``httpx.Client``, so our URL, headers, query and parsing all run
for real while no request leaves the machine. Production leaves it ``None``, which is
httpx's own default transport.
"""

import json
from dataclasses import dataclass, field

import httpx

from tracker.integrations import github

API_URL = "https://api.linear.app/graphql"

# Swapped by tests; ``None`` means "httpx, use your normal transport".
transport: httpx.BaseTransport | None = None

# The fields every query asks of an issue, in the shape ``LinearIssue.from_node`` reads.
ISSUE_FIELDS = """
      id
      identifier
      title
      description
      priority
      url
      branchName
      state { name type }
      assignee { email }
      project { name }
      labels { nodes { name } }
      attachments { nodes { url } }
"""

# Linear's state types for the two columns this app treats specially, whatever a team
# has named them: the backlog, which the list page hides by default, and Todo, which
# Linear calls ``unstarted`` and which is the only column the cron briefs.
BACKLOG_STATE_TYPE = "backlog"
TODO_STATE_TYPE = "unstarted"

# Linear's state types the cron never reads. Finished work is over, and triage is an
# inbox of issues nobody has accepted yet, so neither is ours to track until a person
# moves it on.
IGNORED_STATE_TYPES = ("triage", "completed", "canceled")

# One page of the issues assigned to a person that are still open and accepted: every
# state type except the ignored ones, so backlog, Todo (``unstarted``) and work already
# started all come back. The types are asked for rather than the column names so a team
# that renames a column is still read. The dropping is Linear's, so the wire stays small
# — and the backlog is kept, because a ticket moving Backlog to Todo has to be noticed
# on a later pass, which it could not be if the backlog were never read. The email is
# matched ignoring case, since Linear keeps whatever case the address was typed in.
ASSIGNED_ISSUES_QUERY = f"""
query AssignedIssues($email: String!, $after: String) {{
  issues(
    first: 50
    after: $after
    filter: {{
      assignee: {{ email: {{ eqIgnoreCase: $email }} }}
      state: {{ type: {{ nin: {json.dumps(list(IGNORED_STATE_TYPES))} }} }}
    }}
  ) {{
    nodes {{{ISSUE_FIELDS}    }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}
"""

# One issue by identifier (``CON-7``); Linear's ``issue(id:)`` takes either that or
# the UUID. No state filter: a person who names an issue wants it whatever its state.
ISSUE_QUERY = f"""
query Issue($id: String!) {{
  issue(id: $id) {{{ISSUE_FIELDS}  }}
}}
"""

# How Linear words the error for an ``issue(id:)`` that names nothing.
NOT_FOUND_PREFIX = "Entity not found"


class LinearError(RuntimeError):
    """Linear could not be reached, or answered with something we cannot use."""


class LinearNotFound(LinearError):
    """Linear answered, and said the thing asked for does not exist."""


@dataclass(frozen=True)
class LinearIssue:
    """One issue, flattened out of the GraphQL node's nesting."""

    id: str
    identifier: str
    title: str
    description: str = ""
    priority: int = 0
    url: str = ""
    branch_name: str = ""
    state_name: str = ""
    state_type: str = ""
    assignee_email: str = ""
    project: str | None = None
    labels: list[str] = field(default_factory=list)
    # The GitHub pull requests linked on the issue, as plain PR URLs (see
    # ``pull_request_urls_in``).
    pull_request_urls: list[str] = field(default_factory=list)

    @classmethod
    def from_node(cls, node: dict) -> "LinearIssue":
        state = node.get("state") or {}
        assignee = node.get("assignee") or {}
        project = node.get("project") or {}
        labels = (node.get("labels") or {}).get("nodes") or []
        return cls(
            id=node["id"],
            identifier=node["identifier"],
            title=node["title"],
            # Linear sends ``null`` for an empty body; our column is a non-null string.
            description=node.get("description") or "",
            priority=node.get("priority") or 0,
            url=node.get("url") or "",
            branch_name=node.get("branchName") or "",
            state_name=state.get("name") or "",
            state_type=state.get("type") or "",
            assignee_email=assignee.get("email") or "",
            project=project.get("name"),
            labels=[label["name"] for label in labels],
            pull_request_urls=pull_request_urls_in(node.get("attachments")),
        )


def pull_request_urls_in(attachments: dict | None) -> list[str]:
    """The GitHub PRs among an issue's attachments, each once, in Linear's order.

    Linear's GitHub integration attaches the PR to the issue it was opened for, which
    makes the attachment the one place that says which PR is the work on a ticket
    without anybody having to guess it from a branch name. The same list also carries
    Slack threads, Notion pages and GitHub issues, so only links that read as a PR
    count. Each is normalised to the PR's plain URL, so a link to its ``/files`` tab and
    one to the PR itself are the same PR, named once.
    """
    nodes = (attachments or {}).get("nodes") or []
    found = (github.pr_in_url(node.get("url")) for node in nodes if isinstance(node, dict))
    return list(dict.fromkeys(github.pr_url(*pr) for pr in found if pr is not None))


class LinearClient:
    """A read-only Linear client. Construct it with the personal API key."""

    def __init__(self, api_key: str, *, transport: httpx.BaseTransport | None = None):
        self._api_key = api_key
        self._transport = transport

    def assigned_open_issues(self, email: str) -> list[LinearIssue]:
        """Every issue assigned to ``email`` that is not in triage, done or cancelled.

        Linear answers one page at a time, so a caller that read only the first page
        would silently drop work. The cursor comes from the server's ``pageInfo``
        rather than from the last node, because paging is the server's opinion.

        A server that keeps saying ``hasNextPage`` while handing back the cursor we
        just sent would spin this loop forever inside an unattended cron. That page is
        the one we already have, so it is dropped and the walk ends there.

        The query already narrows by assignee and state, but the cron imports whatever
        this returns without looking again, so each issue is checked against the same
        two rules on the way out: a filter Linear ignored or misread must not fill the
        tracker with someone else's work or with triage.
        """
        issues: list[LinearIssue] = []
        after: str | None = None
        while True:
            data = self._query(ASSIGNED_ISSUES_QUERY, {"email": email, "after": after})
            page = data["issues"]
            page_info = page.get("pageInfo") or {}
            cursor = page_info.get("endCursor")
            if after is not None and cursor == after:
                return issues

            issues.extend(
                issue
                for issue in map(LinearIssue.from_node, page["nodes"])
                if issue.assignee_email.lower() == email.lower()
                and issue.state_type not in IGNORED_STATE_TYPES
            )
            if not page_info.get("hasNextPage") or not cursor:
                return issues
            after = cursor

    def issue(self, identifier: str) -> LinearIssue | None:
        """The issue ``identifier`` names, or ``None`` when Linear has no such issue.

        Only Linear's own "not found" answer becomes ``None``. Any other error — a bad
        key, an outage — still raises, because "no such issue" would be a lie about it.
        """
        try:
            data = self._query(ISSUE_QUERY, {"id": identifier})
        except LinearNotFound:
            return None
        node = data.get("issue")
        return LinearIssue.from_node(node) if node else None

    def _query(self, query: str, variables: dict) -> dict:
        # The transport is looked up per call, never cached, so a test that swaps the
        # module attribute is obeyed by clients built before the swap.
        with httpx.Client(
            transport=self._transport or transport,
            # Linear personal keys go in ``Authorization`` raw: no ``Bearer`` prefix.
            headers={"Authorization": self._api_key, "Content-Type": "application/json"},
            timeout=30.0,
        ) as client:
            try:
                response = client.post(
                    API_URL, json={"query": query, "variables": variables}
                )
            except httpx.HTTPError as error:
                raise LinearError(f"Linear request failed: {error}") from error

        if response.status_code >= 400:
            raise LinearError(f"Linear returned HTTP {response.status_code}")
        payload = response.json()
        if payload.get("errors"):
            messages = [e.get("message", "") for e in payload["errors"]]
            error = (
                LinearNotFound
                if all(m.startswith(NOT_FOUND_PREFIX) for m in messages)
                else LinearError
            )
            raise error(f"Linear returned errors: {'; '.join(messages)}")
        return payload["data"]
