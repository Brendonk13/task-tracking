"""Ticket briefs: a headless ``/ticket-brief`` session, written when a person asks for one.

No clock writes a brief. A brief is paid work about one ticket, so it has no schedule
and is only ever started by the ticket's button (an ``on_demand`` run). Each test here
imports a ticket from Linear, presses that button through the API, and does the run
in-process the way its detached worker would (``test_automations_on_demand.ran``).
"""

import json
from pathlib import Path

import pytest

from tracker.tests import fakes
from tracker.tests.conftest import run_import
from tracker.tests.test_automation_schedules import FIRST_SLOT, run_due, switched_on

pytestmark = pytest.mark.django_db

BRIEF_REPO = "mosaic-avantos/avantos"


def briefed_identifiers(fake_processes) -> list[str]:
    """The identifiers the ``claude`` calls were asked to brief, read from each prompt."""
    return [
        (call.arg_after("-p") or " ").split()[1]
        for call in fake_processes.calls_to("claude")
    ]


def imported_con7(client, cron_settings, linear_transport):
    """CON-7, brought in by an import (which briefs nobody).

    Imported lazily: ``test_automations_on_demand`` imports ``briefed_identifiers``
    from this module, so a top-level import the other way would be circular.
    """
    from tracker.tests.test_automations_on_demand import imported_linear_ticket

    return imported_linear_ticket(client, cron_settings, linear_transport)


def brief_on_demand(client, ticket_id: int) -> dict:
    """Press the ticket's brief button and do the run its worker would do."""
    from tracker.tests.test_automations_on_demand import ran

    return ran(client, ticket_id, "ticket_brief")


def brief_output(cron_settings, identifier: str = "CON-7") -> dict:
    """What a well-behaved brief run hands back: the two paths, a next step, a summary."""
    return {
        "md_path": f"{cron_settings.BRIEFS_DIR}/2026-09-17-{identifier}.md",
        "html_path": f"{cron_settings.BRIEFS_DIR}/2026-09-17-{identifier}.html",
        "next_step": "diagnose",
        "summary": f"{identifier} is a bug in the external handoff dispatcher.",
    }


def only_brief_call(fake_processes, client, ticket_id: int) -> fakes.Call:
    """The one ``claude`` call spent on this ticket's brief, found by its session id."""
    session_ids = {
        session["session_id"]
        for session in client.get("/sessions").json()
        if session["ticket_id"] == ticket_id
    }
    assert len(session_ids) == 1, session_ids
    [call] = [
        call
        for call in fake_processes.calls_to("claude")
        if call.arg_after("--session-id") in session_ids
    ]
    return call


def test_a_brief_session_is_linked_to_its_ticket_before_claude_is_invoked(
    client, cron_settings, fake_processes, linear_transport
):
    """The session row exists before the process it describes does (§4 C2.1).

    A human watching the sessions page must never see a ``claude`` running with no
    row to explain it — so the row is written first, already linked to its ticket
    and already marked ``running``, and only then is the process started. The fake
    ``claude`` therefore asks the API what it can see at the exact moment it is
    invoked; the assertions are made against that snapshot, not against the state
    after the run, which would say nothing about ordering.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    listed_when_started: dict[str, list[dict]] = {}
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(brief_output(cron_settings)),
        side_effect=lambda call: listed_when_started.__setitem__(
            call.arg_after("--session-id"), client.get("/sessions").json()
        ),
    )

    brief_on_demand(client, ticket.id)

    call = only_brief_call(fake_processes, client, ticket.id)
    session_id = call.arg_after("--session-id")
    [session] = [s for s in listed_when_started[session_id] if s["session_id"] == session_id]
    assert session["purpose"] == "ticket_brief"
    assert session["status"] == "running"
    assert session["ticket_id"] == ticket.id
    assert session["model"] == "opus"
    assert session["effort"] == "high"
    assert session["directory"] == cron_settings.REPO_DIRS[BRIEF_REPO]


def test_claude_is_invoked_headless_with_the_ticket_brief_prompt_model_effort_and_session_id(
    client, cron_settings, fake_processes, linear_transport
):
    """The argv the real ``claude`` would have been started with (§4 C2.2).

    This is the whole contract with the CLI: headless ``-p`` with the skill prompt,
    the model and effort the session row advertises, the pre-generated session id so
    ``claude --resume`` reaches this transcript, JSON output against a schema that
    demands the two brief paths back, no permission prompts, write access to the
    briefs directory, and a cost ceiling. Every expected value is read from
    ``cron_settings`` or from the API, never copied by hand.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    fake_processes.on("claude", stdout=fakes.claude_result(brief_output(cron_settings)))

    brief_on_demand(client, ticket.id)

    call = only_brief_call(fake_processes, client, ticket.id)
    assert "-p" in call.argv
    prompt = call.arg_after("-p")
    assert prompt is not None and prompt.startswith("/ticket-brief CON-7"), prompt
    assert call.arg_after("--model") == "opus"
    assert call.arg_after("--effort") == "high"
    assert call.arg_after("--output-format") == "json"
    assert call.arg_after("--permission-prompts") == "none"

    schema = json.loads(call.arg_after("--json-schema") or "")
    assert {"md_path", "html_path"} <= set(schema.get("required", [])), schema

    assert cron_settings.BRIEFS_DIR in call.values_after("--add-dir")
    assert call.arg_after("--max-budget-usd") == str(cron_settings.CLAUDE_MAX_BUDGET_USD)


def test_ticket_brief_session_can_read_linear_but_every_linear_write_tool_is_disallowed(
    client, cron_settings, fake_processes, linear_transport
):
    """The brief run reads Linear and can never write anywhere (§4 C2.3, §6).

    A brief is research: the session must reach Linear's ``get_*``/``list_*`` tools or
    it has nothing to describe, and it must not be able to comment on the issue, push,
    or answer a PR on the way past. ``--permission-prompts none`` denies silently, so
    the allow and deny lists are the only guard there is, and the appended system
    prompt states the same rule in words for the model itself. The tools are asserted
    as whole argv values, the way the real binary would receive them — a substring
    match would pass on a list that only mentioned them inside another string.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    fake_processes.on("claude", stdout=fakes.claude_result(brief_output(cron_settings)))

    brief_on_demand(client, ticket.id)

    call = only_brief_call(fake_processes, client, ticket.id)
    # Linear's MCP server is named by how it was installed (the claude.ai connector or
    # the Claude Code plugin), and a rule naming the one this machine lacks matches
    # nothing: the run is denied Linear and briefs a ticket it never read. So both are
    # named, in the allow list and the deny list alike.
    allowed = call.values_after("--allowedTools")
    disallowed = call.values_after("--disallowedTools")
    for server in ("claude_ai_Linear", "plugin_linear_linear"):
        assert f"mcp__{server}__get_*" in allowed, call.argv
        assert f"mcp__{server}__list_*" in allowed, call.argv
        for write in ("create_*", "update_*", "delete_*", "save_*"):
            assert f"mcp__{server}__{write}" in disallowed, call.argv
    for write_tool in ("Bash(gh pr comment:*)", "Bash(git push:*)"):
        assert write_tool in disallowed, call.argv
    # A wakeup left pending keeps ``claude -p`` alive after its work is done, and the
    # run it belongs to reading "running" with it.
    assert "ScheduleWakeup" in disallowed, call.argv

    system_prompt = call.arg_after("--append-system-prompt")
    assert system_prompt is not None, call.argv
    assert "READ-ONLY" in system_prompt.upper(), system_prompt


def test_ticket_brief_session_may_read_every_other_mcp_server_and_write_to_none(
    client, cron_settings, fake_processes, linear_transport
):
    """Slack, Notion, Datadog and LaunchDarkly are open to a brief, but only to read.

    A ticket's background is wherever its authors left it, so each server is allowed
    whole rather than tool by tool. That makes the deny list the only thing keeping an
    unattended run from sending a message or flipping a flag, so one write tool per
    server is asserted by the name the server really gives it — the servers share no
    naming scheme, and a deny rule that matches no tool is silently no rule at all.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    fake_processes.on("claude", stdout=fakes.claude_result(brief_output(cron_settings)))

    brief_on_demand(client, ticket.id)

    call = only_brief_call(fake_processes, client, ticket.id)
    allowed = call.values_after("--allowedTools")
    disallowed = call.values_after("--disallowedTools")

    for server in (
        "plugin_slack_slack",
        "plugin_datadog_mcp",
        "notion",
        "launchdarkly",
        "sleeper",
    ):
        assert f"mcp__{server}__*" in allowed, call.argv

    def is_denied(tool: str) -> bool:
        return any(
            tool.startswith(rule[:-1]) if rule.endswith("*") else tool == rule
            for rule in disallowed
        )

    for write_tool in (
        "mcp__plugin_slack_slack__slack_send_message",
        "mcp__plugin_slack_slack__slack_add_reaction",
        "mcp__plugin_datadog_mcp__execute_code_write",
        "mcp__plugin_datadog_mcp__upsert_datadog_dashboard",
        "mcp__notion__notion-update-page",
        "mcp__notion__notion-calendar-create-events",
        "mcp__launchdarkly__toggle-flag",
        "mcp__launchdarkly__update-flag-targeting",
        "mcp__launchdarkly__get-sdk-key",
    ):
        assert is_denied(write_tool), write_tool
    for read_tool in (
        "mcp__plugin_slack_slack__slack_read_thread",
        "mcp__plugin_datadog_mcp__execute_code",
        "mcp__notion__notion-fetch",
        "mcp__launchdarkly__get-flags",
    ):
        assert not is_denied(read_tool), read_tool

    # Plannotator's tools wait on a person, and nobody is watching this run.
    assert not any("plannotator" in tool for tool in allowed), allowed


def test_brief_paths_from_structured_output_are_stored_and_served(
    client, cron_settings, fake_processes, linear_transport
):
    """The brief the skill wrote is findable afterwards, from the API alone (§4 C2.4).

    The point of spawning the session is the artefact it leaves behind, so the fake
    ``claude`` does exactly what the real skill does: it writes the ``.md`` and the
    ``.html`` into ``BRIEFS_DIR`` and then names those two absolute paths in its
    structured output. The envelope around that output is the captured one, so the
    keys and nesting are the real binary's, not a guess. Afterwards a human must be
    able to open the brief from the ticket page — hence the stored path and the
    served bytes are both asserted — and the session that produced it must read as
    done, with something to show for itself in ``last_message``.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    briefs_dir = Path(cron_settings.BRIEFS_DIR)
    md_path = briefs_dir / "2026-09-17-CON-7.md"
    html_path = briefs_dir / "2026-09-17-CON-7.html"
    html_body = "<!doctype html><html><body><h1>CON-7</h1><p>Handoff brief.</p></body></html>"

    envelope = fakes.fixture_json("claude/ticket_brief_ok.json")
    structured = dict(envelope["structured_output"])
    structured["md_path"] = str(md_path)
    structured["html_path"] = str(html_path)
    envelope["structured_output"] = structured
    envelope["result"] = json.dumps(structured)

    def write_the_brief(call) -> None:
        md_path.write_text("# CON-7\n\nHandoff brief.\n")
        html_path.write_text(html_body)

    fake_processes.on("claude", stdout=json.dumps(envelope), side_effect=write_the_brief)

    ended = brief_on_demand(client, ticket.id)

    assert ended["summary"] == "1 brief", ended
    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail.get("brief"), f"no brief was stored for CON-7: {detail.get('brief')!r}"
    assert detail["brief"]["html_path"] == str(html_path)

    served = client.get(f"/tickets/{ticket.id}/brief")
    assert served.status_code == 200, served.content
    assert "text/html" in served["Content-Type"], served["Content-Type"]
    assert served.content.decode() == html_body

    [session] = [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id]
    assert session["status"] == "finished"
    assert session["finished_at"] is not None
    assert session["last_message"], session


def test_brief_written_but_missing_from_output_is_found_by_filename_pattern(
    client, cron_settings, fake_processes, linear_transport
):
    """A silent session still leaves a brief, and we still find it (§4 C2.5).

    Sessions do the work and then forget to report it: the skill writes the ``.md``
    and the ``.html`` into ``BRIEFS_DIR`` under its own dated naming, and the run ends
    with no structured output at all — ``claude_result()`` with no structured argument
    is exactly that envelope. The artefact is on disk either way, so losing it because
    the model went quiet would be the tracker's fault, not the session's. The brief is
    therefore looked up by the name the skill uses, and the ticket page must show and
    serve it just as it would after a well-behaved run.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    briefs_dir = Path(cron_settings.BRIEFS_DIR)
    md_path = briefs_dir / "2026-09-17-CON-7.md"
    html_path = briefs_dir / "2026-09-17-CON-7.html"
    html_body = "<!doctype html><html><body><h1>CON-7</h1><p>Unreported brief.</p></body></html>"

    def write_the_brief(call) -> None:
        md_path.write_text("# CON-7\n\nUnreported brief.\n")
        html_path.write_text(html_body)

    fake_processes.on("claude", stdout=fakes.claude_result(), side_effect=write_the_brief)

    brief_on_demand(client, ticket.id)

    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail.get("brief"), f"no brief was stored for CON-7: {detail.get('brief')!r}"
    assert detail["brief"]["html_path"] == str(html_path)

    served = client.get(f"/tickets/{ticket.id}/brief")
    assert served.status_code == 200, served.content
    assert "text/html" in served["Content-Type"], served["Content-Type"]
    assert served.content.decode() == html_body


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"returncode": 1, "stderr": "claude: credit balance too low"}, id="non_zero_exit"),
        pytest.param({"timeout": True}, id="timed_out"),
    ],
)
def test_failed_or_timed_out_claude_run_marks_session_failed_and_raises_cron_error(
    client, cron_settings, fake_processes, linear_transport, failure
):
    """A headless run can die two ways, and both must leave the same clean wreckage
    behind (§4 C2.6).

    Either the binary exits non-zero — no credit, a bad flag, a crash — or it never
    comes back and ``CLAUDE_SESSION_TIMEOUT_SECONDS`` kills it, which reaches us as a
    ``TimeoutExpired`` rather than a result to parse. The distinction matters to the
    code and to nobody else, so it is parametrized: in both cases the ticket must end
    up with no brief (half a brief is worse than none), the session row must stop
    claiming to be ``running`` or the sessions page shows a ghost forever, and a human
    must be told through an alert. The alert carries the session itself, nested as the
    ``Actor`` the rest of the API uses, so the alerts page can offer a resume button
    straight from the failure. The run as a whole still finishes: one dead session is
    not a dead run.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    fake_processes.on("claude", **failure)

    ended = brief_on_demand(client, ticket.id)

    assert fake_processes.calls_to("claude"), "no claude process was started at all"
    assert ended["status"] == "finished", ended
    assert client.get(f"/tickets/{ticket.id}").json()["brief"] is None

    [session] = [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id]
    assert session["status"] == "failed", session

    failures = [
        alert
        for alert in client.get("/alerts").json()
        if alert["kind"] == "cron_error"
        and (alert["session"] or {}).get("session_id") == session["session_id"]
    ]
    assert len(failures) == 1, client.get("/alerts").json()
    assert failures[0]["session"]["name"] == session["name"]
    assert failures[0]["session"]["directory"] == session["directory"]


def test_claude_is_launched_with_nested_session_env_removed(
    client, cron_settings, fake_processes, linear_transport, monkeypatch
):
    """A spawned session must not believe it is nested inside this one (§4 C2.9, §5).

    The backend is very likely started from a Claude Code session itself — that is how
    this project is built — and such a session marks its environment with ``CLAUDECODE``
    and ``CLAUDE_CODE_ENTRYPOINT``. Every child process inherits those marks by default,
    so a headless ``claude`` spawned by a run would read them and take itself for a
    nested run. The environment each call is started with must therefore have both names
    removed. Scrubbing is not the same as starting from nothing: the session still needs
    ``PATH``, ``HOME`` and the rest of the ambient environment to find its binary and its
    credentials, so an ordinary variable set here must survive — otherwise handing over
    an empty environment would pass this test while breaking every real run.
    """
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("TASK_TRACKING_ENV_PROBE", "inherited")
    ticket = imported_con7(client, cron_settings, linear_transport)
    fake_processes.on("claude", stdout=fakes.claude_result(brief_output(cron_settings)))

    brief_on_demand(client, ticket.id)

    invocations = fake_processes.calls_to("claude")
    assert invocations, "no claude process was started at all"
    for call in invocations:
        env = call.env
        assert env is not None, call.argv
        assert "CLAUDECODE" not in env, sorted(env)
        assert "CLAUDE_CODE_ENTRYPOINT" not in env, sorted(env)
        assert env.get("TASK_TRACKING_ENV_PROBE") == "inherited", sorted(env)


def test_brief_endpoint_is_404_without_a_brief_or_when_the_file_is_gone(
    client, cron_settings, fake_processes, linear_transport
):
    """Nothing to serve is a 404, in all three ways there can be nothing (§4 C2.10).

    ``GET /tickets/{id}/brief`` is the only endpoint whose answer lives outside the
    database, so "is there a brief?" is two questions, not one. A ticket nobody has
    heard of and a ticket that simply has not been briefed yet are the easy pair. The
    third is the one that bites: a brief row can outlive the HTML it points at —
    ``BRIEFS_DIR`` is an ordinary directory a human can tidy, and the file can also be
    lost to a machine move or a wiped tmp dir — and from the reader's side that is the
    same situation as never having been briefed, not a fault in the tracker. So the
    stale row must read as gone rather than blow up as a 500, which would page somebody
    over a deleted file. That case is built the only honest way: a real successful brief
    run, exactly as in C2.4, and then the HTML deleted behind the tracker's back.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    briefs_dir = Path(cron_settings.BRIEFS_DIR)

    def write_the_brief(call) -> None:
        """Write the brief the way the skill does: one dated pair per identifier."""
        identifier = (call.arg_after("-p") or " ").split()[1]
        (briefs_dir / f"2026-09-17-{identifier}.md").write_text(f"# {identifier}\n")
        (briefs_dir / f"2026-09-17-{identifier}.html").write_text(
            f"<!doctype html><html><body><h1>{identifier}</h1></body></html>"
        )

    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(brief_output(cron_settings)),
        side_effect=write_the_brief,
    )

    # CON-8 came in with CON-7 and nobody asked for its brief: real, but never briefed.
    unbriefed = next(
        row for row in client.get("/tickets").json() if row["linear_identifier"] == "CON-8"
    )
    assert client.get(f"/tickets/{unbriefed['id']}").json()["brief"] is None
    assert client.get(f"/tickets/{unbriefed['id']}/brief").status_code == 404

    unknown_id = max(row["id"] for row in client.get("/tickets").json()) + 1000
    assert client.get(f"/tickets/{unknown_id}").status_code == 404, "id is not unknown"
    assert client.get(f"/tickets/{unknown_id}/brief").status_code == 404

    brief_on_demand(client, ticket.id)

    stored = client.get(f"/tickets/{ticket.id}").json()["brief"]
    assert stored, "the run stored no brief, so there is no file to delete"
    assert client.get(f"/tickets/{ticket.id}/brief").status_code == 200

    Path(stored["html_path"]).unlink()

    gone = client.get(f"/tickets/{ticket.id}/brief")
    assert gone.status_code == 404, gone.content


def test_no_import_and_no_schedule_ever_writes_a_brief(
    client, cron_settings, fake_processes, linear_transport
):
    """A brief is paid work about one ticket, so only a person pressing its button starts one.

    CON-7 arrives in Linear's Todo with no brief — exactly what the old fifteen-minute
    pass used to brief unasked. Now the import that brings it in starts no ``claude``,
    and neither does a second import. Both of the ticket's schedules are then turned on
    and fall due: the scheduled run that follows does triage and explanations (there is
    nothing for either here, since the ticket has no pull request) and still writes no
    brief, because a brief has no schedule to fall due. The negative is guarded: the
    scheduled run did reach both of its steps, so it was a run that could have briefed.
    """
    ticket = imported_con7(client, cron_settings, linear_transport)
    assert client.get(f"/tickets/{ticket.id}").json()["linear_state_type"] == "unstarted"
    fake_processes.on("claude", stdout=fakes.claude_result(brief_output(cron_settings)))

    run_import(client)
    assert fake_processes.calls_to("claude") == []

    switched_on(client, ticket.id, "pr_triage", "explain_diff")
    run = run_due(client, FIRST_SLOT)

    assert run["summary"] == "0 explanations, 0 triages", run
    assert fake_processes.calls_to("claude") == []
    assert briefed_identifiers(fake_processes) == []
    detail = client.get(f"/tickets/{ticket.id}").json()
    assert detail["brief"] is None
    assert [s for s in client.get("/sessions").json() if s["ticket_id"] == ticket.id] == []
