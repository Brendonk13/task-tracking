"""Diff explanations on a ticket's schedule: what a due schedule does, and what it leaves.

Every test hangs the captured PR 10172 on a hand-raised CON-2386 ticket, turns the
ticket's explain-diff schedule on at 4:57 PM Eastern (``NOW``), and lets the tick at
5:00 PM (``FIRST_SLOT``) do the work, as the system cron line and its worker would. The
default schedule is hourly, so the next slot after that is 6:00 PM (``NEXT_HOUR``).
Commit ranges, which ride on the same tick, are in ``test_commit_ranges``; the
on-demand button is in ``test_automations_on_demand``.
"""

import json
import re
from pathlib import Path

import pytest
from django.utils.dateparse import parse_datetime

from tracker import models
from tracker.tests import fakes
from tracker.tests.fakes import fixture_json
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    next_run_at,
    raise_ticket_for,
    run_due,
    scheduled,
    switched_on,
    tick,
    ticked,
)
from tracker.tests.test_crons_prs import (
    import_pull_requests,
    listed_pr,
    number_for,
    serve_view,
    views_of,
)
from tracker.tests.test_crons_triage import (
    analysis_for,
    answer_triage,
    serve_pending_review,
    triage_calls,
)

pytestmark = pytest.mark.django_db

PR_REPO = "mosaic-avantos/avantos"
EXPLAIN_SKILL = "/explain-diff-html"
EXPLAINED_IDENTIFIER = "CON-2386"
NEW_HEAD = "f00dfacecafebeef0123456789abcdef01234567"
NEXT_HOUR = "2026-12-01 23:00:03"
"""Just after the hourly schedule's second slot, 6:00 PM Eastern."""


def ticket_with_explain_on(client, cron_settings, fake_processes) -> tuple[int, dict]:
    """A ticket for CON-2386, PR 10172 imported and linked, and its explanations turned on.

    ``gh pr view`` answers every PR as still open at its imported head until a test
    serves something else. Returns the ticket id and the PR as the API lists it.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id = raise_ticket_for(client, EXPLAINED_IDENTIFIER)
    pull_request = import_pull_requests(client, cron_settings, fake_processes)[number]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    assert pull_request["explanation"] is None, pull_request
    switched_on(client, ticket_id, "explain_diff")
    return ticket_id, pull_request


def link(client, ticket_id: int, number: int) -> dict:
    """Say by hand that the captured PR ``number`` is work on this ticket too."""
    pull_request = next(pr for pr in client.get("/pull-requests").json() if pr["number"] == number)
    linked = client.patch(
        f"/pull-requests/{pull_request['id']}",
        json={"ticket_id": ticket_id, "actor_session_id": "human"},
    )
    assert linked.status_code == 200, linked.content
    return linked.json()


def asked_path(call: fakes.Call, cron_settings) -> Path:
    """The file the prompt told the run to write, read back out of the prompt."""
    directory = str(Path(cron_settings.CRON_WORK_DIR) / "explanations")
    prompt = call.arg_after("-p") or ""
    paths = [
        word.strip("'\"`,.;:()")
        for word in re.split(r"\s+", prompt)
        if word.strip("'\"`,.;:()").startswith(directory + "/")
    ]
    assert paths, (directory, prompt)
    return Path(paths[0])


def is_explanation(argv: list[str]) -> bool:
    return argv[0].endswith("claude") and any(EXPLAIN_SKILL in arg for arg in argv)


def answer_explanations(fake_processes, cron_settings, *, report_path: bool = True, **reply):
    """Make every explanation ``claude`` do what the skill does, and say where it wrote.

    The HTML goes to the path the prompt named, and the structured output names it back
    — or, with ``report_path=False``, the run goes quiet about where it put the file.
    """

    def write(call: fakes.Call) -> None:
        path = asked_path(call, cron_settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"<!doctype html><html><body>{path.name}</body></html>")

    def envelope(call: fakes.Call) -> str:
        structured = {"summary": "Explains the unskipped test."}
        if report_path:
            structured["html_path"] = str(asked_path(call, cron_settings))
        return fakes.claude_result(structured)

    fake_processes.replies.append(
        fakes.Reply(match=is_explanation, side_effect=write, stdout_for=envelope, **reply)
    )


def explanation_calls(fake_processes) -> list[fakes.Call]:
    return [call for call in fake_processes.calls_to("claude") if is_explanation(call.argv)]


def explained_numbers(calls: list[fakes.Call]) -> set[int]:
    return {int(re.search(r"PR #(\d+)", call.arg_after("-p")).group(1)) for call in calls}


def test_a_due_schedule_explains_the_tickets_pr_in_its_checkout_with_a_read_only_session(
    client, cron_settings, fake_processes
):
    """A ticket's PR with nothing explaining its head gets one explanation session.

    The run first asks GitHub what the PR looks like now, because nothing else keeps the
    row fresh between the imports a person asks for — and asks only about the due
    ticket's PRs, not every PR it knows. What it then starts is a managed session like
    any other: written before the process, in the checkout configured for the PR's
    repo, linked to the ticket. The fake ``claude`` is asked what ``GET /sessions``
    showed at the moment it started, so the ordering is asserted rather than assumed.

    The argv is the other half: the skill, the PR, its branch and the head being
    explained, fetch-don't-checkout, and one exact file under
    ``CRON_WORK_DIR/explanations/`` named for the date, repo, number and session, granted
    with ``--add-dir`` and demanded back by the schema; the deny list shuts every way of
    posting to GitHub or moving the checkout. Afterwards the PR carries the explanation,
    naming the head it was run against, and the schedule waits for 6:00 PM.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    listed_when_started: dict[str, list[dict]] = {}

    def snapshot(call: fakes.Call) -> None:
        listed_when_started[call.arg_after("--session-id")] = client.get("/sessions").json()

    answer_explanations(fake_processes, cron_settings)
    write = fake_processes.replies[-1].side_effect
    fake_processes.replies[-1].side_effect = lambda call: (snapshot(call), write(call))

    run = ticked(client, FIRST_SLOT)

    assert run["status"] == "finished", run
    assert run["summary"] == "1 explanation", run
    assert len(views_of(fake_processes, number)) == 1, fake_processes.argvs_to("gh")
    for other in (pr["number"] for pr in fixture_json("gh/pr_list.json")):
        if other != number:
            assert views_of(fake_processes, other) == [], other

    [call] = explanation_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    [session] = [s for s in listed_when_started[session_id] if s["session_id"] == session_id]
    assert session["purpose"] == "diff_explanation"
    assert session["status"] == "running"
    assert session["model"] == "opus"
    assert session["effort"] == "medium"
    assert session["directory"] == cron_settings.REPO_DIRS[PR_REPO]
    assert session["ticket_id"] == ticket_id
    assert call.cwd == cron_settings.REPO_DIRS[PR_REPO]

    captured = listed_pr(number)
    prompt = call.arg_after("-p") or ""
    assert prompt.startswith(EXPLAIN_SKILL), prompt
    assert f"#{number}" in prompt and PR_REPO in prompt, prompt
    assert captured["headRefName"] in prompt and captured["headRefOid"] in prompt, prompt
    assert f"git fetch origin {captured['headRefName']}" in prompt, prompt

    explanations_dir = Path(cron_settings.CRON_WORK_DIR) / "explanations"
    path = asked_path(call, cron_settings)
    assert path.parent == explanations_dir, path
    assert path.name == (
        f"2026-12-01-explanation-{PR_REPO.replace('/', '-')}-pr{number}-{session_id}.html"
    ), path.name
    granted = [call.argv[i + 1] for i, arg in enumerate(call.argv) if arg == "--add-dir"]
    assert str(explanations_dir) in granted and "/tmp" in granted, call.argv
    schema = json.loads(call.arg_after("--json-schema") or "")
    assert "html_path" in schema.get("required", []), schema
    allowed = call.values_after("--allowedTools")
    assert {"Read", "Write", "Bash(git fetch:*)", "Bash(git show:*)"} <= set(allowed), allowed
    denied = call.values_after("--disallowedTools")
    assert {
        "Edit",
        "Bash(gh pr comment:*)",
        "Bash(gh pr review:*)",
        "Bash(gh api -X:*)",
        "Bash(git commit:*)",
        "Bash(git push:*)",
        "Bash(git checkout:*)",
    } <= set(denied), denied
    assert str(path) in (call.arg_after("--append-system-prompt") or ""), call.argv

    after = client.get(f"/pull-requests/{pull_request['id']}").json()
    assert after["explanation"]["head_sha"] == captured["headRefOid"], after
    assert after["explanation"]["session"]["session_id"] == session_id, after
    finished = next(s for s in client.get("/sessions").json() if s["session_id"] == session_id)
    assert finished["status"] == "finished", finished
    assert finished["result_summary"] == "Explains the unskipped test.", finished
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


def test_explanation_is_credited_to_the_head_read_before_the_run_not_after(
    client, cron_settings, fake_processes
):
    """A push that lands mid-run does not make the new head look explained.

    An explanation takes minutes, and anything can write a new head onto the row in the
    meantime — an import, a triage asking GitHub. The session was pointed at the commit
    read before it started, so that is the commit it describes; crediting it with the
    row's head afterwards would mark code nobody explained as explained, and the next
    slot would pass it over for good.
    """
    _ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    write = fake_processes.replies[-1].side_effect

    def pushed_mid_run(call: fakes.Call) -> None:
        write(call)
        models.PullRequest.objects.filter(id=pull_request["id"]).update(head_sha=NEW_HEAD)

    fake_processes.replies[-1].side_effect = pushed_mid_run

    tick(client, FIRST_SLOT)

    after = client.get(f"/pull-requests/{pull_request['id']}").json()
    assert after["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["head_sha"] == pull_request["head_sha"], after


def test_an_unchanged_head_starts_no_session_and_the_schedule_still_advances(
    client, cron_settings, fake_processes
):
    """An explanation of the same commit is the same explanation, so none is started.

    The schedule fires every hour over the same PRs, and a session is expensive, so
    "needs explaining" means "the head moved since the last explanation" — the git sha
    the explanation remembers. At 6:00 PM GitHub still reports the head explained at
    5:00, so nothing starts, yet the ticket was looked at: it waits for 7:00 PM, and the
    tick a minute later has nothing due.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    ticked(client, FIRST_SLOT)

    second = ticked(client, NEXT_HOUR)

    assert len(views_of(fake_processes, number)) == 2, "the second slot did not ask GitHub"
    assert len(explanation_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    assert second["summary"] == "0 explanations", second
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-02T00:00:00+00:00"
    assert tick(client, "2026-12-01 23:01:03").status_code == 204


def test_a_push_since_the_last_explanation_is_explained_again_and_replaces_it(
    client, cron_settings, fake_processes
):
    """A new head is new work, and the PR keeps one explanation: the latest.

    By 6:00 PM GitHub reports a new head, which the run writes onto the row along with
    the push time, so the 5:00 explanation is visibly stale. The run explains the new
    head and replaces the old explanation rather than adding a second to choose between.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    _ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    ticked(client, FIRST_SLOT)
    first = client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"]

    serve_view(fake_processes, number, head=NEW_HEAD)
    run = ticked(client, NEXT_HOUR)

    assert run["summary"] == "1 explanation", run
    after = client.get(f"/pull-requests/{pull_request['id']}").json()
    assert after["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["session"]["session_id"] != first["session"]["session_id"]
    assert parse_datetime(after["last_pushed_at"]) == parse_datetime("2026-12-01T21:30:00Z")
    assert models.DiffExplanation.objects.count() == 1


def test_failed_explanation_raises_cron_error_leaves_the_old_one_and_is_retried(
    client, cron_settings, fake_processes
):
    """A run that dies explains nothing, and the work stays owed.

    The explanation already on the PR is still the last one that finished, so it is left
    exactly as it was, and the failure is reported the way every dead managed run is:
    the session reads ``failed`` and one ``cron_error`` names the PR and carries the
    session. The stored head still differs from the PR's, so the next slot tries again
    with a fresh session.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    _ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    ticked(client, FIRST_SLOT)
    before = client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"]

    serve_view(fake_processes, number, head=NEW_HEAD)
    fake_processes.replies.append(
        fakes.Reply(match=is_explanation, returncode=1, stderr="credit balance too low")
    )
    ticked(client, NEXT_HOUR)

    assert client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"] == before
    failed = explanation_calls(fake_processes)[-1].arg_after("--session-id")
    session = next(s for s in client.get("/sessions").json() if s["session_id"] == failed)
    assert session["status"] == "failed", session
    [alert] = [a for a in client.get("/alerts").json() if a["session"]]
    assert alert["kind"] == "cron_error", alert
    assert alert["session"]["session_id"] == failed
    assert alert["pull_request"]["id"] == pull_request["id"]
    assert f"Explanation of PR #{number} failed" in alert["message"], alert
    assert "credit balance too low" in alert["message"], alert

    fake_processes.replies.pop()
    ticked(client, "2026-12-02 00:00:03")

    calls = explanation_calls(fake_processes)
    assert len(calls) == 3, fake_processes.argvs_to("claude")
    assert calls[2].arg_after("--session-id") != failed
    final = client.get(f"/pull-requests/{pull_request['id']}").json()
    assert final["explanation"]["head_sha"] == NEW_HEAD, final


def test_a_ticket_the_allowance_ran_out_on_stays_due_and_the_next_minute_finishes_it(
    client, cron_settings, fake_processes
):
    """One run, one allowance; a ticket it could not finish is not given its turn.

    The ticket has two open PRs needing an explanation and a run may start one session.
    The 5:00 run explains one, and the schedule is left due rather than made to wait an
    hour with a PR unlooked-at. So the tick at 5:01 starts a run, which explains the
    other — the first is passed over, its head now explained — and only then moves the
    schedule to 6:00.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    number, other = number_for(EXPLAINED_IDENTIFIER), number_for("CON-2223")
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    link(client, ticket_id, other)
    answer_explanations(fake_processes, cron_settings)

    ticked(client, FIRST_SLOT)

    assert len(explanation_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T22:00:00+00:00"

    ticked(client, "2026-12-01 22:01:03")

    calls = explanation_calls(fake_processes)
    assert len(calls) == 2, fake_processes.argvs_to("claude")
    assert explained_numbers(calls) == {number, other}
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


def test_a_pr_github_now_says_is_merged_is_not_explained_and_its_row_updated(
    client, cron_settings, fake_processes
):
    """A merged or closed PR's diff is final, so nothing is started for it.

    The run learns it from GitHub rather than from the row, which still says ``open``;
    the answer is written onto the row, and the schedule had its turn.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    serve_view(fake_processes, number, state="MERGED")
    answer_explanations(fake_processes, cron_settings)

    ticked(client, FIRST_SLOT)

    assert explanation_calls(fake_processes) == []
    assert client.get(f"/pull-requests/{pull_request['id']}").json()["state"] == "merged"
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


def test_a_pr_in_a_repo_with_no_checkout_is_alerted_without_asking_github(
    client, cron_settings, fake_processes, tmp_path
):
    """There is no safe default checkout, so a PR without one is not explained.

    A person turned the schedule on and is owed the reason, so the PR is alerted with
    the setting to fix. The ticket was looked at, so the schedule waits for 6:00 PM
    instead of starting an empty run, and the same alert, every minute.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cron_settings.REPO_DIRS = {"someone/else": str(elsewhere)}

    run = ticked(client, FIRST_SLOT)

    assert run["status"] == "finished", run
    assert views_of(fake_processes, number) == []
    assert explanation_calls(fake_processes) == []
    [alert] = [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alert["pull_request"]["number"] == number, alert
    assert "REPO_DIRS" in alert["message"], alert
    assert tick(client, "2026-12-01 22:01:03").status_code == 204


def test_one_pr_github_cannot_describe_does_not_cost_the_others_their_turn(
    client, cron_settings, fake_processes
):
    """A ``gh`` failure is caught per PR, alerted, and the ticket's next PR still runs.

    The alert quotes ``gh`` and names the PR, because a human has to find out which one
    is broken. Every PR was looked at, so the schedule moves on to its next slot rather
    than raising the same alert every minute.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 10
    working, broken = number_for(EXPLAINED_IDENTIFIER), number_for("CON-2223")
    ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    link(client, ticket_id, broken)
    fake_processes.on(
        "gh", "pr", "view", str(broken), returncode=1, stderr="Could not resolve to a PR"
    )
    answer_explanations(fake_processes, cron_settings)

    run = ticked(client, FIRST_SLOT)

    assert run["status"] == "finished", run
    assert explained_numbers(explanation_calls(fake_processes)) == {working}
    assert client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"]
    [alert] = [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alert["pull_request"]["number"] == broken, alert
    assert "Could not resolve to a PR" in alert["message"], alert
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


@pytest.mark.parametrize(
    ("write_file", "stored"),
    [
        pytest.param(True, True, id="silent_run_found_at_the_asked_path"),
        pytest.param(False, False, id="silent_run_left_nothing"),
    ],
)
def test_explanation_path_falls_back_to_the_asked_file_only_when_it_exists(
    client, cron_settings, fake_processes, write_file, stored
):
    """A run that does not say where it wrote is looked for where it was told to write.

    The file is the point of the run, so losing it because the model went quiet would be
    the tracker's fault. But a pointer to nothing would put a link on the PR that 404s,
    so a quiet run that left no file stores nothing — and, since its head is still
    unexplained, the next slot tries again.
    """
    _ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings, report_path=False)
    if not write_file:
        fake_processes.replies[-1].side_effect = None

    ticked(client, FIRST_SLOT)

    explanation = client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"]
    assert (explanation is not None) == stored, explanation
    [call] = explanation_calls(fake_processes)
    session = next(
        s for s in client.get("/sessions").json()
        if s["session_id"] == call.arg_after("--session-id")
    )
    assert session["status"] == "finished", session


def test_a_checkout_that_is_not_there_names_only_the_explain_step_and_settles_the_schedule(
    client, cron_settings, fake_processes
):
    """The ``REPO_DIRS`` alert of a scheduled run names that run's steps, and only once.

    Only the explanation is due, so the alert says the explain step stood down and
    nothing about briefs or triage, which this run was never going to do. Standing down
    gives the due schedule its turn: left due, the next minute's tick would start the
    same empty run and write the same alert, every minute until the config is fixed.
    """
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    cron_settings.REPO_DIRS = {PR_REPO: "/nonexistent/checkout"}

    run = ticked(client, FIRST_SLOT)

    messages = [
        alert["message"]
        for alert in client.get("/alerts").json()
        if alert["cron_run_id"] == run["id"]
    ]
    assert len(messages) == 1, messages
    assert "explain pull request diffs" in messages[0], messages
    assert "brief" not in messages[0] and "triage" not in messages[0], messages
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"
    assert tick(client, "2026-12-01 22:01:03").status_code == 204


def test_a_due_explanation_with_claude_unset_stands_down_once_and_waits_for_its_next_slot(
    client, cron_settings, fake_processes
):
    """A step that cannot start says so once per slot, not once per minute.

    ``CLAUDE_BIN`` is blank, so the explain step is skipped with one alert naming the
    variable. The due schedule is given its turn all the same, so the tick at 5:01 has
    nothing due and answers 204 rather than starting another empty run with another
    copy of the alert.
    """
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    cron_settings.CLAUDE_BIN = ""

    run = ticked(client, FIRST_SLOT)

    assert run["summary"] == "", run
    alerts = [a["message"] for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alerts == ["Skipped explain pull request diffs: set CLAUDE_BIN."], alerts
    assert explanation_calls(fake_processes) == []
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"
    assert tick(client, "2026-12-01 22:01:03").status_code == 204


def test_a_run_with_only_explanations_due_never_checks_or_alerts_triages_settings(
    client, cron_settings, fake_processes
):
    """A step with nothing due is not part of the run, so its config is nobody's problem.

    ``GITHUB_USER`` is blank, which only triage needs. The hourly explanation falls due
    on a ticket whose triage schedule is off, and the run explains it without a word
    about triage: an alert that the triage step was skipped would send a person to fix
    a setting for work nobody asked to have done.
    """
    _ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    cron_settings.GITHUB_USER = ""
    answer_explanations(fake_processes, cron_settings)

    run = ticked(client, FIRST_SLOT)

    assert run["summary"] == "1 explanation", run
    assert [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]] == []


def test_a_ticket_whose_explain_schedule_is_off_is_never_looked_at(
    client, cron_settings, fake_processes
):
    """Off means the clock passes the ticket over: nothing is asked, started or recorded.

    The tick answers 204 — there is no work, so no run row — and a scheduled run forced
    by hand neither asks GitHub about the PR nor starts a session. Turned back on, the
    ticket is due at its next slot.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    scheduled(client, ticket_id, explain_diff={"enabled": False})
    answer_explanations(fake_processes, cron_settings)

    assert tick(client, FIRST_SLOT).status_code == 204
    run_due(client, "2026-12-01 22:00:30")

    assert views_of(fake_processes, number) == []
    assert explanation_calls(fake_processes) == []

    switched_on(client, ticket_id, "explain_diff", at="2026-12-01 22:30:00")
    run = ticked(client, NEXT_HOUR)

    assert run["summary"] == "1 explanation", run


def test_a_ticket_a_person_is_having_explained_by_hand_is_passed_over_but_given_its_turn(
    client, cron_settings, fake_processes
):
    """The clock gives way to a button somebody pressed and is waiting on.

    Two sessions over the same commit would pay twice for one explanation, so while an
    on-demand explanation of this ticket is in flight the scheduled run leaves its PRs
    alone — and still moves the schedule on, or it would be due, and skipped, every
    minute until the button's run ends.
    """
    number = number_for(EXPLAINED_IDENTIFIER)
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    answer_explanations(fake_processes, cron_settings)
    pressed = client.post(f"/tickets/{ticket_id}/automations/explain_diff/run")
    assert pressed.status_code == 202, pressed.content

    run = ticked(client, FIRST_SLOT)

    assert run["summary"] == "0 explanations", run
    assert views_of(fake_processes, number) == []
    assert explanation_calls(fake_processes) == []
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


def test_explanations_falling_due_with_triage_go_first_and_share_one_allowance(
    client, cron_settings, fake_processes
):
    """Every session a minute starts is paid for out of the one run's allowance.

    Both of the ticket's schedules come due at 5:00 PM, and there is a head nobody
    explained and a comment waiting: two sessions owed, one allowed. Explanations go
    first — the step that also carries the commit ranges a person is watching — so the
    5:00 run explains and leaves the triage, and its schedule, due. The tick at 5:01
    then has only the triage to do, and does it; the explanation, already given its
    turn, is not looked at again until 6:00.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    number = number_for(EXPLAINED_IDENTIFIER)
    serve_pending_review(fake_processes, number)
    ticket_id, _pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    switched_on(client, ticket_id, "pr_triage")
    answer_triage(fake_processes, cron_settings, analysis_for(number))
    answer_explanations(fake_processes, cron_settings)

    first = ticked(client, FIRST_SLOT)

    assert first["summary"] == "1 explanation, 0 triages", first
    assert len(explanation_calls(fake_processes)) == 1
    assert triage_calls(fake_processes) == []
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:00:00+00:00"
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"

    second = ticked(client, "2026-12-01 22:01:03")

    assert second["summary"] == "1 triage", second
    assert len(explanation_calls(fake_processes)) == 1
    assert len(triage_calls(fake_processes)) == 1
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def test_explanation_endpoint_serves_the_html_and_is_404_when_there_is_nothing_to_serve(
    client, cron_settings, fake_processes, django_assert_num_queries
):
    """The explanation is a page, served like a brief, and missing in the same three ways.

    The listing that links to it is checked on the way: it nests the explanation and the
    session that wrote it, and must stay one query however many PRs it holds.

    A PR nobody has heard of, a PR never explained, and a PR whose explanation row
    outlived its file — ``CRON_WORK_DIR`` is an ordinary directory someone can tidy —
    are all nothing to serve, so all three are 404 rather than a 500 over a deleted file.
    """
    _ticket_id, pull_request = ticket_with_explain_on(client, cron_settings, fake_processes)
    unexplained = next(
        pr for pr in client.get("/pull-requests").json() if pr["id"] != pull_request["id"]
    )
    answer_explanations(fake_processes, cron_settings)

    ticked(client, FIRST_SLOT)

    with django_assert_num_queries(1):
        listed = client.get("/pull-requests").json()
    assert sum(pr["explanation"] is not None for pr in listed) == 1, listed

    [call] = explanation_calls(fake_processes)
    path = asked_path(call, cron_settings)
    served = client.get(f"/pull-requests/{pull_request['id']}/explanation")
    assert served.status_code == 200, served.content
    assert "text/html" in served["Content-Type"], served["Content-Type"]
    assert served.content.decode() == path.read_text()

    assert client.get(f"/pull-requests/{unexplained['id']}/explanation").status_code == 404
    assert client.get("/pull-requests/9999/explanation").status_code == 404
    path.unlink()
    assert client.get(f"/pull-requests/{pull_request['id']}/explanation").status_code == 404
