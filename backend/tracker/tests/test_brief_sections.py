"""Brief sections: one tab of ``/ticket-brief``, written by a session of its own.

Each test imports a ticket from Linear, presses one section's button through the API,
and does the run in-process the way its detached worker would. The session is the
full brief's in everything but its prompt, its schema and where its files go, so the
assertions here are about those differences — and about the full brief and the
section never being mistaken for each other on disk.
"""

import json
import os
from pathlib import Path

import pytest
from django.core.management import call_command

from tracker import models
from tracker.services import brief_sections, briefs
from tracker.tests import fakes
from tracker.tests.test_automation_schedules import create_ticket
from tracker.tests.test_automations_on_demand import imported_linear_ticket

pytestmark = pytest.mark.django_db

SECTIONS = ["brief_background", "brief_bug_report", "brief_api_calls", "brief_next_steps"]
NEVER_RUN = dict.fromkeys(SECTIONS)


def ask(client, ticket_id: int, section: str):
    return client.post(f"/tickets/{ticket_id}/brief-sections/{section}/run")


def asked(client, ticket_id: int, section: str) -> dict:
    """Press the section's button, expect a new run, and return it as the ticket shows it."""
    response = ask(client, ticket_id, section)
    assert response.status_code == 202, response.content
    run = response.json()["brief_section_runs"][section]
    assert run["status"] == "running", run
    return run


def ran(client, ticket_id: int, section: str) -> dict:
    """Press the button and do the run in-process; return how it ended."""
    run = asked(client, ticket_id, section)
    call_command("run_cron", str(run["id"]))
    ended = client.get(f"/tickets/{ticket_id}").json()["brief_section_runs"][section]
    assert ended["id"] == run["id"], ended
    return ended


def section_files(cron_settings, slug: str, identifier: str = "CON-7") -> tuple[Path, Path]:
    briefs_dir = Path(cron_settings.BRIEFS_DIR)
    stem = f"2026-12-02-{identifier}-{slug}"
    return briefs_dir / f"{stem}.md", briefs_dir / f"{stem}.html"


def test_a_new_ticket_has_no_section_runs_no_sections_and_no_prompts(client):
    ticket_id = create_ticket(client)

    detail = client.get(f"/tickets/{ticket_id}").json()

    assert detail["brief_section_runs"] == NEVER_RUN
    assert detail["brief_sections"] == NEVER_RUN
    assert detail["prompt_runs"] == []
    for section in SECTIONS:
        assert client.get(f"/tickets/{ticket_id}/brief-sections/{section}").status_code == 404


def test_a_section_for_a_ticket_with_no_linear_issue_is_refused_and_starts_nothing(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)

    refused = ask(client, ticket_id, "brief_bug_report")

    assert refused.status_code == 400, refused.content
    assert refused.json() == {
        "detail": "This ticket has no Linear issue to write a brief section about."
    }
    assert fake_processes.popen_calls == []
    assert client.get("/crons/runs").json() == []


def test_unknown_ticket_is_404_and_unknown_section_is_422(client, fake_processes):
    ticket_id = create_ticket(client)

    assert ask(client, ticket_id + 1, "brief_background").status_code == 404
    assert ask(client, ticket_id, "brief_ticket").status_code == 422
    assert client.get(f"/tickets/{ticket_id}/brief-sections/brief_ticket").status_code == 422
    assert fake_processes.popen_calls == []


def test_sections_are_single_flight_per_ticket_and_section_and_apart_from_the_brief(
    client, cron_settings, fake_processes, linear_transport
):
    """Pressing a section twice joins the first run; another section, or the brief, starts.

    The run is an ordinary on-demand run naming the ticket and the section, handed to
    a detached worker.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)

    first = asked(client, ticket.id, "brief_bug_report")
    again = ask(client, ticket.id, "brief_bug_report")
    other = asked(client, ticket.id, "brief_next_steps")
    brief = client.post(f"/tickets/{ticket.id}/automations/ticket_brief/run")

    assert again.status_code == 200, again.content
    assert again.json()["brief_section_runs"]["brief_bug_report"]["id"] == first["id"]
    assert other["id"] != first["id"]
    assert brief.status_code == 202, brief.content
    assert len(fake_processes.popen_calls) == 3
    recorded = client.get(f"/crons/runs/{first['id']}").json()
    assert recorded["kind"] == "on_demand"
    assert recorded["automation"] == "brief_bug_report"
    assert recorded["ticket_id"] == ticket.id


def test_a_section_session_is_the_brief_session_asking_for_one_tab(
    client, cron_settings, fake_processes, linear_transport
):
    """Same model, effort, tools, deny list, checkout and briefs directory as the brief.

    What differs is the prompt — the skill, the identifier, the one tab by name, and
    the file names to write under, with the brief's own names forbidden — and a schema
    that asks for no next-step verdict.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    md, html = section_files(cron_settings, "api-calls")
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(
            {"md_path": str(md), "html_path": str(html), "summary": "Two calls."}
        ),
    )

    ended = ran(client, ticket.id, "brief_api_calls")

    assert ended["summary"] == "1 brief"
    assert ended["problems"] == []
    [call] = fake_processes.calls_to("claude")
    prompt = call.arg_after("-p")
    assert prompt.startswith(
        "/ticket-brief CON-7 but only give me the API calls please. Skip the other tabs.\n"
    ), prompt
    assert f"Write it into {cron_settings.BRIEFS_DIR} as <YYYY-MM-DD>-CON-7-api-calls.md" in prompt
    assert "Do not write or overwrite <YYYY-MM-DD>-CON-7.md/.html." in prompt
    assert call.cwd == cron_settings.REPO_DIRS["mosaic-avantos/avantos"]
    assert call.arg_after("--model") == briefs.BRIEF_MODEL
    assert call.arg_after("--effort") == briefs.BRIEF_EFFORT
    assert call.arg_after("--permission-mode") == briefs.BRIEF_PERMISSION_MODE
    assert call.values_after("--allowedTools") == list(briefs.BRIEF_ALLOWED_TOOLS)
    disallowed = call.values_after("--disallowedTools")
    assert set(briefs.BRIEF_DISALLOWED_TOOLS) <= set(disallowed)
    assert call.arg_after("--append-system-prompt") == briefs.brief_system_prompt()
    assert call.values_after("--add-dir") == [cron_settings.BRIEFS_DIR]
    schema = json.loads(call.arg_after("--json-schema"))
    assert schema == brief_sections.SECTION_SCHEMA
    assert "next_step" not in schema["required"]

    [session] = [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id]
    assert session["purpose"] == "brief_section"
    assert session["status"] == "finished"
    assert session["result_summary"] == "Two calls."
    assert ended["sessions"] == [
        {
            "session_id": session["session_id"],
            "name": session["name"],
            "directory": session["directory"],
        }
    ]


def test_section_paths_from_structured_output_are_stored_and_served_apart_from_the_brief(
    client, cron_settings, fake_processes, linear_transport
):
    """The section's page is served by its own endpoint and the full brief is untouched."""
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    md, html = section_files(cron_settings, "bug-report")
    body = "<!doctype html><html><body><h1>CON-7 bug report</h1></body></html>"

    def write_the_section(call) -> None:
        md.write_text("# CON-7 bug report\n")
        html.write_text(body)

    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(
            {"md_path": str(md), "html_path": str(html), "summary": "It drops the id."}
        ),
        side_effect=write_the_section,
    )

    ran(client, ticket.id, "brief_bug_report")

    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail["brief"] is None
    assert detail["brief_sections"]["brief_bug_report"]["created_at"]
    assert {k: v for k, v in detail["brief_sections"].items() if k != "brief_bug_report"} == {
        "brief_background": None,
        "brief_api_calls": None,
        "brief_next_steps": None,
    }
    row = models.TicketBriefSection.objects.get(ticket=ticket, section="brief_bug_report")
    assert (row.md_path, row.html_path) == (str(md), str(html))

    served = client.get(f"/tickets/{ticket.id}/brief-sections/brief_bug_report")
    assert served.status_code == 200, served.content
    assert served["Content-Type"].startswith("text/html")
    assert served.content.decode() == body
    assert client.get(f"/tickets/{ticket.id}/brief-sections/brief_background").status_code == 404
    assert client.get(f"/tickets/{ticket.id}/brief").status_code == 404

    html.unlink()
    gone = client.get(f"/tickets/{ticket.id}/brief-sections/brief_bug_report")
    assert gone.status_code == 404


def test_a_silent_section_run_is_found_by_its_own_name_and_never_taken_for_the_brief(
    client, cron_settings, fake_processes, linear_transport
):
    """The fallback glob finds the section's files; the brief's glob does not see them.

    The run writes its files and says nothing. A section file from before the run, and
    a full brief beside it, are both on disk: the section stored is the one this run
    wrote, and the full brief's lookup never answers with a section's file.
    """
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    md, html = section_files(cron_settings, "next-steps")
    old_md, old_html = section_files(cron_settings, "next-steps")
    old_md = old_md.with_name("2026-11-01-CON-7-next-steps.md")
    old_html = old_html.with_name("2026-11-01-CON-7-next-steps.html")
    old_md.write_text("old")
    old_html.write_text("old")
    os.utime(old_html, (1_000_000_000, 1_000_000_000))

    def write_the_section(call) -> None:
        md.write_text("# Next steps\n")
        html.write_text("<p>Next steps</p>")

    fake_processes.on("claude", stdout=fakes.claude_result(), side_effect=write_the_section)

    ran(client, ticket.id, "brief_next_steps")

    row = models.TicketBriefSection.objects.get(ticket=ticket, section="brief_next_steps")
    assert (row.md_path, row.html_path) == (str(md), str(html))
    assert briefs.newest_brief_on_disk(ticket) is None
    for section in ("brief_background", "brief_bug_report", "brief_api_calls"):
        assert brief_sections.newest_section_on_disk(ticket, section) is None

    brief_md = Path(cron_settings.BRIEFS_DIR) / "2026-12-02-CON-7.md"
    brief_html = Path(cron_settings.BRIEFS_DIR) / "2026-12-02-CON-7.html"
    brief_md.write_text("brief")
    brief_html.write_text("brief")
    assert briefs.newest_brief_on_disk(ticket) == (str(brief_md), str(brief_html))
    assert brief_sections.newest_section_on_disk(ticket, "brief_next_steps") == (
        str(md),
        str(html),
    )


def test_asking_again_replaces_the_sections_paths(
    client, cron_settings, fake_processes, linear_transport
):
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    first_md, first_html = section_files(cron_settings, "background")
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(
            {"md_path": str(first_md), "html_path": str(first_html), "summary": "One."}
        ),
    )
    ran(client, ticket.id, "brief_background")
    later_html = first_html.with_name("2026-12-03-CON-7-background.html")
    later_md = later_html.with_suffix(".md")
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(
            {"md_path": str(later_md), "html_path": str(later_html), "summary": "Two."}
        ),
    )

    ran(client, ticket.id, "brief_background")

    [row] = models.TicketBriefSection.objects.filter(ticket=ticket)
    assert row.html_path == str(later_html)


def test_a_section_session_that_dies_stores_nothing_and_names_the_ticket_and_section(
    client, cron_settings, fake_processes, linear_transport
):
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    fake_processes.on("claude", returncode=1, stderr="credit balance too low")

    ended = ran(client, ticket.id, "brief_bug_report")

    assert ended["status"] == "finished"
    assert ended["problems"] == [
        "Bug report brief section for CON-7 failed: exited 1: credit balance too low"
    ]
    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail["brief_sections"]["brief_bug_report"] is None
    [session] = [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id]
    assert session["status"] == "failed"


def test_a_section_needs_the_briefs_settings(
    client, cron_settings, fake_processes, linear_transport
):
    ticket = imported_linear_ticket(client, cron_settings, linear_transport)
    cron_settings.BRIEFS_DIR = ""

    ended = ran(client, ticket.id, "brief_api_calls")

    assert ended["summary"] == ""
    assert ended["problems"] == ["Skipped write ticket briefs: set BRIEFS_DIR."]
    assert fake_processes.calls_to("claude") == []
