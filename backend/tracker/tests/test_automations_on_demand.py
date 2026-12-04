import sys
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils.dateparse import parse_datetime
from freezegun import freeze_time

from tracker import models, schemas
from tracker.services import crons
from tracker.tests import fakes
from tracker.tests.conftest import run_import
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    create_ticket,
    next_run_at,
    raise_ticket_for,
    switched_on,
)
from tracker.tests.test_crons_briefs import briefed_identifiers
from tracker.tests.test_crons_explain_diffs import (
    EXPLAINED_IDENTIFIER,
    answer_explanations,
    explanation_calls,
)
from tracker.tests.test_crons_prs import (
    import_pull_requests,
    number_for,
    serve_feed,
    views_of,
)
from tracker.tests.test_crons_triage import feed_for, serve_pending_review, triage_calls

pytestmark = pytest.mark.django_db

NEVER_RUN = {"ticket_brief": None, "pr_triage": None, "explain_diff": None}

START = "2026-12-01T21:58:00Z"
"""When the buttons in these tests are pressed: 4:58 PM Eastern, before any slot."""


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
    """A ticket brought in from Linear by an import, which never briefs anybody."""
    linear_transport.serve("linear/assigned_page1.json")
    run_import(client)
    return models.Ticket.objects.get(linear_identifier=identifier)


def ticket_with_pull_request(client, cron_settings, fake_processes) -> tuple[int, dict]:
    """A hand-raised ticket and the imported open PR whose branch names it."""
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    pull_request = import_pull_requests(client, cron_settings, fake_processes)[
        number_for(EXPLAINED_IDENTIFIER)
    ]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    return ticket_id, pull_request


def test_every_automation_can_be_run_on_demand():
    """An automation added to the enum without its step would be a button that 500s.

    The ticket checks, the brief's sections and the custom prompt are run by the same
    button machinery, so they are held to it too. And every automation has a place on
    the ticket to show its last run, the brief included although it has no schedule: a
    button whose run the page cannot show is one nobody can follow. The same goes for
    every section.
    """
    assert set(crons.ON_DEMAND_STEPS) == (
        set(models.Automation)
        | set(models.TicketCheck)
        | set(models.BriefSection)
        | set(models.TicketPrompt)
    )
    assert set(schemas.TicketAutomationRuns.model_fields) == set(models.Automation.values)
    assert set(schemas.TicketBriefSectionRuns.model_fields) == set(
        models.BriefSection.values
    )
    assert set(schemas.TicketBriefSections.model_fields) == set(models.BriefSection.values)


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

    Not the same automation on another ticket, not an import, and not the header: an
    on-demand run in flight is not an import in flight, so an import still starts and
    the summary only reports the import.
    """
    con7 = imported_linear_ticket(client, cron_settings, linear_transport)
    con8 = models.Ticket.objects.get(linear_identifier="CON-8")

    first = asked(client, con7.id, "ticket_brief")
    assert client.get("/crons/summary").json()["running"] is False
    second = asked(client, con8.id, "ticket_brief")
    started_import = client.post("/crons/import")

    assert second["id"] != first["id"]
    assert started_import.status_code == 202, started_import.content
    assert started_import.json()["kind"] == "import"
    assert ask(client, con7.id, "ticket_brief").status_code == 200
    assert client.post("/crons/import").json()["id"] == started_import.json()["id"]


def test_a_brief_on_demand_is_written_and_asking_again_replaces_it(
    client, cron_settings, fake_processes, linear_transport
):
    """A button is the only way a brief is written, and pressing it again rewrites it.

    The session is an ordinary brief session — the skill, the ticket's identifier,
    linked to the ticket and to the run. Asked again, a ticket that already has a brief
    gets a second session and the new paths: a person who wanted the old one would not
    have asked.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)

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


def test_an_explanation_on_demand_needs_no_schedule_and_becomes_the_tickets_latest(
    client, cron_settings, fake_processes
):
    """A ticket whose explain schedule is off is explained because somebody asked.

    The ticket then names its latest explanation: the PR, the commit it explains and
    when, and ``GET /tickets/{id}/explanation`` serves the page. Asked again with the
    head unmoved it is written again — the schedule would pass it over, since its head
    is explained — and the time moves.
    """
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    assert client.get(f"/tickets/{ticket_id}").json()["automations"]["explain_diff"][
        "enabled"
    ] is False
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        ended = ran(client, ticket_id, "explain_diff")

        assert ended["summary"] == "1 explanation"
        assert ended["problems"] == []
        [call] = explanation_calls(fake_processes)
        assert f"PR #{pull_request['number']}" in call.arg_after("-p")
        assert len(views_of(fake_processes, pull_request["number"])) == 1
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


def test_an_explanation_run_that_stands_down_leaves_the_tickets_due_schedule_due(
    client, cron_settings, fake_processes
):
    """Standing down settles the clock's due work; a run a person asked for owes no such thing.

    The ticket's explain schedule is due at 5:00 PM and a person presses the button at
    5:00 with ``CLAUDE_BIN`` blank. Their run says why it could not start, and must not
    use up the schedule's turn: the clock still owes the ticket a look, so the schedule
    is still due.
    """
    ticket_id, _pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    switched_on(client, ticket_id, "explain_diff")
    cron_settings.CLAUDE_BIN = ""

    with freeze_time(FIRST_SLOT):
        ended = ran(client, ticket_id, "explain_diff")

    assert ended["problems"] == ["Skipped explain pull request diffs: set CLAUDE_BIN."]
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T22:00:00+00:00"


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


def test_a_triage_on_demand_rereads_the_comments_whatever_the_schedule(
    client, cron_settings, fake_processes
):
    """The import saw a silent PR; a reviewer has commented since, and triage is off.

    The run asks GitHub about the PR and reads its feeds itself, so the comment the
    import never saw is triaged now, schedule or no schedule. Asked again there is
    nobody left waiting, so no session is started and the run says it dealt with
    nothing.
    """
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    assert pull_request["comment_count"] == 0
    assert client.get(f"/tickets/{ticket_id}").json()["automations"]["pr_triage"][
        "enabled"
    ] is False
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


def test_a_triage_on_demand_that_runs_out_of_allowance_says_what_it_left(
    client, cron_settings, fake_processes
):
    """A run a person asked for has no next minute, so what it could not reach is said.

    The ticket has two PRs with comments waiting and a run may start one session. The
    clock would leave the second for the next minute and say nothing; a button's run
    has no next minute, so it tells the person in a problem beside the run.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    ticket_id, pull_request = ticket_with_pull_request(client, cron_settings, fake_processes)
    other = number_for("CON-2223")
    other_id = next(pr["id"] for pr in client.get("/pull-requests").json() if pr["number"] == other)
    linked = client.patch(
        f"/pull-requests/{other_id}", json={"ticket_id": ticket_id, "actor_session_id": "human"}
    )
    assert linked.status_code == 200, linked.content
    serve_feed(fake_processes, f"/pulls/{pull_request['number']}/comments", feed_for(pull_request["number"], 0))
    serve_feed(fake_processes, f"/pulls/{other}/comments", feed_for(other, 1_000))
    analysis = fakes.fixture_json("claude/triage_ok.json")["structured_output"]
    fake_processes.on("claude", stdout=fakes.claude_result(analysis))

    ended = ran(client, ticket_id, "pr_triage")

    assert ended["summary"] == "1 triage"
    assert len(triage_calls(fake_processes)) == 1
    [problem] = ended["problems"]
    assert problem.startswith("Left 1 pull request for another run:"), problem
