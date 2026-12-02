"""The cron's two triggers and the machinery under every run.

``POST /crons/import`` is the header's button: read Linear and GitHub for new tickets and
pull requests. ``POST /crons/tick`` is the clock a system cron line hits every minute; what
it starts is covered with the schedules (``test_automation_schedules``) and with the work
they do (``test_crons_triage``, ``test_crons_explain_diffs``). Both record a run and hand
it to a detached worker, and both keep to one run of their kind at a time.
"""

import sys

import httpx
import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction
from freezegun import freeze_time

from tracker import models
from tracker.services import crons
from tracker.tests.conftest import run_import
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    next_run_at,
    raise_ticket_for,
    switched_on,
    tick,
    ticked,
)
from tracker.tests.fakes import fixture_text
from tracker.tests.test_crons_prs import import_pull_requests, number_for, serve_feed

pytestmark = pytest.mark.django_db


def test_post_crons_import_starts_a_run_and_launches_a_detached_worker(
    client, cron_settings, fake_processes
):
    """The web request records the run; a detached worker does the work (§4 C5.1).

    ``runserver`` autoreloads, so an import done inside the Django process would be
    killed half-finished the next time a file is saved. The endpoint therefore answers
    202 with a run that is already ``running``, and the only thing it starts is one
    process at the ``popen`` boundary (S3): this project's ``manage.py run_cron <id>``
    under the interpreter now serving the request, in its own session so it outlives
    the reload. ``GET /crons/summary`` is how the header sees an import in flight.
    """
    response = client.post("/crons/import")

    assert response.status_code == 202, response.content
    run = response.json()
    assert run["status"] == "running"
    assert run["trigger"] == "api"
    assert run["kind"] == "import"

    [worker] = fake_processes.popen_calls
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert worker.argv == [sys.executable, manage_py, "run_cron", str(run["id"])]
    assert worker.kwargs.get("start_new_session") is True

    summary = client.get("/crons/summary").json()
    assert summary["running"] is True and summary["last_run"]["id"] == run["id"], summary


def test_a_second_import_while_one_runs_joins_it_with_200_and_launches_nothing(
    client, cron_settings, fake_processes
):
    """One import at a time; a second press joins it rather than failing (§4 C5.2).

    Two presses — two tabs, an impatient double click — would otherwise import the same
    tickets twice. A caller that arrives while one is in flight is told 200 with the run
    already going (202 is reserved for "I started one"), and no second worker starts.
    """
    first = client.post("/crons/import")
    assert first.status_code == 202, first.content

    second = client.post("/crons/import")

    assert second.status_code == 200, second.content
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["status"] == "running"
    assert len(fake_processes.popen_calls) == 1, fake_processes.popen_calls
    assert len(client.get("/crons/runs").json()) == 1


def test_an_import_whose_worker_is_gone_is_marked_failed_and_a_new_one_can_start(
    client, cron_settings, fake_processes
):
    """A worker can die without ever closing its run (§4 C5.3).

    The machine reboots, the lid closes mid-run: nothing gets the chance to write
    ``finished``, the row stays ``running`` for ever, and single flight then refuses
    every later press. So the next press asks the one question answerable from outside
    the worker, at the ``pid_alive`` boundary: is its process still there? When it is
    not, that run is closed as ``failed`` with a ``cron_error`` naming it, and the
    caller gets the fresh run it asked for.
    """
    abandoned = client.post("/crons/import")
    assert abandoned.json()["pid"] == fake_processes.popen_calls[0].pid
    fake_processes.alive = lambda pid: False

    started = client.post("/crons/import")

    assert started.status_code == 202, started.content
    assert started.json()["id"] != abandoned.json()["id"]
    runs = {run["id"]: run for run in client.get("/crons/runs").json()}
    assert runs[abandoned.json()["id"]]["status"] == "failed", runs
    assert runs[started.json()["id"]]["status"] == "running", runs
    [alert] = [
        alert
        for alert in client.get("/alerts").json()
        if alert["cron_run_id"] == abandoned.json()["id"]
    ]
    assert alert["kind"] == "cron_error", alert


def test_a_scheduled_run_whose_worker_is_gone_is_reaped_by_the_next_tick(
    client, cron_settings, fake_processes
):
    """The tick reaps a dead scheduled run before deciding whether to join one.

    Otherwise a worker killed mid-run would make every later tick join a run nobody is
    doing, and no schedule would fire again. The schedule it was working on was never
    given its turn, so it is still due, and the tick starts a fresh run for it.
    """
    ticket_id = raise_ticket_for(client, "CON-2386")
    switched_on(client, ticket_id, "pr_triage")
    with freeze_time(FIRST_SLOT):
        abandoned = client.post("/crons/tick")
    assert abandoned.status_code == 202, abandoned.content
    fake_processes.alive = lambda pid: False

    with freeze_time("2026-12-01 22:01:03"):
        started = client.post("/crons/tick")

    assert started.status_code == 202, started.content
    assert started.json()["id"] != abandoned.json()["id"]
    assert client.get(f"/crons/runs/{abandoned.json()['id']}").json()["status"] == "failed"
    assert len(fake_processes.popen_calls) == 2


def test_the_worker_does_the_import_the_endpoint_recorded_and_reports_what_it_brought_in(
    client, cron_settings, fake_processes, linear_transport
):
    """An import is two steps — tickets, then pull requests — and nothing else (§4 C5.4).

    The detached ``manage.py run_cron <id>`` is handed the id the endpoint answered with
    so it does *that* run; a worker that started its own would leave the recorded row
    ``running`` for ever. So afterwards there is exactly one run, the one handed out,
    and it is ``finished``.

    An import reads; it never pays for a session. Briefs are written only when a person
    asks for one and triage only on a ticket's schedule, so no ``claude`` is started
    here, however many tickets and comments arrive. ``summary`` is the one line the
    header shows, so it says what the import brought in, in the order the steps run.
    """
    linear_transport.serve("linear/assigned_two.json")
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    # Every PR has comments waiting on the user: work for a triage, which an import is not.
    serve_feed(fake_processes, "", fixture_text("gh/review_comments.json"))

    response = client.post("/crons/import")
    assert response.status_code == 202, response.content
    run_id = response.json()["id"]

    call_command("run_cron", str(run_id))

    [run] = client.get("/crons/runs").json()
    assert run["id"] == run_id
    assert run["status"] == "finished", run
    assert run["trigger"] == "api", run
    assert run["finished_at"] is not None, run
    assert run["summary"] == "2 tickets, 3 pull requests", run
    assert len(client.get("/tickets").json()) == 2
    assert len(client.get("/pull-requests").json()) == 3
    assert fake_processes.calls_to("claude") == [], fake_processes.argvs_to("claude")
    assert [a for a in client.get("/alerts").json() if a["kind"] == "cron_error"] == []


def test_an_unreachable_linear_costs_the_import_only_its_ticket_step(
    client, cron_settings, fake_processes, linear_transport
):
    """One bad step must not cost the whole run (§2, §4 C5.5).

    The network is down for Linear, which is a surprise from outside our code: it may
    not escape as a traceback into a worker nobody reads. The run still finishes, the
    pull requests still come in, and the alert carries what actually went wrong, so the
    operator can tell a dead network from a bad key.
    """
    linear_transport.fail(httpx.ConnectError("connection refused"))
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")

    run = run_import(client)

    assert run["status"] == "finished", run
    assert run["summary"] == "3 pull requests", run
    [alert] = [a for a in client.get("/alerts").json() if a["kind"] == "cron_error"]
    assert alert["message"].startswith("Failed import tickets from Linear:"), alert
    assert "connection refused" in alert["message"], alert


def test_an_import_never_needs_a_checkout(
    client, cron_settings, fake_processes, linear_transport
):
    """A ``REPO_DIRS`` entry pointing nowhere stops sessions, not reading Linear and GitHub.

    The checkout is only where a session runs, and an import starts none, so it neither
    stands down for a missing checkout nor raises an alert about one.
    """
    linear_transport.serve("linear/assigned_two.json")
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    cron_settings.REPO_DIRS = {"mosaic-avantos/avantos": "/nonexistent/checkout"}

    run = run_import(client)

    assert run["summary"] == "2 tickets, 3 pull requests", run
    assert [a for a in client.get("/alerts").json() if a["kind"] == "cron_error"] == []


def test_an_import_and_a_tick_can_be_in_flight_together_but_not_two_of_either(
    client, cron_settings, fake_processes
):
    """Single flight is per kind, and the header only ever reports imports.

    An import in flight is no reason for the minute's tick to wait, nor the other way
    round: both answer 202 and start their own worker, and a second trigger of either
    joins its own run. A scheduled run starts whenever a ticket falls due, so a header
    that reported those would read "running" for much of the day and hide the import a
    person pressed the button to start: the summary stays about imports.

    The endpoints check before they insert; the database is the last word, and refuses
    a second running row of the same kind while accepting one of the other.
    """
    ticket_id = raise_ticket_for(client, "CON-2386")
    switched_on(client, ticket_id, "pr_triage")

    with freeze_time(FIRST_SLOT):
        scheduled = client.post("/crons/tick")
        assert scheduled.status_code == 202, scheduled.content
        assert client.get("/crons/summary").json() == {"running": False, "last_run": None}

        imported = client.post("/crons/import")
        assert imported.status_code == 202, imported.content
        summary = client.get("/crons/summary").json()
        assert summary["running"] is True and summary["last_run"]["id"] == imported.json()["id"]

        assert client.post("/crons/import").json()["id"] == imported.json()["id"]
        assert client.post("/crons/tick").json()["id"] == scheduled.json()["id"]
    assert len(fake_processes.popen_calls) == 2, fake_processes.popen_calls

    running = [run for run in client.get("/crons/runs").json() if run["status"] == "running"]
    assert sorted(run["kind"] for run in running) == ["import", "scheduled"], running
    for kind in (models.CronRunKind.IMPORT, models.CronRunKind.SCHEDULED):
        with pytest.raises(IntegrityError), transaction.atomic():
            crons.start_run(models.CronRunTrigger.COMMAND, kind=kind)


def test_the_header_summary_reports_the_last_import_not_the_last_scheduled_run(
    client, cron_settings, fake_processes, linear_transport
):
    """A finished import stays the header's "last run" however many ticks come after it."""
    linear_transport.serve("linear/assigned_two.json")
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    imported = run_import(client)
    ticket_id = raise_ticket_for(client, "CON-2386")
    switched_on(client, ticket_id, "pr_triage")

    ticked(client, FIRST_SLOT)

    summary = client.get("/crons/summary").json()
    assert summary["running"] is False
    assert summary["last_run"]["id"] == imported["id"], summary
    assert summary["last_run"]["summary"] == "2 tickets, 3 pull requests", summary


STEPS = {"pr_triage": "triage pull request comments", "explain_diff": "explain pull request diffs"}
NEXT_SLOT = {"pr_triage": "2026-12-01T22:10:00+00:00", "explain_diff": "2026-12-01T23:00:00+00:00"}


@pytest.mark.parametrize("automation", ["pr_triage", "explain_diff"])
def test_a_scheduled_step_that_raises_is_alerted_once_and_waits_for_its_next_slot(
    client, cron_settings, fake_processes, automation
):
    """A step that blows up gives its due schedules their turn, as one that stood down does.

    ``gh pr view`` answers with an object that describes no pull request, which no step
    was written to expect, so the step raises. The run still finishes, with one alert
    quoting the error. Left due, the schedule would walk into the same failure at the
    next minute's tick and write the same alert every minute until somebody noticed; it
    waits for its next slot instead, so the tick at 5:01 has nothing due.
    """
    number = number_for("CON-2386")
    ticket_id = raise_ticket_for(client, "CON-2386")
    import_pull_requests(client, cron_settings, fake_processes)
    switched_on(client, ticket_id, automation)
    fake_processes.on("gh", "pr", "view", str(number), stdout="{}")

    run = ticked(client, FIRST_SLOT)

    assert run["status"] == "finished", run
    [alert] = [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alert["kind"] == "cron_error", alert
    assert alert["message"].startswith(f"Failed {STEPS[automation]}:"), alert
    assert fake_processes.calls_to("claude") == []
    assert next_run_at(ticket_id, automation) == NEXT_SLOT[automation]
    assert tick(client, "2026-12-01 22:01:03").status_code == 204


def test_an_on_demand_run_that_raises_leaves_the_tickets_due_schedule_due(
    client, cron_settings, fake_processes
):
    """Only a scheduled run settles schedules; a button pressed in the same minute does not.

    The ticket's triage is due at 5:00 PM and a person presses the triage button at
    5:00 too. Their run raises. That run was not the clock's turn, so the schedule is
    still due and the next tick starts a run for it.
    """
    number = number_for("CON-2386")
    ticket_id = raise_ticket_for(client, "CON-2386")
    import_pull_requests(client, cron_settings, fake_processes)
    switched_on(client, ticket_id, "pr_triage")
    fake_processes.on("gh", "pr", "view", str(number), stdout="{}")

    with freeze_time(FIRST_SLOT):
        pressed = client.post(f"/tickets/{ticket_id}/automations/pr_triage/run")
        assert pressed.status_code == 202, pressed.content
        run_id = pressed.json()["automation_runs"]["pr_triage"]["id"]
        call_command("run_cron", str(run_id))

    ended = client.get(f"/tickets/{ticket_id}").json()["automation_runs"]["pr_triage"]
    assert ended["id"] == run_id and ended["status"] == "finished", ended
    [problem] = ended["problems"]
    assert problem.startswith("Failed triage pull request comments:"), problem
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:00:00+00:00"
    assert tick(client, "2026-12-01 22:00:30").status_code == 202


def test_an_import_that_raises_leaves_every_schedule_as_it_was(
    client, cron_settings, fake_processes, linear_transport
):
    """An import's failure is the import's: the clock is still owed its due schedules."""
    ticket_id = raise_ticket_for(client, "CON-2386")
    switched_on(client, ticket_id, "pr_triage", "explain_diff")
    linear_transport.fail(httpx.ConnectError("connection refused"))

    with freeze_time(FIRST_SLOT):
        run = run_import(client)

    assert any(
        a["message"].startswith("Failed import tickets from Linear:")
        for a in client.get("/alerts").json()
        if a["cron_run_id"] == run["id"]
    )
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:00:00+00:00"
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T22:00:00+00:00"
