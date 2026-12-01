import json
from datetime import timedelta
from pathlib import Path

import pytest
from freezegun import freeze_time

from tracker import models, schemas
from tracker.tests import fakes
from tracker.tests.conftest import register_session, run_cron
from tracker.tests.test_commit_ranges import ask, serve_commits, serve_compare
from tracker.tests.test_crons_briefs import briefed_identifiers
from tracker.tests.test_crons_explain_diffs import (
    EXPLAINED_IDENTIFIER,
    START,
    answer_explanations,
    explain,
    explained_number,
    explanation_calls,
    import_pull_requests,
    mark,
    serve_view,
    views_of,
)

pytestmark = pytest.mark.django_db

TRIAGE_SKILL = "/github-pr-comment-triage"

ALL_ON = {"ticket_brief": True, "pr_triage": True, "explain_diff": True}


def create_ticket(client, title="Fix login", **fields) -> int:
    created = client.post(
        "/tickets", json={"title": title, "actor_session_id": "human", **fields}
    )
    assert created.status_code == 201, created.content
    return created.json()["id"]


def raise_ticket_for(client, identifier: str) -> int:
    """A hand-raised ticket the PR import will link the identifier's PR to."""
    return create_ticket(
        client,
        title=f"Hand-raised for {identifier}",
        linear_url=f"https://linear.app/avantos/issue/{identifier}/flaky",
    )


def switch(client, ticket_id: int, actor: str = "human", **automations):
    return client.patch(
        f"/tickets/{ticket_id}/automations",
        json={**automations, "actor_session_id": actor},
    )


def switched(client, ticket_id: int, **automations) -> dict:
    response = switch(client, ticket_id, **automations)
    assert response.status_code == 200, response.content
    return response.json()


def test_the_api_names_a_switch_for_every_automation():
    """The enum is the list of automations; the wire shapes must not fall behind it.

    An automation added to ``models.Automation`` without its field here would be one a
    ticket could never switch off, and nothing else would say so.
    """
    automations = set(models.Automation.values)
    assert set(schemas.TicketAutomations.model_fields) == automations
    assert set(schemas.TicketAutomationsIn.model_fields) == automations | {"actor_session_id"}
    assert set(schemas.TicketAutomationSwitches.model_fields) == automations
    assert set(schemas.TicketAutomationRuns.model_fields) == automations


def test_every_automation_is_on_for_a_new_ticket_in_the_detail_and_the_list(client):
    ticket_id = create_ticket(client)

    assert client.get(f"/tickets/{ticket_id}").json()["automations"] == ALL_ON
    [row] = client.get("/tickets").json()
    assert row["automations"] == ALL_ON


def test_switching_one_automation_off_leaves_the_others_and_says_who_did_it(client):
    """One key, one switch, one timeline entry in the actor's name; then back on."""
    session_id = "5e1d9c3a-7b24-4f60-a8d1-2c9e6f0b4a73"
    name = register_session(client, session_id=session_id)["name"]
    ticket_id = create_ticket(client)

    off = switch(client, ticket_id, actor=session_id, pr_triage=False)

    assert off.status_code == 200, off.content
    assert off.json()["id"] == ticket_id
    assert off.json()["automations"] == {**ALL_ON, "pr_triage": False}
    [entry] = off.json()["timeline"]
    assert entry["kind"] == "field_change"
    assert entry["actor"]["name"] == name
    assert entry["body"] == f"{name} turned off PR comment triage"
    [row] = client.get("/tickets").json()
    assert row["automations"] == {**ALL_ON, "pr_triage": False}

    on = switched(client, ticket_id, pr_triage=True)

    assert on["automations"] == ALL_ON
    assert [entry["body"] for entry in on["timeline"]] == [
        f"{name} turned off PR comment triage",
        "human turned on PR comment triage",
    ]


def test_several_switches_in_one_call_each_get_their_own_timeline_entry(client):
    ticket_id = create_ticket(client)

    detail = switched(client, ticket_id, ticket_brief=False, explain_diff=False)

    assert detail["automations"] == {**ALL_ON, "ticket_brief": False, "explain_diff": False}
    assert sorted(entry["body"] for entry in detail["timeline"]) == [
        "human turned off diff explanations",
        "human turned off ticket briefs",
    ]


def test_asking_for_what_is_already_so_changes_nothing_and_writes_nothing(client):
    """A no-op is a 200 with no timeline entry and no bump of ``updated_at`` (A3)."""
    ticket_id = create_ticket(client)
    switched(client, ticket_id, explain_diff=False)
    before = client.get(f"/tickets/{ticket_id}").json()

    for automations in ({"explain_diff": False}, {"pr_triage": True}, {}):
        again = switched(client, ticket_id, **automations)
        assert again["automations"] == before["automations"]
        assert again["timeline"] == before["timeline"]
        assert again["updated_at"] == before["updated_at"]


@pytest.mark.parametrize(
    "body",
    [
        {"pr_triage": None, "actor_session_id": "human"},
        {"pr_triage": "sometimes", "actor_session_id": "human"},
        {"pr_triage": False},
    ],
    ids=["null", "not-a-boolean", "no-actor"],
)
def test_a_switch_is_true_or_false_and_always_names_its_actor(client, body):
    ticket_id = create_ticket(client)

    response = client.patch(f"/tickets/{ticket_id}/automations", json=body)

    assert response.status_code == 422, response.content
    assert client.get(f"/tickets/{ticket_id}").json()["automations"] == ALL_ON


def test_unknown_ticket_is_404_before_unknown_actor_is_400(client):
    ticket_id = create_ticket(client)

    assert switch(client, ticket_id + 1, actor="nobody", pr_triage=False).status_code == 404
    refused = switch(client, ticket_id, actor="nobody", pr_triage=False)
    assert refused.status_code == 400, refused.content
    assert refused.json() == {"detail": "unknown actor"}
    assert client.get(f"/tickets/{ticket_id}").json()["automations"] == ALL_ON


def test_a_ticket_with_briefs_off_is_not_briefed_until_they_are_switched_back_on(
    client, cron_settings, fake_processes, linear_transport
):
    """Off means the brief step passes the ticket over; on again means it is owed one.

    The first pass runs with no ``CLAUDE_BIN``, so CON-7 and CON-8 are imported and
    nobody is briefed. CON-7 then has its briefs switched off, and the next pass briefs
    CON-8 alone — and leaves a brief for CON-7 that is already on disk where it lies,
    because adopting it is the brief step too. Nothing was dropped: switched back on,
    CON-7 is still in Todo with no brief, so the pass after that picks it up.
    """
    linear_transport.serve("linear/assigned_page1.json")
    fake_processes.on("claude", stdout=fakes.claude_result())
    cron_settings.CLAUDE_BIN = ""
    run_cron(client)
    cron_settings.CLAUDE_BIN = "claude"
    con7 = models.Ticket.objects.get(linear_identifier="CON-7")
    for suffix in ("md", "html"):
        (Path(cron_settings.BRIEFS_DIR) / f"2026-09-17-CON-7.{suffix}").touch()

    switched(client, con7.id, ticket_brief=False)
    run_cron(client)

    assert briefed_identifiers(fake_processes) == ["CON-8"]
    assert client.get(f"/tickets/{con7.id}").json()["brief"] is None

    switched(client, con7.id, ticket_brief=True)
    run_cron(client)

    assert client.get(f"/tickets/{con7.id}").json()["brief"] is not None


def serve_pending_review(fake_processes, number: int) -> None:
    """One PR with review comments nobody answered; every other feed is silent."""

    def serve_feed(segment: str, stdout: str) -> None:
        fake_processes.replies.append(
            fakes.Reply(
                match=lambda argv, segment=segment: argv[0].endswith("gh")
                and "api" in argv
                and any(segment in arg for arg in argv),
                stdout=stdout,
            )
        )

    serve_feed("", "[]")
    serve_feed(f"/pulls/{number}/comments", fakes.fixture_text("gh/review_comments.json"))


def triage_calls(fake_processes) -> list[fakes.Call]:
    return [
        call
        for call in fake_processes.calls_to("claude")
        if TRIAGE_SKILL in (call.arg_after("-p") or "")
    ]


def test_a_ticket_with_triage_off_has_its_pr_comments_read_but_not_triaged(
    client, cron_settings, fake_processes
):
    """Off stops the triage session, not the import: the comments are still stored.

    So the PR shows its conversation and nothing judges it — no session, no tasks, no
    block on the ticket. The comments stay pending rather than being marked settled,
    which is why switching triage back on gets them triaged by the very next pass.
    """
    cron_settings.LINEAR_API_KEY = ""
    number = explained_number()
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    serve_pending_review(fake_processes, number)
    analysis = fakes.fixture_json("claude/triage_ok.json")["structured_output"]
    fake_processes.on("claude", stdout=fakes.claude_result(analysis))
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    switched(client, ticket_id, pr_triage=False)

    run_cron(client)

    [pull_request] = [
        pr for pr in client.get("/pull-requests").json() if pr["number"] == number
    ]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    assert pull_request["comment_count"] > 0, pull_request
    assert triage_calls(fake_processes) == []
    ticket = client.get(f"/tickets/{ticket_id}").json()
    assert ticket["tasks"] == [] and ticket["status"] is None, ticket

    switched(client, ticket_id, pr_triage=True)
    run_cron(client)

    assert len(triage_calls(fake_processes)) == 1
    assert client.get(f"/tickets/{ticket_id}").json()["tasks"] != []


def test_a_ticket_with_explain_diff_off_has_its_marked_pr_left_alone(
    client, cron_settings, fake_processes
):
    """Off outranks the PR's own interval: nothing is asked, started or even recorded.

    The PR is marked and due, so with the switch on this minute would explain it. With
    it off the trigger answers 204 — there is no work, so no run row — and a run forced
    by hand neither asks GitHub about the PR nor starts a session. The interval is left
    as the person set it, so switching the ticket back on makes the PR due at once.
    """
    number = explained_number()
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    prs = import_pull_requests(client, cron_settings, fake_processes)
    assert prs[number]["ticket_id"] == ticket_id, prs[number]
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)
    switched(client, ticket_id, explain_diff=False)

    with freeze_time(START) as clock:
        assert client.post("/crons/explain-diffs/run").status_code == 204
        explain(client)
        assert views_of(fake_processes, number) == []
        assert explanation_calls(fake_processes) == []

        clock.tick(timedelta(minutes=30))
        switched(client, ticket_id, explain_diff=True)
        run = explain(client)

    assert run["summary"] == "1 explanation", run
    assert len(explanation_calls(fake_processes)) == 1
    [pull_request] = [
        pr for pr in client.get("/pull-requests").json() if pr["number"] == number
    ]
    assert pull_request["explain_diff_interval_minutes"] == 10
    assert pull_request["explanation"] is not None


def test_a_commit_range_asked_for_by_hand_is_explained_even_with_explain_diff_off(
    client, cron_settings, fake_processes
):
    """The switch stops what the cron does unasked; a button a person pressed is asked.

    A range request is one explanation of one fixed range, made by a click on this very
    ticket, so there is nothing standing to switch off — and a row left ``pending``
    for ever would be a button that does nothing and never says why.
    """
    number = explained_number()
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    prs = import_pull_requests(client, cron_settings, fake_processes)
    switched(client, ticket_id, explain_diff=False)
    oids = serve_commits(fake_processes, 3, number=number)
    serve_compare(fake_processes, oids)
    asked = ask(client, prs[number]["id"], oids[0], oids[1])
    assert asked.status_code == 201, asked.content
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START):
        run = explain(client)

    assert run["summary"] == "1 explanation", run
    [row] = client.get(f"/pull-requests/{prs[number]['id']}/commit-explanations").json()
    assert row["status"] == "done", json.dumps(row)
