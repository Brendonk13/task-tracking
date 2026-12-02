"""``POST /tickets/import``: a person names Linear issues by URL and they become tickets.

The header's import only reads the open issues assigned to one person, so this is the
way in for everything else. Linear is faked
at its HTTP boundary (``linear_transport``), so the query and the parsing run for real.
"""

import httpx
import pytest
from freezegun import freeze_time

from tracker import models
from tracker.tests import fakes
from tracker.tests.conftest import register_session
from tracker.tests.fakes import fixture_json
from tracker.tests.test_automation_schedules import FIRST_SLOT, NOW, next_run_at
from tracker.tests.test_automations_on_demand import ran

pytestmark = pytest.mark.django_db

CON9 = fixture_json("linear/issue_con9.json")["data"]["issue"]


OFF = {
    "pr_triage": {"enabled": False, "cron": "*/10 * * * *", "next_runs": []},
    "explain_diff": {"enabled": False, "cron": "0 * * * *", "next_runs": []},
}
"""Every schedule of a ticket nobody has switched anything on for."""


def import_urls(client, *urls, **body):
    response = client.post("/tickets/import", json={"urls": list(urls), **body})
    assert response.status_code == 200, response.content
    return response.json()


def brief_on_demand(client, ticket_id: int) -> dict:
    """Press the ticket's brief button and do the run its worker would do."""
    return ran(client, ticket_id, "ticket_brief")


def test_a_started_issue_is_imported_with_its_values_tags_and_a_new_ticket_alert(
    client, cron_settings, linear_transport
):
    """A person asked for the issue, so it comes in — with the Linear column it is in.

    The column is stored the same way the header's import stores it, because it is what
    decides whether the list hides the ticket as backlog, however the ticket arrived.
    """
    linear_transport.serve("linear/issue_con9.json")

    [result] = import_urls(client, CON9["url"])

    assert result["outcome"] == "imported"
    assert result["url"] == CON9["url"]
    assert result["message"] is None
    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["linear_identifier"] == "CON-9"
    assert ticket["title"] == "Retry the webhook when the partner answers 503"
    assert ticket["priority"] == "high"
    assert ticket["project"] == "Action Platform"
    assert ticket["labels"] == ["backend"]
    assert ticket["linear_state_name"] == CON9["state"]["name"]
    assert ticket["linear_state_type"] == CON9["state"]["type"]

    alerts = client.get("/alerts").json()
    assert [(a["kind"], a["message"]) for a in alerts] == [
        ("new_ticket", "Imported CON-9: Retry the webhook when the partner answers 503")
    ]


def test_the_issue_is_asked_for_by_the_identifier_in_the_url(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_con9.json")

    import_urls(client, CON9["url"])

    [body] = linear_transport.bodies
    assert body["variables"] == {"id": "CON-9"}
    assert "issue(id: $id)" in body["query"]


def test_an_issue_already_imported_is_reported_as_existing_and_left_alone(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_con9.json")
    [first] = import_urls(client, CON9["url"])
    before = client.get(f"/tickets/{first['ticket_id']}").json()

    [again] = import_urls(client, CON9["url"])

    assert again["outcome"] == "exists"
    assert again["ticket_id"] == first["ticket_id"]
    assert client.get(f"/tickets/{first['ticket_id']}").json() == before
    assert len(client.get("/alerts").json()) == 1


def test_a_hand_made_ticket_for_the_issue_is_adopted(
    client, cron_settings, linear_transport
):
    created = client.post(
        "/tickets",
        json={
            "title": "Webhook retries",
            "linear_url": CON9["url"],
            "actor_session_id": "human",
        },
    )
    assert created.status_code == 201, created.content
    linear_transport.serve("linear/issue_con9.json")

    [result] = import_urls(client, CON9["url"])

    assert result["outcome"] == "adopted"
    assert result["ticket_id"] == created.json()["id"]
    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["title"] == "Webhook retries"
    assert ticket["linear_identifier"] == "CON-9"
    assert ticket["linear_state_type"] == CON9["state"]["type"]
    assert len(client.get("/tickets").json()) == 1


def test_a_url_with_no_issue_identifier_is_invalid_and_linear_is_not_asked(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_con9.json")

    [result] = import_urls(client, "https://linear.app/avantos/project/action-platform")

    assert result["outcome"] == "invalid_url"
    assert result["ticket_id"] is None
    assert result["message"]
    assert linear_transport.requests == []


def test_an_issue_linear_does_not_have_is_not_found(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_not_found.json")

    [result] = import_urls(client, "https://linear.app/avantos/issue/CON-404/gone")

    assert result["outcome"] == "not_found"
    assert result["ticket_id"] is None
    assert "CON-404" in result["message"]
    assert client.get("/tickets").json() == []


def test_each_url_is_answered_in_order_and_a_repeated_url_once(
    client, cron_settings, linear_transport
):
    linear_transport.serve("linear/issue_con9.json")
    bad = "not a url"

    results = import_urls(client, CON9["url"], bad, CON9["url"])

    assert [(r["url"], r["outcome"]) for r in results] == [
        (CON9["url"], "imported"),
        (bad, "invalid_url"),
    ]
    assert len(linear_transport.requests) == 1


def test_without_a_linear_api_key_the_import_is_refused_with_400(
    client, cron_settings, linear_transport
):
    cron_settings.LINEAR_API_KEY = ""

    response = client.post("/tickets/import", json={"urls": [CON9["url"]]})

    assert response.status_code == 400
    assert "LINEAR_API_KEY" in response.json()["detail"]


@pytest.mark.parametrize("failure", ["auth_error", "unreachable"])
def test_linear_failing_answers_502_and_imports_nothing(
    client, cron_settings, linear_transport, failure
):
    """A rejected key is not "not found": only Linear's own not-found answer is."""
    if failure == "auth_error":
        linear_transport.serve("linear/error.json")
    else:
        linear_transport.fail(httpx.ConnectError("boom"))

    response = client.post("/tickets/import", json={"urls": [CON9["url"]]})

    assert response.status_code == 502, response.content
    assert client.get("/tickets").json() == []


def test_linear_failing_part_way_takes_back_the_urls_already_imported(
    client, cron_settings, linear_transport
):
    """The caller only sees 502, so nothing may be left behind for them to discover."""
    linear_transport.serve("linear/issue_con9.json", "linear/error.json")

    response = client.post(
        "/tickets/import",
        json={"urls": [CON9["url"], "https://linear.app/avantos/issue/CON-10/next"]},
    )

    assert response.status_code == 502, response.content
    assert client.get("/tickets").json() == []
    assert client.get("/alerts").json() == []


@freeze_time(NOW)
def test_an_imported_ticket_is_born_with_the_schedules_named_on_and_says_who_set_them(
    client, cron_settings, linear_transport
):
    """A schedule named on is switched on at its default; one left out stays off.

    The import itself writes no timeline entry, so the only entries on a newborn ticket
    are the schedules a person turned on for it, each naming the expression it fires
    on: the answer to "why is this ticket being triaged every ten minutes?". It is
    4:57 PM Eastern, so both schedules next fire at 5:00.
    """
    linear_transport.serve("linear/issue_con9.json")
    session = register_session(client)

    [result] = import_urls(
        client,
        CON9["url"],
        automations={"pr_triage": True, "explain_diff": True},
        actor_session_id=session["session_id"],
    )

    assert result["outcome"] == "imported"
    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["automations"] == {
        "pr_triage": {
            "enabled": True,
            "cron": "*/10 * * * *",
            "next_runs": [
                "2026-12-01T22:00:00Z",
                "2026-12-01T22:10:00Z",
                "2026-12-01T22:20:00Z",
            ],
        },
        "explain_diff": {
            "enabled": True,
            "cron": "0 * * * *",
            "next_runs": [
                "2026-12-01T22:00:00Z",
                "2026-12-01T23:00:00Z",
                "2026-12-02T00:00:00Z",
            ],
        },
    }
    name = session["name"]
    assert [(e["kind"], e["actor"]["name"], e["body"]) for e in ticket["timeline"]] == [
        ("field_change", name, f"{name} turned on PR comment triage (*/10 * * * *)"),
        ("field_change", name, f"{name} turned on diff explanations (0 * * * *)"),
    ]
    [row] = client.get("/tickets").json()
    assert row["automations"] == ticket["automations"]


@pytest.mark.parametrize("automations", [{}, {"explain_diff": False}])
def test_an_import_that_turns_nothing_on_makes_a_ticket_with_every_schedule_off(
    client, cron_settings, linear_transport, automations
):
    """``automations`` is optional; empty, or naming a schedule off, changes nothing.

    Off is what every new ticket already is, so asking for it is not a change and
    writes no timeline entry — nor does it need an actor, since nothing was set.
    """
    linear_transport.serve("linear/issue_con9.json")

    [result] = import_urls(
        client, CON9["url"], automations=automations, actor_session_id="human"
    )

    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["automations"] == OFF
    assert ticket["timeline"] == []


@pytest.mark.parametrize(
    ("automations", "tick_status"),
    [({"pr_triage": True}, 202), ({}, 204)],
    ids=["triage-on", "nothing-on"],
)
def test_a_schedule_switched_on_at_import_is_due_at_its_first_slot(
    client, cron_settings, fake_processes, linear_transport, automations, tick_status
):
    """The point of naming a schedule at import: the clock picks the ticket up by itself.

    Imported at 4:57 PM Eastern with triage on, the ticket's triage waits for 5:00 —
    not a run this minute — and the tick just after 5:00 starts a scheduled run for it.
    Imported without, there is nothing on the ticket for the tick to find, so the same
    tick answers 204 and records nothing.
    """
    linear_transport.serve("linear/issue_con9.json")

    with freeze_time(NOW):
        [result] = import_urls(
            client, CON9["url"], automations=automations, actor_session_id="human"
        )
    with freeze_time("2026-12-01 21:59:03"):
        assert client.post("/crons/tick").status_code == 204

    with freeze_time(FIRST_SLOT):
        response = client.post("/crons/tick")

    assert response.status_code == tick_status, response.content
    if automations:
        assert next_run_at(result["ticket_id"], "pr_triage") == "2026-12-01T22:00:00+00:00"
        assert response.json()["kind"] == "scheduled"
        assert len(fake_processes.popen_calls) == 1
    else:
        assert models.AutomationSchedule.objects.filter(ticket_id=result["ticket_id"]).count() == 0
        assert models.CronRun.objects.count() == 0
        assert fake_processes.popen_calls == []


@pytest.mark.parametrize("already", ["exists", "adopted"])
def test_a_ticket_that_was_already_here_keeps_the_schedules_it_has(
    client, cron_settings, linear_transport, already
):
    """The switches are for a ticket this call creates, not one it merely found.

    Somebody may have set an existing ticket's schedules on purpose — here explanations
    every morning at nine — so an import that names others changes nothing on it and
    adds nothing to its timeline.
    """
    linear_transport.serve("linear/issue_con9.json")
    if already == "exists":
        [first] = import_urls(client, CON9["url"])
        ticket_id = first["ticket_id"]
    else:
        created = client.post(
            "/tickets",
            json={"title": "Webhook retries", "linear_url": CON9["url"], "actor_session_id": "human"},
        )
        assert created.status_code == 201, created.content
        ticket_id = created.json()["id"]
    kept = client.patch(
        f"/tickets/{ticket_id}/automations",
        json={
            "explain_diff": {"enabled": True, "cron": "0 9 * * *"},
            "actor_session_id": "human",
        },
    )
    assert kept.status_code == 200, kept.content

    [result] = import_urls(
        client,
        CON9["url"],
        automations={"pr_triage": True, "explain_diff": False},
        actor_session_id="human",
    )

    assert (result["outcome"], result["ticket_id"]) == (already, ticket_id)
    after = client.get(f"/tickets/{ticket_id}").json()
    assert after["automations"] == kept.json()["automations"]
    assert after["automations"]["pr_triage"]["enabled"] is False
    assert after["automations"]["explain_diff"]["cron"] == "0 9 * * *"
    assert after["timeline"] == kept.json()["timeline"]


@pytest.mark.parametrize(
    "body, status",
    [
        ({"automations": {"pr_triage": True}}, 422),
        ({"automations": {"pr_triage": None}, "actor_session_id": "human"}, 422),
        ({"automations": {"pr_triage": "sometimes"}, "actor_session_id": "human"}, 422),
        ({"automations": {"pr_triage": True}, "actor_session_id": "nobody"}, 400),
    ],
    ids=["no-actor", "null", "not-a-boolean", "unknown-actor"],
)
def test_switches_on_an_import_are_true_or_false_and_name_a_known_actor(
    client, cron_settings, linear_transport, body, status
):
    """Refused before Linear is asked, so a bad request costs nothing and imports nothing."""
    linear_transport.serve("linear/issue_con9.json")

    response = client.post("/tickets/import", json={"urls": [CON9["url"]], **body})

    assert response.status_code == status, response.content
    assert linear_transport.requests == []
    assert client.get("/tickets").json() == []


def test_a_brief_named_at_import_is_ignored_and_switches_nothing_on(
    client, cron_settings, fake_processes, linear_transport
):
    """A brief has no schedule, so there is no switch for it to be born with.

    The key is not refused: like any key the schema does not know, it is dropped, so a
    client still sending the old ``ticket_brief`` gets its ticket imported. What must
    not happen is that it reads as asking for anything — no schedule is switched on, no
    timeline entry claims one was, and no brief session is started.
    """
    linear_transport.serve("linear/issue_con9.json")

    [result] = import_urls(
        client, CON9["url"], automations={"ticket_brief": True}, actor_session_id="human"
    )

    assert result["outcome"] == "imported"
    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["automations"] == OFF
    assert ticket["timeline"] == []
    assert not models.AutomationSchedule.objects.exists()
    assert fake_processes.calls_to("claude") == []
    assert fake_processes.popen_calls == []


def test_a_ticket_imported_with_a_working_directory_is_briefed_there(
    client, cron_settings, fake_processes, linear_transport, tmp_path
):
    """The directory a person chose is where the ticket's session actually runs.

    It is stored on the ticket, shown on its page, and — the point of choosing it —
    the brief a person then asks for is run in it rather than in the configured
    checkout, with the session row saying so. Choosing a directory is not an edit to an
    existing ticket, so nothing is written to the timeline for it.
    """
    worktree = tmp_path / "1_lint"
    worktree.mkdir()
    linear_transport.serve("linear/issue_con9.json")
    fake_processes.on("claude", stdout=fakes.claude_result())

    [result] = import_urls(client, CON9["url"], working_directory=f"{worktree}/")
    brief_on_demand(client, result["ticket_id"])

    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["working_directory"] == str(worktree)
    assert ticket["timeline"] == []
    [call] = fake_processes.calls_to("claude")
    assert call.cwd == str(worktree)
    [session] = client.get("/sessions").json()
    assert session["directory"] == str(worktree)


@pytest.mark.parametrize("named", [{}, {"working_directory": None}, {"working_directory": "  "}])
def test_a_ticket_imported_with_no_working_directory_is_briefed_in_the_default_checkout(
    client, cron_settings, fake_processes, linear_transport, named
):
    """Left out, null or blank all mean "nobody chose", which is how the header's import works."""
    linear_transport.serve("linear/issue_con9.json")
    fake_processes.on("claude", stdout=fakes.claude_result())

    [result] = import_urls(client, CON9["url"], **named)
    brief_on_demand(client, result["ticket_id"])

    ticket = client.get(f"/tickets/{result['ticket_id']}").json()
    assert ticket["working_directory"] == ""
    [call] = fake_processes.calls_to("claude")
    assert call.cwd == cron_settings.REPO_DIRS["mosaic-avantos/avantos"]


def test_a_working_directory_that_has_since_been_removed_falls_back_to_the_default(
    client, cron_settings, fake_processes, linear_transport, tmp_path
):
    """A worktree deleted after the import does not strand the ticket's sessions."""
    worktree = tmp_path / "88_abcd"
    worktree.mkdir()
    linear_transport.serve("linear/issue_con9.json")
    fake_processes.on("claude", stdout=fakes.claude_result())

    [result] = import_urls(client, CON9["url"], working_directory=str(worktree))
    worktree.rmdir()
    brief_on_demand(client, result["ticket_id"])

    [call] = fake_processes.calls_to("claude")
    assert call.cwd == cron_settings.REPO_DIRS["mosaic-avantos/avantos"]


@pytest.mark.parametrize("kind", ["missing", "a-file", "relative"])
def test_a_working_directory_that_is_not_a_directory_is_refused_before_linear_is_asked(
    client, cron_settings, linear_transport, tmp_path, kind
):
    """A session cannot start in a path that is not a directory, so the import says so.

    Refused with the path in the sentence, while the person who typed it is still
    looking at the form, and before anything is imported or Linear is asked.
    """
    linear_transport.serve("linear/issue_con9.json")
    (tmp_path / "notes.txt").write_text("not a directory")
    path = {
        "missing": str(tmp_path / "nowhere"),
        "a-file": str(tmp_path / "notes.txt"),
        "relative": "worktrees/0_main",
    }[kind]

    response = client.post(
        "/tickets/import", json={"urls": [CON9["url"]], "working_directory": path}
    )

    assert response.status_code == 400, response.content
    assert response.json()["detail"] == f"{path} is not a directory on this machine."
    assert linear_transport.requests == []
    assert client.get("/tickets").json() == []


def test_a_ticket_that_was_already_here_keeps_the_working_directory_it_has(
    client, cron_settings, linear_transport, tmp_path
):
    """Like the switches, the directory is for a ticket this call creates.

    The form always sends a directory — it starts on a default — so an import that
    merely finds a ticket must not move the one somebody chose for it.
    """
    first, second = tmp_path / "1_lint", tmp_path / "2_other"
    first.mkdir()
    second.mkdir()
    linear_transport.serve("linear/issue_con9.json")
    [imported] = import_urls(client, CON9["url"], working_directory=str(first))

    [again] = import_urls(client, CON9["url"], working_directory=str(second))

    assert (again["outcome"], again["ticket_id"]) == ("exists", imported["ticket_id"])
    ticket = client.get(f"/tickets/{imported['ticket_id']}").json()
    assert ticket["working_directory"] == str(first)
