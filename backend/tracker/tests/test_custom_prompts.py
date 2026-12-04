"""Custom prompts: a session started on a ticket with whatever a person typed.

Each test presses ``POST /tickets/{id}/prompts`` and does the run in-process the way its
detached worker would. Unlike every other on-demand run, a prompt is never joined: each
press is a run of its own. And unlike every other session, this one may write — so
where it runs, and exactly which tools it is and is not given, is asserted from the
argv the real ``claude`` would have seen.
"""

import pytest
from django.core.management import call_command

from tracker import models
from tracker.services import custom_prompts
from tracker.tests import fakes
from tracker.tests.test_automation_schedules import create_ticket

pytestmark = pytest.mark.django_db

PROMPT = "Fix the failing lint, commit it and push the branch."
NO_DIRECTORY = (
    "Set this ticket's working directory first: a custom prompt runs with write access "
    "in it."
)


@pytest.fixture
def worktree(tmp_path):
    path = tmp_path / "3_lint"
    path.mkdir()
    return path


def ticket_in(client, directory, **fields) -> int:
    ticket_id = create_ticket(client, **fields)
    models.Ticket.objects.filter(id=ticket_id).update(working_directory=str(directory))
    return ticket_id


def press(client, ticket_id: int, prompt: str = PROMPT):
    return client.post(f"/tickets/{ticket_id}/prompts", json={"prompt": prompt})


def started(client, ticket_id: int, prompt: str = PROMPT) -> dict:
    response = press(client, ticket_id, prompt)
    assert response.status_code == 202, response.content
    run = response.json()["prompt_runs"][0]
    assert run["status"] == "running", run
    assert run["prompt"] == prompt
    return run


def ran(client, ticket_id: int, prompt: str = PROMPT) -> dict:
    run = started(client, ticket_id, prompt)
    call_command("run_cron", str(run["id"]))
    [ended] = [
        r for r in client.get(f"/tickets/{ticket_id}").json()["prompt_runs"] if r["id"] == run["id"]
    ]
    return ended


@pytest.mark.parametrize("prompt", ["", "   \n\t "])
def test_a_blank_prompt_is_refused_and_starts_nothing(
    client, cron_settings, fake_processes, worktree, prompt
):
    ticket_id = ticket_in(client, worktree)

    refused = press(client, ticket_id, prompt)

    assert refused.status_code == 400, refused.content
    assert refused.json() == {"detail": "Type a prompt for the session first."}
    assert fake_processes.popen_calls == []
    assert client.get("/crons/runs").json() == []


@pytest.mark.parametrize("directory", ["", "gone"])
def test_a_ticket_without_its_own_existing_checkout_is_refused_and_starts_nothing(
    client, cron_settings, fake_processes, tmp_path, directory
):
    """No working directory, or one that has been deleted: never the shared checkout."""
    ticket_id = ticket_in(client, tmp_path / directory if directory else "")

    refused = press(client, ticket_id)

    assert refused.status_code == 400, refused.content
    assert refused.json() == {"detail": NO_DIRECTORY}
    assert fake_processes.popen_calls == []
    assert client.get("/crons/runs").json() == []


def test_unknown_ticket_is_404_and_a_missing_prompt_is_422(client, fake_processes):
    ticket_id = create_ticket(client)

    assert press(client, ticket_id + 1).status_code == 404
    assert client.post(f"/tickets/{ticket_id}/prompts", json={}).status_code == 422
    assert fake_processes.popen_calls == []


def test_every_press_starts_a_run_of_its_own_and_two_can_run_at_once(
    client, cron_settings, fake_processes, worktree
):
    """Nothing is joined: a second prompt is a second request, kept with its own words.

    Both are on-demand runs naming the ticket, each handed to its own worker, and the
    ticket lists them newest first. A brief section asked for meanwhile is still
    single flight.
    """
    ticket_id = ticket_in(client, worktree)

    first = started(client, ticket_id, "First prompt")
    second = started(client, ticket_id, "Second prompt")

    assert second["id"] != first["id"]
    assert len(fake_processes.popen_calls) == 2
    runs = client.get(f"/tickets/{ticket_id}").json()["prompt_runs"]
    assert [(r["id"], r["prompt"], r["status"]) for r in runs] == [
        (second["id"], "Second prompt", "running"),
        (first["id"], "First prompt", "running"),
    ]
    recorded = client.get(f"/crons/runs/{first['id']}").json()
    assert recorded["kind"] == "on_demand"
    assert recorded["automation"] == "custom_prompt"
    assert recorded["ticket_id"] == ticket_id
    assert models.CronRun.objects.get(id=first["id"]).prompt == "First prompt"
    # A custom prompt run never shows up as one of the single-flight jobs.
    detail = client.get(f"/tickets/{ticket_id}").json()
    assert all(run is None for run in detail["automation_runs"].values())
    assert all(run is None for run in detail["brief_section_runs"].values())


def test_the_ticket_lists_only_its_newest_ten_prompts(
    client, cron_settings, fake_processes, worktree
):
    ticket_id = ticket_in(client, worktree)
    for number in range(12):
        started(client, ticket_id, f"Prompt {number}")

    runs = client.get(f"/tickets/{ticket_id}").json()["prompt_runs"]

    assert [run["prompt"] for run in runs] == [f"Prompt {n}" for n in range(11, 1, -1)]


def test_a_prompt_runs_verbatim_in_the_tickets_checkout_with_write_access(
    client, cron_settings, fake_processes, worktree
):
    """The argv: the typed words as the prompt, the ticket's checkout as cwd, edits accepted.

    It may write files, run any command, and read and write Linear on either server
    name; Slack, Notion, Datadog and LaunchDarkly are read-only. Nothing structured is
    asked back, and the system prompt names the ticket and the grant.
    """
    ticket_id = ticket_in(client, worktree, title="Lint fails on main")
    models.Ticket.objects.filter(id=ticket_id).update(linear_identifier="CON-42")
    typed = "  Look at CON-42,\nthen open a PR.  "
    fake_processes.on("claude", stdout=fakes.claude_result(result="Opened PR #12."))

    ended = ran(client, ticket_id, typed)

    assert ended["status"] == "finished"
    assert ended["summary"] == "1 session"
    assert ended["problems"] == []
    [call] = fake_processes.calls_to("claude")
    assert call.arg_after("-p") == typed
    assert call.cwd == str(worktree)
    assert call.arg_after("--model") == "opus"
    assert call.arg_after("--effort") == "high"
    assert call.arg_after("--permission-mode") == "acceptEdits"
    assert call.arg_after("--permission-prompts") == "none"
    assert call.arg_after("--json-schema") is None
    assert call.arg_after("--max-budget-usd") == str(cron_settings.CLAUDE_MAX_BUDGET_USD)
    assert call.timeout == cron_settings.CLAUDE_SESSION_TIMEOUT_SECONDS

    allowed = call.values_after("--allowedTools")
    disallowed = call.values_after("--disallowedTools")
    for tool in ("Write", "Edit", "Bash", "Skill", "Agent", "WebSearch"):
        assert tool in allowed, allowed
    for server in ("claude_ai_Linear", "plugin_linear_linear"):
        assert f"mcp__{server}__*" in allowed, allowed
    for server in ("plugin_slack_slack", "plugin_datadog_mcp", "notion", "launchdarkly"):
        assert f"mcp__{server}__*" in allowed, allowed

    def is_denied(tool: str) -> bool:
        return any(
            tool.startswith(rule[:-1]) if rule.endswith("*") else tool == rule
            for rule in disallowed
        )

    for denied in (
        "mcp__plugin_slack_slack__slack_send_message",
        "mcp__notion__notion-update-page",
        "mcp__plugin_datadog_mcp__upsert_datadog_dashboard",
        "mcp__launchdarkly__toggle-flag",
    ):
        assert is_denied(denied), denied
    for usable in (
        "mcp__plugin_linear_linear__save_issue",
        "mcp__claude_ai_Linear__save_comment",
        "mcp__plugin_linear_linear__get_issue",
        "mcp__plugin_slack_slack__slack_read_thread",
        "mcp__notion__notion-fetch",
    ):
        assert not is_denied(usable), usable
    assert not any(rule.startswith("Bash(") for rule in disallowed), disallowed
    assert "ScheduleWakeup" in disallowed

    system_prompt = call.arg_after("--append-system-prompt")
    assert "CON-42 (Lint fails on main)" in system_prompt
    assert str(worktree) in system_prompt
    assert "READ-ONLY" in system_prompt
    assert system_prompt == custom_prompts.prompt_system_prompt(
        models.Ticket.objects.get(id=ticket_id), str(worktree)
    )

    [session] = ended["sessions"]
    assert session["directory"] == str(worktree)
    assert session["last_message"] == "Opened PR #12."
    stored = models.Session.objects.get(pk=session["session_id"])
    assert stored.purpose == "custom_prompt"
    assert stored.status == "finished"
    assert stored.ticket_id == ticket_id
    assert stored.cron_run_id == ended["id"]


def test_a_prompt_session_that_dies_is_reported_beside_its_prompt(
    client, cron_settings, fake_processes, worktree
):
    ticket_id = ticket_in(client, worktree, title="Lint fails")
    fake_processes.on("claude", returncode=1, stderr="credit balance too low")

    ended = ran(client, ticket_id)

    assert ended["status"] == "finished"
    assert ended["problems"] == [
        f"Custom prompt for #{ticket_id} (Lint fails) failed: exited 1: credit balance too low"
    ]
    [session] = ended["sessions"]
    assert session["last_message"] == "credit balance too low"
    assert models.Session.objects.get(pk=session["session_id"]).status == "failed"


def test_a_checkout_removed_after_the_press_stops_the_run_without_a_session(
    client, cron_settings, fake_processes, worktree
):
    """Never the shared checkout: the run says why it stopped, and starts nothing."""
    ticket_id = ticket_in(client, worktree, title="Lint fails")
    run = started(client, ticket_id)
    worktree.rmdir()

    call_command("run_cron", str(run["id"]))

    [ended] = client.get(f"/tickets/{ticket_id}").json()["prompt_runs"]
    assert ended["summary"] == "0 sessions"
    [problem] = ended["problems"]
    assert problem.startswith(f"Custom prompt for #{ticket_id} (Lint fails) did not start:")
    assert ended["sessions"] == []
    assert fake_processes.calls_to("claude") == []


def test_a_prompt_needs_only_claude_and_says_so_when_it_is_missing(
    client, cron_settings, fake_processes, worktree
):
    """``REPO_DIRS`` naming nothing is no reason to stop a run that never uses it."""
    ticket_id = ticket_in(client, worktree)
    cron_settings.REPO_DIRS = {"mosaic-avantos/avantos": "/nowhere"}
    fake_processes.on("claude", stdout=fakes.claude_result(result="Done."))

    assert ran(client, ticket_id)["problems"] == []

    cron_settings.CLAUDE_BIN = ""
    ended = ran(client, ticket_id)

    assert ended["problems"] == ["Skipped run a custom prompt: set CLAUDE_BIN."]
    assert len(fake_processes.calls_to("claude")) == 1
