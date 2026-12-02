"""Per-ticket automation schedules, and the tick that asks which of them are due.

What a due schedule then *does* — the triage, the explanation — is covered where those
are (``test_crons_triage``, ``test_crons_explain_diffs``). Here it is the clock itself:
setting a schedule, what it says about its next runs, and when the tick starts a run.
"""

import sys

import pytest
from django.core.management import call_command
from django.utils import timezone
from freezegun import freeze_time

from tracker import models, schemas
from tracker.services import automations
from tracker.tests.conftest import register_session, run_scheduled

pytestmark = pytest.mark.django_db

# A Tuesday afternoon in Eastern time (UTC-5 in December): 4:57 PM EST.
NOW = "2026-12-01 21:57:00"

ALL_OFF = {
    "pr_triage": {"enabled": False, "cron": "*/10 * * * *", "next_runs": []},
    "explain_diff": {"enabled": False, "cron": "0 * * * *", "next_runs": []},
}


FIRST_SLOT = "2026-12-01 22:00:03"
"""Just after both default schedules' first slot once turned on at ``NOW``: 5:00 PM."""

SECOND_SLOT = "2026-12-01 22:10:03"
"""Triage's second slot (every ten minutes); explanations are not due again until 6 PM."""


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


def schedule(client, ticket_id: int, actor: str = "human", **changes):
    return client.patch(
        f"/tickets/{ticket_id}/automations",
        json={**changes, "actor_session_id": actor},
    )


def scheduled(client, ticket_id: int, **changes) -> dict:
    response = schedule(client, ticket_id, **changes)
    assert response.status_code == 200, response.content
    return response.json()


def switched_on(client, ticket_id: int, *automations: str, at: str = NOW) -> dict:
    """Turn these schedules on at ``at``, at their default expressions.

    Each then waits for its first slot after ``at``: from ``NOW`` that is 5:00 PM for
    both, which ``FIRST_SLOT`` is just past.
    """
    with freeze_time(at):
        return scheduled(
            client, ticket_id, **{automation: {"enabled": True} for automation in automations}
        )


def run_due(client, at: str) -> dict:
    """The scheduled run the tick at ``at`` would hand its worker, done in-process."""
    with freeze_time(at):
        return run_scheduled(client)


def tick(client, at: str):
    """``POST /crons/tick`` at ``at``, as the system cron line does once a minute.

    When it starts a run (202), that run is then done in-process, as the detached worker
    it handed the id to would do it, still at ``at``. Returns the tick's response.
    """
    with freeze_time(at):
        response = client.post("/crons/tick")
        if response.status_code == 202:
            call_command("run_cron", str(response.json()["id"]))
    return response


def ticked(client, at: str) -> dict:
    """``tick`` at ``at``, expecting it to start a run; that run, once its worker is done."""
    response = tick(client, at)
    assert response.status_code == 202, response.content
    return client.get(f"/crons/runs/{response.json()['id']}").json()


def next_run_at(ticket_id: int, automation: str) -> str | None:
    """The slot a ticket's schedule is waiting for, as an ISO instant (UTC)."""
    row = models.AutomationSchedule.objects.get(ticket_id=ticket_id, automation=automation)
    return row.next_run_at.isoformat() if row.next_run_at else None


def field_changes(ticket: dict) -> list[str]:
    return [entry["body"] for entry in ticket["timeline"] if entry["kind"] == "field_change"]


def test_the_api_names_a_schedule_for_every_scheduled_automation():
    """The tuple is the list of scheduled automations; the wire shapes must not fall behind.

    One added to ``SCHEDULED_AUTOMATIONS`` without its field here would be a schedule
    no ticket could ever turn on, and nothing else would say so. A brief has no
    schedule, so it must not have a field either.
    """
    scheduled_values = {automation.value for automation in models.SCHEDULED_AUTOMATIONS}
    assert set(schemas.TicketAutomations.model_fields) == scheduled_values
    assert set(schemas.TicketAutomationsIn.model_fields) == scheduled_values | {
        "actor_session_id"
    }
    assert set(schemas.TicketAutomationSwitches.model_fields) == scheduled_values
    assert set(automations.DEFAULT_CRON) == set(models.SCHEDULED_AUTOMATIONS)
    assert set(automations.LABELS) == set(models.SCHEDULED_AUTOMATIONS)


def test_every_schedule_is_off_on_a_new_ticket_with_its_default_expression(client):
    """Nothing runs on a ticket until a person turns it on.

    The default expression is still shown — triage every ten minutes, explanations
    every hour — because it is what turning the schedule on would use. An off schedule
    has no next run, so none is listed. The list endpoint says the same as the detail.
    """
    ticket_id = create_ticket(client)

    assert client.get(f"/tickets/{ticket_id}").json()["automations"] == ALL_OFF
    assert client.get("/tickets").json()[0]["automations"] == ALL_OFF
    assert not models.AutomationSchedule.objects.exists()


@freeze_time(NOW)
def test_turning_a_schedule_on_lists_its_next_three_runs(client):
    """An enabled schedule says when it will fire next, soonest first.

    It is 4:57 PM Eastern, so "every ten minutes" next fires at 5:00, 5:10 and 5:20 PM
    — returned as instants, which the page prints in Eastern time. The slot the tick
    waits for is the first of them: turning a schedule on asks for its next slot, not
    for a run this minute.
    """
    ticket_id = create_ticket(client)

    ticket = scheduled(client, ticket_id, pr_triage={"enabled": True})

    assert ticket["automations"]["pr_triage"] == {
        "enabled": True,
        "cron": "*/10 * * * *",
        "next_runs": [
            "2026-12-01T22:00:00Z",
            "2026-12-01T22:10:00Z",
            "2026-12-01T22:20:00Z",
        ],
    }
    assert ticket["automations"]["explain_diff"] == ALL_OFF["explain_diff"]
    row = models.AutomationSchedule.objects.get()
    assert row.next_run_at.isoformat() == "2026-12-01T22:00:00+00:00"
    assert field_changes(ticket) == ["human turned on PR comment triage (*/10 * * * *)"]


@freeze_time(NOW)
def test_a_schedule_is_read_in_eastern_time(client):
    """"0 9 * * *" is nine in the morning in ``CRON_TIME_ZONE``, not nine UTC.

    The server's clock is UTC and the person reading the schedule is not, so the
    expression is walked in the configured zone: 9:00 AM EST is 14:00 UTC.
    """
    ticket_id = create_ticket(client)

    ticket = scheduled(
        client, ticket_id, explain_diff={"enabled": True, "cron": "0 9 * * *"}
    )

    assert ticket["automations"]["explain_diff"]["next_runs"] == [
        "2026-12-02T14:00:00Z",
        "2026-12-03T14:00:00Z",
        "2026-12-04T14:00:00Z",
    ]


@freeze_time(NOW)
def test_changing_the_expression_moves_the_next_run_and_is_recorded(client):
    """A new expression replaces the slot the old one was waiting for.

    Each thing that moved is its own timeline entry, so the ticket's history can answer
    "who made this hourly?". Extra spaces are tidied away rather than stored.
    """
    ticket_id = create_ticket(client)
    scheduled(client, ticket_id, pr_triage={"enabled": True})

    ticket = scheduled(client, ticket_id, pr_triage={"cron": " 30  * * * * "})

    assert ticket["automations"]["pr_triage"]["cron"] == "30 * * * *"
    assert ticket["automations"]["pr_triage"]["next_runs"][0] == "2026-12-01T22:30:00Z"
    assert field_changes(ticket) == [
        "human turned on PR comment triage (*/10 * * * *)",
        "human changed the schedule of PR comment triage from */10 * * * * to 30 * * * *",
    ]


def test_turning_a_schedule_off_clears_its_next_run_and_keeps_its_expression(client):
    """Off means the tick has nothing to wait for; the expression is kept for next time."""
    ticket_id = create_ticket(client)
    scheduled(client, ticket_id, pr_triage={"enabled": True, "cron": "5 * * * *"})

    ticket = scheduled(client, ticket_id, pr_triage={"enabled": False})

    assert ticket["automations"]["pr_triage"] == {
        "enabled": False,
        "cron": "5 * * * *",
        "next_runs": [],
    }
    assert models.AutomationSchedule.objects.get().next_run_at is None
    assert field_changes(ticket)[-1] == "human turned off PR comment triage"


def test_asking_for_what_is_already_so_writes_nothing(client):
    """A caller can send the whole set every time without filling the timeline.

    A no-op is a 200 that changes nothing at all: no timeline entry, the same slot, and
    no bump of the ticket's ``updated_at`` (A3), so the list does not reorder itself
    around a form that was merely saved again.
    """
    ticket_id = create_ticket(client)
    before = scheduled(client, ticket_id, pr_triage={"enabled": True})

    for changes in (
        {"pr_triage": {"enabled": True, "cron": "*/10 * * * *"}},
        {"explain_diff": {"enabled": False}},
        {},
    ):
        again = scheduled(client, ticket_id, **changes)
        assert again["timeline"] == before["timeline"]
        assert again["automations"] == before["automations"]
        assert again["updated_at"] == before["updated_at"]
    assert len(field_changes(before)) == 1


def test_a_schedule_change_is_written_in_the_name_of_the_session_that_made_it(client):
    """The timeline answers "who made this hourly?" with the session's own name."""
    session_id = "5e1d9c3a-7b24-4f60-a8d1-2c9e6f0b4a73"
    name = register_session(client, session_id=session_id)["name"]
    ticket_id = create_ticket(client)

    ticket = scheduled(client, ticket_id, actor=session_id, explain_diff={"enabled": True})

    [entry] = ticket["timeline"]
    assert entry["kind"] == "field_change"
    assert entry["actor"]["session_id"] == session_id
    assert entry["body"] == f"{name} turned on diff explanations (0 * * * *)"


@pytest.mark.parametrize(
    "cron",
    [
        "nope",
        "* * * *",  # four fields
        "* * * * * *",  # six: seconds could never be honoured by a minute's tick
        "61 * * * *",
        "0 0 31 2 *",  # the 31st of February never comes
        "",
    ],
)
def test_an_expression_that_cannot_be_scheduled_is_refused(client, cron):
    """Refused at the request, not found minutes later by an unattended run."""
    ticket_id = create_ticket(client)

    response = schedule(client, ticket_id, pr_triage={"enabled": True, "cron": cron})

    assert response.status_code == 422, response.content
    assert not models.AutomationSchedule.objects.exists()


@pytest.mark.parametrize(
    "body", [{"pr_triage": None}, {"pr_triage": {"enabled": None}}, {"ticket_brief": {}}]
)
def test_a_null_or_an_unknown_automation_changes_nothing(client, body):
    """Null is not "off", and a brief has no schedule to set."""
    ticket_id = create_ticket(client)

    response = schedule(client, ticket_id, **body)

    assert response.status_code in (200, 422), response.content
    assert client.get(f"/tickets/{ticket_id}").json()["automations"] == ALL_OFF


def test_setting_a_schedule_names_its_actor(client):
    """A ticket write like any other: 404 for the ticket first, then 400 for the actor."""
    ticket_id = create_ticket(client)

    assert schedule(client, 9999, pr_triage={"enabled": True}).status_code == 404
    unknown = schedule(client, ticket_id, actor="nobody", pr_triage={"enabled": True})
    assert unknown.status_code == 400, unknown.content
    assert not models.AutomationSchedule.objects.exists()


def test_the_tick_answers_204_and_records_nothing_when_nothing_is_due(
    client, cron_settings, fake_processes
):
    """A row per minute saying "nothing was due" would bury the runs that did something.

    A schedule that is on but whose slot has not come is not due either.
    """
    ticket_id = create_ticket(client)
    with freeze_time(NOW):
        scheduled(client, ticket_id, pr_triage={"enabled": True})
        response = client.post("/crons/tick")

    assert response.status_code == 204, response.content
    assert not models.CronRun.objects.exists()
    assert fake_processes.popen_calls == []


def test_the_tick_starts_a_scheduled_run_when_a_slot_has_come(
    client, cron_settings, fake_processes
):
    """The slot was 5:00 PM; the tick at 5:00 starts one detached worker for the run."""
    ticket_id = create_ticket(client)
    with freeze_time(NOW):
        scheduled(client, ticket_id, pr_triage={"enabled": True})

    with freeze_time("2026-12-01 22:00:03"):
        response = client.post("/crons/tick")

    assert response.status_code == 202, response.content
    run = response.json()
    assert run["kind"] == "scheduled"
    assert run["status"] == "running"
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert [call.argv for call in fake_processes.popen_calls] == [
        [sys.executable, manage_py, "run_cron", str(run["id"])]
    ]


def test_a_tick_during_a_scheduled_run_joins_it_and_starts_nothing(
    client, cron_settings, fake_processes
):
    """One scheduled run at a time: the next minute's tick follows the one in flight."""
    ticket_id = create_ticket(client)
    with freeze_time(NOW):
        scheduled(client, ticket_id, pr_triage={"enabled": True})
    with freeze_time("2026-12-01 22:00:03"):
        first = client.post("/crons/tick")
    with freeze_time("2026-12-01 22:01:03"):
        second = client.post("/crons/tick")

    assert second.status_code == 200, second.content
    assert second.json()["id"] == first.json()["id"]
    assert len(fake_processes.popen_calls) == 1


def test_an_import_in_flight_does_not_hold_up_the_tick(
    client, cron_settings, fake_processes
):
    """Single flight is per kind: an import and the clock are different jobs."""
    ticket_id = create_ticket(client)
    with freeze_time(NOW):
        scheduled(client, ticket_id, pr_triage={"enabled": True})
    assert client.post("/crons/import").status_code == 202

    with freeze_time("2026-12-01 22:00:03"):
        response = client.post("/crons/tick")

    assert response.status_code == 202, response.content
    assert {run.kind for run in models.CronRun.objects.all()} == {"import", "scheduled"}


def test_a_missed_slot_is_made_up_for_once(client):
    """Three slots went by while nothing ticked; the schedule is due once, not thrice.

    ``advance`` counts the next slot from now, so a morning's backlog of missed slots
    is one run and then the schedule is back on its clock.
    """
    ticket_id = create_ticket(client)
    with freeze_time(NOW):
        scheduled(client, ticket_id, pr_triage={"enabled": True})

    with freeze_time("2026-12-01 22:34:00"):

        due = automations.due(models.Automation.PR_TRIAGE, timezone.now())
        assert [row.ticket_id for row in due] == [ticket_id]
        automations.advance(due[0])
        assert automations.due(models.Automation.PR_TRIAGE, timezone.now()) == []

    assert (
        models.AutomationSchedule.objects.get().next_run_at.isoformat()
        == "2026-12-01T22:40:00+00:00"
    )
