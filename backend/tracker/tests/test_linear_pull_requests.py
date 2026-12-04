"""The PRs Linear lists on an issue: read with the issue, imported, and linked to its ticket.

Linear's GitHub integration attaches a PR to the issue it was opened for, so the issue
itself says which PR is the work on a ticket. Both imports — the header's and
``POST /tickets/import`` — bring those PRs in with every issue they read, and a triage
that finds a ticket with no open PR asks Linear before it gives up.

Linear is faked at its HTTP boundary (``linear_transport``) and ``gh`` at the process
boundary (``fake_processes``), so the query, the parsing and the ``gh`` argv run for real.
The PRs are the real ``gh pr list`` capture's, answered one by one through ``gh pr view``.
"""

import copy

import pytest

from tracker import models
from tracker.integrations import linear
from tracker.tests import fakes
from tracker.tests.conftest import register_session, run_import
from tracker.tests.fakes import fixture_json
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    SECOND_SLOT,
    create_ticket,
    raise_ticket_for,
    switched_on,
    tick,
)
from tracker.tests.test_crons_prs import serve_feed, serve_view, views_of
from tracker.tests.test_crons_triage import (
    analysis_for,
    answer_triage,
    serve_pending_review,
    triage_calls,
)

pytestmark = pytest.mark.django_db

PR_REPO = "mosaic-avantos/avantos"
TRIAGED = 10172
"""The captured PR on CON-2386's branch, the one triage has a review comment for."""

OTHER = 10264
BROKEN = 9234
"""A captured PR this test file makes ``gh`` refuse to describe."""

THIRD_SLOT = "2026-12-01 22:20:03"

CON9 = fixture_json("linear/issue_con9.json")["data"]["issue"]
ASSIGNED = fixture_json("linear/assigned_page2.json")["data"]["issues"]["nodes"][0]


def pr_link(number: int, suffix: str = "") -> str:
    return f"https://github.com/{PR_REPO}/pull/{number}{suffix}"


def with_attachments(node: dict, *urls: str | None, identifier: str | None = None) -> dict:
    """An issue node as Linear sends it once ``attachments`` is asked for."""
    node = copy.deepcopy(node)
    node["attachments"] = {"nodes": [{"url": url} for url in urls]}
    if identifier is not None:
        node["identifier"] = identifier
        node["url"] = f"https://linear.app/avantos/issue/{identifier}/flaky"
    return node


def issue_payload(node: dict) -> dict:
    return {"data": {"issue": node}}


def assigned_payload(*nodes: dict) -> dict:
    return {
        "data": {
            "issues": {
                "nodes": list(nodes),
                "pageInfo": {"hasNextPage": False, "endCursor": "eyJlbmQiOnRydWV9"},
            }
        }
    }


def pull_requests(client) -> dict[int, dict]:
    return {pr["number"]: pr for pr in client.get("/pull-requests").json()}


def pr_entries(client, ticket_id: int) -> list[dict]:
    """The ticket's timeline entries that say a PR was linked to it."""
    timeline = client.get(f"/tickets/{ticket_id}").json()["timeline"]
    return [
        entry
        for entry in timeline
        if entry["kind"] == "field_change" and "pull request" in entry["body"]
    ]


def cron_errors(client) -> list[dict]:
    return [alert for alert in client.get("/alerts").json() if alert["kind"] == "cron_error"]


def import_by_url(client, *urls, **body) -> list[dict]:
    response = client.post("/tickets/import", json={"urls": list(urls), **body})
    assert response.status_code == 200, response.content
    return response.json()


# ---- reading the attachments ----


def test_only_github_pull_request_attachments_are_kept_once_each_in_linear_order():
    """A PR is named by its plain URL, whatever tab or comment the link pointed at.

    The other things Linear attaches — Slack threads, Notion pages, a GitHub issue, a
    repo page — are not PRs and are dropped, and the same PR linked three ways is one.
    """
    node = with_attachments(
        CON9,
        pr_link(OTHER, "/files"),
        "https://acme.slack.com/archives/C024BE91L/p1700000000000000",
        "https://www.notion.so/acme/Design-doc-0123456789abcdef",
        f"https://github.com/{PR_REPO}/issues/{TRIAGED}",
        f"https://github.com/{PR_REPO}",
        None,
        pr_link(TRIAGED, "#discussion_r1844000000"),
        pr_link(OTHER),
        pr_link(TRIAGED, "?w=1"),
        "https://github.com/mosaic-avantos/other.repo/pull/7/commits/abc123",
    )

    issue = linear.LinearIssue.from_node(node)

    assert issue.pull_request_urls == [
        pr_link(OTHER),
        pr_link(TRIAGED),
        "https://github.com/mosaic-avantos/other.repo/pull/7",
    ]


def test_an_issue_with_no_attachments_has_no_pull_requests():
    assert linear.LinearIssue.from_node(CON9).pull_request_urls == []
    assert linear.LinearIssue.from_node(with_attachments(CON9)).pull_request_urls == []


def test_every_issue_query_asks_for_the_attachment_urls(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_con9.json")

    import_by_url(client, CON9["url"])

    [body] = linear_transport.bodies
    assert "attachments { nodes { url } }" in body["query"]


# ---- the header's import ----


def test_the_header_import_brings_in_and_links_the_pr_linear_lists_on_a_new_ticket(
    client, cron_settings, fake_processes, linear_transport
):
    """A new ticket arrives with its PR, its conversation, and the link on its history.

    The PR is asked about by name, so the import needs ``gh`` and nothing else: with
    ``GITHUB_USER`` and ``GITHUB_REPOS`` blank the PR step itself stands down, and the
    PR Linear named still comes in. The link is the import's doing, so the ``cron``
    actor's.
    """
    cron_settings.GITHUB_USER = ""
    cron_settings.GITHUB_REPOS = []
    linear_transport.serve_payloads(
        assigned_payload(with_attachments(ASSIGNED, pr_link(TRIAGED, "/files")))
    )
    serve_view(fake_processes, TRIAGED)
    serve_feed(fake_processes, "", "[]")
    serve_feed(
        fake_processes,
        f"/pulls/{TRIAGED}/comments",
        fakes.fixture_text("gh/review_comments.json"),
    )

    run = run_import(client)

    assert run["status"] == "finished", run
    [ticket] = client.get("/tickets").json()
    assert ticket["linear_identifier"] == ASSIGNED["identifier"]
    pull_request = pull_requests(client)[TRIAGED]
    assert pull_request["ticket_id"] == ticket["id"]
    assert pull_request["repo"] == PR_REPO
    assert pull_request["state"] == "open"
    assert pull_request["comment_count"] == len(fixture_json("gh/review_comments.json"))
    [view] = views_of(fake_processes, TRIAGED)
    assert view.arg_after("--repo") == PR_REPO
    [entry] = pr_entries(client, ticket["id"])
    assert entry["actor"]["session_id"] == "cron"
    assert f"#{TRIAGED}" in entry["body"]


def test_importing_a_ticket_already_here_picks_up_a_pr_linear_has_gained_since(
    client, cron_settings, fake_processes, linear_transport
):
    """A PR is opened after its ticket, so the re-import is when it turns up.

    Importing once more over the same PR changes nothing: the link is already there,
    so the ticket's history gains no second entry.
    """
    cron_settings.GITHUB_USER = ""
    linear_transport.serve_payloads(assigned_payload(ASSIGNED))
    run_import(client)
    [ticket] = client.get("/tickets").json()
    assert pull_requests(client) == {}

    linear_transport.serve_payloads(assigned_payload(with_attachments(ASSIGNED, pr_link(OTHER))))
    serve_view(fake_processes, OTHER)
    run_import(client)
    run_import(client)

    assert [t["id"] for t in client.get("/tickets").json()] == [ticket["id"]]
    assert pull_requests(client)[OTHER]["ticket_id"] == ticket["id"]
    assert len(pr_entries(client, ticket["id"])) == 1


# ---- POST /tickets/import ----


def test_a_url_import_links_the_pr_in_the_name_of_the_person_who_asked(
    client, cron_settings, fake_processes, linear_transport
):
    session = register_session(client)
    linear_transport.serve_payloads(issue_payload(with_attachments(CON9, pr_link(TRIAGED))))
    serve_view(fake_processes, TRIAGED)

    [result] = import_by_url(client, CON9["url"], actor_session_id=session["session_id"])

    assert result["outcome"] == "imported"
    assert pull_requests(client)[TRIAGED]["ticket_id"] == result["ticket_id"]
    [entry] = pr_entries(client, result["ticket_id"])
    assert entry["actor"]["session_id"] == session["session_id"]
    assert entry["body"].startswith(session["name"])


def test_a_hand_raised_ticket_adopted_by_a_url_import_gains_its_pr_too(
    client, cron_settings, fake_processes, linear_transport
):
    """No actor named is the person at the keyboard, the way the import form sends it."""
    ticket_id = raise_ticket_for(client, "CON-9")
    linear_transport.serve_payloads(issue_payload(with_attachments(CON9, pr_link(TRIAGED))))
    serve_view(fake_processes, TRIAGED)

    [result] = import_by_url(client, CON9["url"])

    assert (result["outcome"], result["ticket_id"]) == ("adopted", ticket_id)
    assert pull_requests(client)[TRIAGED]["ticket_id"] == ticket_id
    [entry] = pr_entries(client, ticket_id)
    assert entry["actor"]["session_id"] == "human"


def test_a_pr_gh_cannot_describe_is_an_alert_and_costs_neither_the_ticket_nor_the_others(
    client, cron_settings, fake_processes, linear_transport
):
    linear_transport.serve_payloads(
        issue_payload(with_attachments(CON9, pr_link(OTHER), pr_link(BROKEN), pr_link(TRIAGED)))
    )
    serve_view(fake_processes, OTHER)
    serve_view(fake_processes, TRIAGED)
    fake_processes.on(
        "gh", "pr", "view", str(BROKEN), returncode=1, stderr="GraphQL: Could not resolve"
    )

    [result] = import_by_url(client, CON9["url"])

    assert result["outcome"] == "imported"
    linked = pull_requests(client)
    assert sorted(linked) == [TRIAGED, OTHER]
    assert {pr["ticket_id"] for pr in linked.values()} == {result["ticket_id"]}
    [alert] = cron_errors(client)
    assert alert["ticket"]["id"] == result["ticket_id"]
    assert f"{PR_REPO}#{BROKEN}" in alert["message"]
    assert "CON-9" in alert["message"]
    assert "GraphQL: Could not resolve" in alert["message"]


def test_a_machine_without_gh_still_imports_the_ticket(
    client, cron_settings, fake_processes, linear_transport
):
    def missing(call):
        raise FileNotFoundError(2, "No such file or directory", "gh")

    linear_transport.serve_payloads(issue_payload(with_attachments(CON9, pr_link(TRIAGED))))
    fake_processes.replies.append(
        fakes.Reply(match=lambda argv: argv[0] == "gh", side_effect=missing)
    )

    [result] = import_by_url(client, CON9["url"])

    assert result["outcome"] == "imported"
    assert pull_requests(client) == {}
    [alert] = cron_errors(client)
    assert f"{PR_REPO}#{TRIAGED}" in alert["message"]


def test_a_pr_already_linked_to_another_ticket_stays_where_it_is(
    client, cron_settings, fake_processes, linear_transport
):
    """The link that came first wins: one attachment does not take a PR's history away."""
    elsewhere = create_ticket(client, title="Where the PR was linked by hand")
    row = models.PullRequest.objects.create(
        repo=PR_REPO, number=TRIAGED, title="stale", ticket_id=elsewhere
    )
    linear_transport.serve_payloads(issue_payload(with_attachments(CON9, pr_link(TRIAGED))))
    serve_view(fake_processes, TRIAGED)

    [result] = import_by_url(client, CON9["url"])

    row.refresh_from_db()
    assert row.ticket_id == elsewhere
    assert row.title != "stale", "the row is still GitHub's cache, so it is refreshed"
    assert pr_entries(client, result["ticket_id"]) == []


# ---- triage asking Linear ----


def triage_on_for_con2386(client) -> int:
    """A hand-raised CON-2386 with no PR linked, and its triage schedule on."""
    ticket_id = raise_ticket_for(client, "CON-2386")
    switched_on(client, ticket_id, "pr_triage")
    return ticket_id


def con2386(*urls: str) -> dict:
    return issue_payload(with_attachments(CON9, *urls, identifier="CON-2386"))


def test_triage_with_no_pr_linked_finds_it_on_linear_and_triages_it(
    client, cron_settings, fake_processes, linear_transport
):
    ticket_id = triage_on_for_con2386(client)
    linear_transport.serve_payloads(con2386(pr_link(TRIAGED, "/files")))
    serve_view(fake_processes, TRIAGED)
    serve_pending_review(fake_processes, TRIAGED)
    answer_triage(fake_processes, cron_settings, analysis_for(TRIAGED))

    response = tick(client, FIRST_SLOT)

    run = client.get(f"/crons/runs/{response.json()['id']}").json()
    assert run["summary"] == "1 triage", run
    [body] = linear_transport.bodies
    assert body["variables"] == {"id": "CON-2386"}
    assert pull_requests(client)[TRIAGED]["ticket_id"] == ticket_id
    [entry] = pr_entries(client, ticket_id)
    assert entry["actor"]["session_id"] == "cron"
    assert len(triage_calls(fake_processes)) == 1
    assert cron_errors(client) == []


@pytest.mark.parametrize(
    "linear_answer, reason",
    [
        (
            con2386("https://acme.slack.com/archives/C024BE91L/p1700000000000000"),
            "Linear lists no pull request on the issue",
        ),
        (fixture_json("linear/issue_not_found.json"), "Linear has no issue CON-2386"),
        (fixture_json("linear/error.json"), "Linear could not be asked for one"),
    ],
    ids=["no-pr-on-linear", "no-such-issue", "linear-error"],
)
def test_triage_with_nothing_to_look_at_says_why_once_not_every_tick(
    client, cron_settings, fake_processes, linear_transport, linear_answer, reason
):
    """The schedule fires every ten minutes, so the reason stands rather than repeats.

    Once a person hides it and the ticket still has nothing, it goes back up.
    """
    ticket_id = triage_on_for_con2386(client)
    linear_transport.serve_payloads(linear_answer)

    tick(client, FIRST_SLOT)
    tick(client, SECOND_SLOT)

    assert len(linear_transport.requests) == 2, "each tick still asks"
    [alert] = cron_errors(client)
    assert alert["ticket"]["id"] == ticket_id
    assert alert["message"].startswith("Nothing to triage on CON-2386")
    assert reason in alert["message"]
    assert triage_calls(fake_processes) == []

    client.post(f"/alerts/{alert['id']}/hide")
    tick(client, THIRD_SLOT)

    [again] = cron_errors(client)
    assert again["id"] != alert["id"]
    assert again["message"] == alert["message"]


def test_triage_whose_linear_prs_are_all_merged_says_so(
    client, cron_settings, fake_processes, linear_transport
):
    ticket_id = triage_on_for_con2386(client)
    linear_transport.serve_payloads(con2386(pr_link(TRIAGED)))
    serve_view(fake_processes, TRIAGED, state="MERGED")

    tick(client, FIRST_SLOT)

    assert pull_requests(client)[TRIAGED]["ticket_id"] == ticket_id
    [alert] = cron_errors(client)
    assert "none of the pull requests Linear lists on the issue is open" in alert["message"]
    assert triage_calls(fake_processes) == []


def test_triage_without_a_linear_key_does_not_ask_linear_and_still_runs(
    client, cron_settings, fake_processes, linear_transport
):
    cron_settings.LINEAR_API_KEY = ""
    triage_on_for_con2386(client)
    linear_transport.serve_payloads(con2386(pr_link(TRIAGED)))

    response = tick(client, FIRST_SLOT)

    run = client.get(f"/crons/runs/{response.json()['id']}").json()
    assert run["status"] == "finished", run
    assert run["summary"] == "0 triages", run
    assert linear_transport.requests == []
    assert client.get("/alerts").json() == []
