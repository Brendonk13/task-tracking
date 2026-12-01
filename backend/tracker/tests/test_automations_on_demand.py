import sys
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils.dateparse import parse_datetime
from freezegun import freeze_time

from tracker import models
from tracker.services import crons
from tracker.tests import fakes
from tracker.tests.conftest import run_cron
from tracker.tests.test_crons_briefs import briefed_identifiers
from tracker.tests.test_crons_explain_diffs import (
    EXPLAINED_IDENTIFIER,
    START,
    answer_explanations,
    explained_number,
    explanation_calls,
    import_pull_requests,
    mark,
    serve_view,
)
from tracker.tests.test_ticket_automations import (
    create_ticket,
    raise_ticket_for,
    serve_pending_review,
    switched,
    triage_calls,
)

pytestmark = pytest.mark.django_db

NEVER_RUN = {"ticket_brief": None, "pr_triage": None, "explain_diff": None}


def ask(client, ticket_id: int, automation: str):
    return client.post(f"/tickets/{ticket_id}/automations/{automation}/run")


def asked(client, ticket_id: int, automation: str) -> dict:
    """Press the button, expect it to start a run, and return that run as the ticket shows it."""
    response = ask(client, ticket_id, automation)
    assert response.status_code == 202, response.content
    run = response.json()["automation_runs"][automation]
    assert run["status"] == "running", run
    return run


def work(client, ticket_id: int, automation: str, run: dict) -> dict:
    """Do the run in-process, as its detached worker would, and return how it ended."""
    call_command("run_cron", str(run["id"]))
    ended = client.get(f"/tickets/{ticket_id}").json()["automation_runs"][automation]
    assert ended["id"] == run["id"], ended
    return ended


def ran(client, ticket_id: int, automation: str) -> dict:
    return work(client, ticket_id, automation, asked(client, ticket_id, automation))


def imported_linear_ticket(client, cron_settings, linear_transport, identifier="CON-7"):
    """A ticket imported from Linear by a pass that briefed nobody."""
    linear_transport.serve("linear/assigned_page1.json")
    claude_bin, cron_settings.CLAUDE_BIN = cron_settings.CLAUDE_BIN, ""
    run_cron(client)
    cron_settings.CLAUDE_BIN = claude_bin
    return models.Ticket.objects.get(linear_identifier=identifier)


def ticket_with_pull_request(client, cron_settings, fake_processes) -> tuple[int, dict]:
    """A hand-raised ticket and the imported open PR whose branch names it."""
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    pull_request = import_pull_requests(client, cron_settings, fake_processes)[
        explained_number()
    ]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    return ticket_id, pull_request


def test_every_automation_can_be_run_on_demand():
    """An automation added to the enum without its step would be a button that 500s.

    The ticket checks are run by the same button machinery, so they are held to it too.
    """
    assert set(crons.ON_DEMAND_STEPS) == set(models.Automation) | set(models.TicketCheck)


def test_a_ticket_nobody_ran_anything_on_shows_no_runs_and_no_explanation(client):
    ticket_id = create_ticket(client)

    detail = client.get(f"/tickets/{ticket_id}").json()

    assert detail["automation_runs"] == NEVER_RUN
    assert detail["latest_explanation"] is None
    assert client.get(f"/tickets/{ticket_id}/explanation").status_code == 404


@pytest.mark.parametrize(
    ("automation", "reason"),
    [
        ("ticket_brief", "This ticket has no Linear issue to write a brief about."),
        ("pr_triage", "This ticket has no open pull request to triage."),
        ("explain_diff", "This ticket has no open pull request to explain."),
    ],
)
def test_a_run_with_nothing_to_work_on_is_refused_with_the_reason_and_starts_nothing(
    client, cron_settings, fake_processes, automation, reason
):
    """The button answers at once, rather than starting a worker that finds nothing."""
    ticket_id = create_ticket(client)

    refused = ask(client, ticket_id, automation)

    assert refused.status_code == 400, refused.content
    assert refused.json() == {"detail": reason}
    assert fake_processes.popen_calls == []
    assert client.get("/crons/runs").json() == []


def test_unknown_ticket_is_404_and_unknown_automation_is_422(client, fake_processes):
    ticket_id = create_ticket(client)

    assert ask(client, ticket_id + 1, "ticket_brief").status_code == 404
    assert ask(client, ticket_id, "make_coffee").status_code == 422
    assert fake_processes.popen_calls == []


def test_asking_records_an_on_demand_run_and_hands_it_to_a_detached_worker(
    client, cron_settings, fake_processes, linear_transport
):
    """202 with the run already ``running``; the work is a ``run_cron <id>`` worker.

    The run names the ticket and the automation, which is all the worker is given to
    go on. Asking again while it runs joins it with 200 and starts no second worker.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)

    run = asked(client, ticket.id, "ticket_brief")

    [worker] = fake_processes.popen_calls
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert worker.argv == [sys.executable, manage_py, "run_cron", str(run["id"])]
    assert worker.kwargs.get("start_new_session") is True
    recorded = client.get(f"/crons/runs/{run['id']}").json()
    assert recorded["kind"] == "on_demand"
    assert recorded["trigger"] == "api"
    assert recorded["ticket_id"] == ticket.id
    assert recorded["automation"] == "ticket_brief"
    # The worker has not started its session yet, so there is none to resume.
    assert run["sessions"] == []

    again = ask(client, ticket.id, "ticket_brief")

    assert again.status_code == 200, again.content
    assert again.json()["automation_runs"]["ticket_brief"]["id"] == run["id"]
    assert len(fake_processes.popen_calls) == 1


def test_single_flight_is_per_ticket_and_automation_and_apart_from_the_crons(
    client, cron_settings, fake_processes, linear_transport
):
    """A brief asked for on one ticket holds up nothing but that brief.

    Not the same automation on another ticket, not a pass, and not the header: an
    on-demand run in flight is not a pass in flight, so a pass still starts and the
    summary only reports the pass.
    """
    con7 = imported_linear_ticket(client, cron_settings, linear_transport)
    con8 = models.Ticket.objects.get(linear_identifier="CON-8")

    first = asked(client, con7.id, "ticket_brief")
    assert client.get("/crons/summary").json()["running"] is False
    second = asked(client, con8.id, "ticket_brief")
    started_pass = client.post("/crons/run")

    assert second["id"] != first["id"]
    assert started_pass.status_code == 202, started_pass.content
    assert started_pass.json()["kind"] == "pass"
    assert ask(client, con7.id, "ticket_brief").status_code == 200
    assert client.post("/crons/run").json()["id"] == started_pass.json()["id"]


def test_a_brief_on_demand_is_written_whatever_the_switch_and_replaces_the_old_one(
    client, cron_settings, fake_processes, linear_transport
):
    """Asking is the request: the switch is off, and the ticket is briefed anyway.

    The session is an ordinary brief session — the skill, the ticket's identifier,
    linked to the ticket and to the run. Asked again, a ticket that already has a
    brief gets a second session and the new paths, where the cron would pass it over.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    switched(client, ticket.id, ticket_brief=False)

    def brief(date: str) -> dict:
        return {
            "md_path": f"{cron_settings.BRIEFS_DIR}/{date}-CON-7.md",
            "html_path": f"{cron_settings.BRIEFS_DIR}/{date}-CON-7.html",
            "next_step": "diagnose",
            "summary": "CON-7 is a bug in the dispatcher.",
        }

    fake_processes.on("claude", stdout=fakes.claude_result(brief("2026-09-17")))
    ended = ran(client, ticket.id, "ticket_brief")

    assert ended["status"] == "finished"
    assert ended["summary"] == "1 brief"
    assert ended["problems"] == []
    assert ended["finished_at"] is not None
    assert briefed_identifiers(fake_processes) == ["CON-7"]
    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail["brief"]["html_path"].endswith("2026-09-17-CON-7.html")
    [session] = [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id]
    assert session["purpose"] == "ticket_brief"
    assert session["status"] == "finished"
    assert models.Session.objects.get(pk=session["session_id"]).cron_run_id == ended["id"]
    # The run names its session and where it ran: what the page needs to print
    # ``cd <directory> && claude --resume <session_id>``.
    assert ended["sessions"] == [
        {
            "session_id": session["session_id"],
            "name": session["name"],
            "directory": session["directory"],
        }
    ]

    fake_processes.on("claude", stdout=fakes.claude_result(brief("2026-09-18")))
    again = ran(client, ticket.id, "ticket_brief")

    assert again["id"] != ended["id"]
    assert briefed_identifiers(fake_processes) == ["CON-7", "CON-7"]
    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail["brief"]["html_path"].endswith("2026-09-18-CON-7.html")
    assert detail["automations"]["ticket_brief"] is False


def test_a_session_that_dies_is_reported_beside_the_run_that_started_it(
    client, cron_settings, fake_processes, linear_transport
):
    """The run finished; its session did not. The alert's sentence is the run's problem."""
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    fake_processes.on("claude", returncode=1, stderr="credit balance too low")

    ended = ran(client, ticket.id, "ticket_brief")

    assert ended["status"] == "finished"
    assert ended["problems"] == ["Brief for CON-7 failed: exited 1: credit balance too low"]
    assert client.get(f"/tickets/{ticket.id}").json()["brief"] is None


def test_a_run_that_cannot_start_for_want_of_a_setting_says_which(
    client, cron_settings, fake_processes, linear_transport
):
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    cron_settings.BRIEFS_DIR = ""

    ended = ran(client, ticket.id, "ticket_brief")

    assert ended["status"] == "finished"
    assert ended["summary"] == ""
    assert ended["problems"] == ["Skipped write ticket briefs: set BRIEFS_DIR."]
    assert fake_processes.calls_to("claude") == []


def test_a_run_whose_worker_died_reads_failed_and_the_button_works_again(
    client, cron_settings, fake_processes, linear_transport
):
    """Without the reap, one abandoned run would leave its button refusing for ever."""
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    abandoned = asked(client, ticket.id, "ticket_brief")
    fake_processes.alive = lambda pid: False

    fresh = ask(client, ticket.id, "ticket_brief")

    assert fresh.status_code == 202, fresh.content
    assert fresh.json()["automation_runs"]["ticket_brief"]["id"] != abandoned["id"]
    assert client.get(f"/crons/runs/{abandoned['id']}").json()["status"] == "failed"


def test_an_explanation_on_demand_needs_no_interval_and_becomes_the_tickets_latest(
    client, cron_settings, fake_processes
):
    """An unmarked PR on a ticket with explanations off is explained because it was asked.

    The ticket then names its latest explanation: the PR, the commit it explains and
    when, and ``GET /tickets/{id}/explanation`` serves the page. Asked again with the
    head unmoved it is written again — the cron would not — and the time moves.
    """
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    switched(client, ticket_id, explain_diff=False)
    assert pull_request["explain_diff_interval_minutes"] is None
    serve_view(fake_processes, pull_request["number"])
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        ended = ran(client, ticket_id, "explain_diff")

        assert ended["summary"] == "1 explanation"
        assert ended["problems"] == []
        [call] = explanation_calls(fake_processes)
        assert f"PR #{pull_request['number']}" in call.arg_after("-p")
        latest = client.get(f"/tickets/{ticket_id}").json()["latest_explanation"]
        assert latest["pull_request_id"] == pull_request["id"]
        assert latest["pull_request_number"] == pull_request["number"]
        assert latest["pull_request_url"] == pull_request["url"]
        assert latest["head_sha"] == pull_request["head_sha"]
        assert parse_datetime(latest["explained_at"]) == parse_datetime(START)
        page = client.get(f"/tickets/{ticket_id}/explanation")
        assert page.status_code == 200
        assert page["Content-Type"].startswith("text/html")
        assert b"<!doctype html>" in page.content

        clock.tick(timedelta(hours=2))
        ran(client, ticket_id, "explain_diff")

    assert len(explanation_calls(fake_processes)) == 2
    again = client.get(f"/tickets/{ticket_id}").json()["latest_explanation"]
    assert again["head_sha"] == pull_request["head_sha"]
    assert parse_datetime(again["explained_at"]) == parse_datetime(START) + timedelta(hours=2)


def test_an_explanation_run_that_stands_down_leaves_the_minute_crons_work_due(
    client, cron_settings, fake_processes
):
    """Standing down defers the clock-driven run's PRs; an on-demand run owes no such thing.

    The PR is marked and never checked, so it is due. A run a person asked for that
    cannot start must not mark it checked: the minute cron still owes it a look.
    """
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    mark(client, pull_request["id"], 10)
    cron_settings.CLAUDE_BIN = ""

    ended = ran(client, ticket_id, "explain_diff")

    assert ended["problems"] == ["Skipped explain pull request diffs: set CLAUDE_BIN."]
    row = models.PullRequest.objects.get(pk=pull_request["id"])
    assert row.explain_diff_checked_at is None


def test_a_pr_with_no_checkout_is_named_as_the_runs_problem(
    client, cron_settings, fake_processes
):
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    other = cron_settings.REPO_DIRS[pull_request["repo"]]
    cron_settings.REPO_DIRS = {"someone/else": other}

    ended = ran(client, ticket_id, "explain_diff")

    assert ended["summary"] == "0 explanations"
    assert ended["problems"] == [
        f"Could not explain PR #{pull_request['number']}: REPO_DIRS has no checkout for "
        f"{pull_request['repo']}."
    ]
    assert explanation_calls(fake_processes) == []


def test_a_triage_on_demand_rereads_the_comments_and_ignores_the_switch(
    client, cron_settings, fake_processes
):
    """The pass saw a silent PR; a reviewer has commented since, and triage is off.

    The run reads the feeds itself, so the comment the last pass never saw is triaged
    now, switch or no switch. Asked again there is nobody left waiting, so no session
    is started and the run says it dealt with nothing.
    """
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    assert pull_request["comment_count"] == 0
    switched(client, ticket_id, pr_triage=False)
    serve_pending_review(fake_processes, pull_request["number"])
    analysis = fakes.fixture_json("claude/triage_ok.json")["structured_output"]
    fake_processes.on("claude", stdout=fakes.claude_result(analysis))

    ended = ran(client, ticket_id, "pr_triage")

    assert ended["summary"] == "1 triage"
    assert ended["problems"] == []
    [call] = triage_calls(fake_processes)
    assert f"--pr {pull_request['number']}" in call.arg_after("-p")
    assert client.get(f"/tickets/{ticket_id}").json()["tasks"] != []

    again = ran(client, ticket_id, "pr_triage")

    assert again["summary"] == "0 triages"
    assert len(triage_calls(fake_processes)) == 1
