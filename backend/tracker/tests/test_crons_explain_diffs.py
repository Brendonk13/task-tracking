import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.utils.dateparse import parse_datetime
from freezegun import freeze_time

from tracker import models
from tracker.tests import fakes
from tracker.tests.conftest import run_cron
from tracker.tests.fakes import fixture_json

pytestmark = pytest.mark.django_db

PR_REPO = "mosaic-avantos/avantos"
EXPLAIN_SKILL = "/explain-diff-html"
EXPLAINED_IDENTIFIER = "CON-2386"
IMPORTED = "2026-09-21T11:45:00Z"
START = "2026-09-21T12:00:00Z"
NEW_HEAD = "f00dfacecafebeef0123456789abcdef01234567"


def listed_pr(number: int) -> dict:
    """The ``gh pr list`` capture's entry for one PR, as GitHub printed it."""
    return next(pr for pr in fixture_json("gh/pr_list.json") if pr["number"] == number)


def explained_number() -> int:
    """The captured PR whose branch names the ticket these tests hang it on."""
    return next(
        pr["number"]
        for pr in fixture_json("gh/pr_list.json")
        if EXPLAINED_IDENTIFIER.lower() in pr["headRefName"].lower()
    )


def import_pull_requests(client, cron_settings, fake_processes) -> dict[int, dict]:
    """Run one ordinary pass that only GitHub can answer, and return the PRs it imported.

    Linear is left unconfigured, so the ticket step stands down with its own alert and
    there is nothing to brief; the PRs arrive from the real ``gh pr list`` capture, and
    their comment feeds are silent, so nothing is triaged either. What is left is the
    rows the explain-diffs cron works on, exactly as an import writes them.
    """
    cron_settings.LINEAR_API_KEY = ""
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    with freeze_time(IMPORTED):
        run_cron(client)
    return {pr["number"]: pr for pr in client.get("/pull-requests").json()}


def serve_view(fake_processes, number: int, *, head: str | None = None, state: str = "OPEN"):
    """Answer ``gh pr view <number>`` with the capture's PR, moved to ``head`` if given.

    A push is a new head commit, so a moved PR is the same payload with a different
    ``headRefOid`` and that commit appended to ``commits``; its committer date is later
    than anything before it, the way a push's would be.
    """
    payload = dict(listed_pr(number))
    payload["state"] = state
    if head is not None:
        payload["headRefOid"] = head
        payload["commits"] = [
            *payload["commits"],
            {
                **payload["commits"][-1],
                "oid": head,
                "committedDate": "2026-09-21T11:30:00Z",
            },
        ]
    fake_processes.on("gh", "pr", "view", str(number), stdout=json.dumps(payload))


def mark(client, pull_request_id: int, interval_minutes: int | None):
    response = client.put(
        f"/pull-requests/{pull_request_id}/explain-diff",
        json={"interval_minutes": interval_minutes},
    )
    assert response.status_code == 200, response.content
    return response.json()


def explain(client) -> dict:
    """Run one explain-diffs run in-process and return its ``CronRun`` JSON."""
    call_command("run_cron", "--kind", "explain_diffs")
    runs = [run for run in client.get("/crons/runs").json() if run["kind"] == "explain_diffs"]
    assert runs, "no explain-diffs run was recorded"
    return max(runs, key=lambda run: run["id"])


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


def views_of(fake_processes, number: int) -> list[fakes.Call]:
    return [
        call
        for call in fake_processes.calls_to("gh")
        if call.argv[1:4] == ["pr", "view", str(number)]
    ]


def test_marked_pr_whose_head_moved_is_explained_in_its_checkout_with_a_read_only_session(
    client, cron_settings, fake_processes
):
    """A marked PR with nothing explaining its head gets one explanation session.

    The run first asks GitHub what the PR looks like now, because it runs between
    passes and the row can be a quarter of an hour stale. What it then starts is a
    managed session like any other: written before the process, in the checkout
    configured for the PR's repo, linked to the PR's ticket, and named for its purpose.
    The fake ``claude`` is asked what ``GET /sessions`` showed at the moment it started,
    so the ordering is asserted rather than assumed.

    The argv is the other half. The prompt names the skill, the PR, its branch and the
    head being explained, tells the run to fetch the branch rather than check it out,
    and names one exact file under ``CRON_WORK_DIR/explanations/`` whose name starts
    with today's date — the skill insists on that — then the repo and the number, and
    ends in the session id. That directory is granted with ``--add-dir``; the schema
    demands the path back; the deny list shuts every way of posting to GitHub or moving
    the checkout. Afterwards the PR carries the explanation, naming the head it was run
    against and the session that wrote it.
    """
    number = explained_number()
    raised = client.post(
        "/tickets",
        json={
            "title": f"Hand-raised for {EXPLAINED_IDENTIFIER}",
            "linear_url": f"https://linear.app/avantos/issue/{EXPLAINED_IDENTIFIER}/flaky",
            "actor_session_id": "human",
        },
    )
    assert raised.status_code == 201, raised.content
    ticket_id = raised.json()["id"]

    prs = import_pull_requests(client, cron_settings, fake_processes)
    pull_request = prs[number]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    assert pull_request["explanation"] is None, pull_request
    mark(client, pull_request["id"], 15)
    serve_view(fake_processes, number)

    listed_when_started: dict[str, list[dict]] = {}

    def snapshot(call: fakes.Call) -> None:
        listed_when_started[call.arg_after("--session-id")] = client.get("/sessions").json()

    answer_explanations(fake_processes, cron_settings)
    fake_processes.replies[-1].side_effect = (
        lambda call, write=fake_processes.replies[-1].side_effect: (snapshot(call), write(call))
    )

    with freeze_time(START):
        run = explain(client)

    assert run["status"] == "finished", run
    assert run["summary"] == "1 explanation", run
    assert len(views_of(fake_processes, number)) == 1, fake_processes.argvs_to("gh")

    calls = explanation_calls(fake_processes)
    assert len(calls) == 1, fake_processes.argvs_to("claude")
    call = calls[0]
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
        f"2026-09-21-explanation-{PR_REPO.replace('/', '-')}-pr{number}-{session_id}.html"
    ), path.name
    # ``--add-dir`` is repeated once per directory, so every occurrence is read.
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


def test_explanation_is_credited_to_the_head_read_before_the_run_not_after(
    client, cron_settings, fake_processes
):
    """A push that lands mid-run does not make the new head look explained.

    An explanation takes minutes, and the fifteen-minute pass can import a new head in
    the meantime. The session was pointed at the commit the run read before starting
    it, so that is the commit the explanation describes; crediting it with whatever the
    row says afterwards would mark code nobody explained as explained, and the next due
    check would never look at it. The mid-run import is played by writing the new head
    straight onto the row while the fake ``claude`` is "running".
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 15)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)
    write = fake_processes.replies[-1].side_effect

    def pushed_mid_run(call: fakes.Call) -> None:
        write(call)
        models.PullRequest.objects.filter(id=prs[number]["id"]).update(head_sha=NEW_HEAD)

    fake_processes.replies[-1].side_effect = pushed_mid_run

    with freeze_time(START):
        explain(client)

    after = client.get(f"/pull-requests/{prs[number]['id']}").json()
    assert after["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["head_sha"] == listed_pr(number)["headRefOid"], after


def test_only_marked_prs_are_asked_about_and_only_once_their_interval_has_run_out(
    client, cron_settings, fake_processes
):
    """``pull_requests_due`` is the whole schedule: marked, open, and interval elapsed.

    A PR nobody marked is never asked about — the interval is how a person asks. A
    marked PR is due at once, then not again until its interval has run out since the
    last check, and a check is a ``gh pr view``, so the calls at that boundary are the
    schedule. The endpoint says the same thing from the outside: 204 while nothing is
    due, 202 when something is.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    for other in prs:
        serve_view(fake_processes, other)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        assert len(views_of(fake_processes, number)) == 1

        clock.tick(timedelta(minutes=5))
        assert client.post("/crons/explain-diffs/run").status_code == 204
        explain(client)
        assert len(views_of(fake_processes, number)) == 1, "asked before the interval ran out"

        clock.tick(timedelta(minutes=5))
        explain(client)
        assert len(views_of(fake_processes, number)) == 2

    for other in prs:
        if other != number:
            assert views_of(fake_processes, other) == [], other


def test_unchanged_head_starts_no_session_and_waits_out_the_interval_again(
    client, cron_settings, fake_processes
):
    """An explanation of the same commit is the same explanation, so none is started.

    The cron runs every minute over the same marked PRs, and a session is expensive, so
    "needs explaining" means "the head moved since the last explanation". The second
    check finds the head the explanation already names and starts nothing — yet it is
    still a check: the PR waits out its interval again, which the endpoint shows as 204
    a minute later, instead of being asked about on every tick.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        clock.tick(timedelta(minutes=10))
        second = explain(client)
        assert len(views_of(fake_processes, number)) == 2
        clock.tick(timedelta(minutes=1))
        assert client.post("/crons/explain-diffs/run").status_code == 204

    assert len(explanation_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    assert second["summary"] == "0 explanations", second


def test_a_push_since_the_last_explanation_is_explained_again_and_replaces_it(
    client, cron_settings, fake_processes
):
    """A new head is new work, and the PR keeps one explanation: the latest.

    Before the second run the explanation is visibly stale — the PR's head is no longer
    the one it names, which is what the ticket page marks as outdated. The second run
    replaces it rather than adding a second one to choose between.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        first = client.get(f"/pull-requests/{prs[number]['id']}").json()["explanation"]

        serve_view(fake_processes, number, head=NEW_HEAD)
        clock.tick(timedelta(minutes=10))
        explain(client)

    after = client.get(f"/pull-requests/{prs[number]['id']}").json()
    assert after["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["head_sha"] == NEW_HEAD, after
    assert after["explanation"]["session"]["session_id"] != first["session"]["session_id"]
    assert parse_datetime(after["last_pushed_at"]) == parse_datetime("2026-09-21T11:30:00Z")
    assert models.DiffExplanation.objects.count() == 1


def test_failed_explanation_raises_cron_error_leaves_the_old_one_and_is_retried(
    client, cron_settings, fake_processes
):
    """A run that dies explains nothing, and the work stays owed.

    The explanation already on the PR is still the last one that finished, so it is
    left exactly as it was — same head, same session — and the failure is reported the
    way every dead managed run is: the session reads ``failed`` and one ``cron_error``
    names the PR and carries the session. Because the stored head still differs from the
    PR's, the next time the PR falls due it is tried again with a fresh session.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        before = client.get(f"/pull-requests/{prs[number]['id']}").json()["explanation"]

        serve_view(fake_processes, number, head=NEW_HEAD)
        fake_processes.replies.append(
            fakes.Reply(match=is_explanation, returncode=1, stderr="credit balance too low")
        )
        clock.tick(timedelta(minutes=10))
        explain(client)

        after = client.get(f"/pull-requests/{prs[number]['id']}").json()
        assert after["explanation"] == before, after

        failed = explanation_calls(fake_processes)[-1].arg_after("--session-id")
        session = next(s for s in client.get("/sessions").json() if s["session_id"] == failed)
        assert session["status"] == "failed", session

        alerts = [
            alert
            for alert in client.get("/alerts").json()
            if alert["kind"] == "cron_error" and alert["session"]
        ]
        assert len(alerts) == 1, alerts
        assert alerts[0]["session"]["session_id"] == failed
        assert alerts[0]["pull_request"]["id"] == prs[number]["id"]
        assert f"Explanation of PR #{number} failed" in alerts[0]["message"], alerts[0]
        assert "credit balance too low" in alerts[0]["message"], alerts[0]

        fake_processes.replies.pop()
        clock.tick(timedelta(minutes=10))
        explain(client)

    calls = explanation_calls(fake_processes)
    assert len(calls) == 3, fake_processes.argvs_to("claude")
    assert calls[2].arg_after("--session-id") != failed
    final = client.get(f"/pull-requests/{prs[number]['id']}").json()
    assert final["explanation"]["head_sha"] == NEW_HEAD, final


def test_at_most_cron_max_sessions_per_run_explanations_and_the_rest_wait_their_turn(
    client, cron_settings, fake_processes
):
    """One run, one allowance; a PR that does not fit is not even asked about.

    Two marked PRs both need explaining and the run may start one session. The first
    run explains one, and the other is left unchecked — so it is still due, and the
    next minute's run takes it rather than the one just explained.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    prs = import_pull_requests(client, cron_settings, fake_processes)
    marked = sorted(prs)[:2]
    for number in marked:
        mark(client, prs[number]["id"], 10)
        serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        first = explanation_calls(fake_processes)
        assert len(first) == 1, fake_processes.argvs_to("claude")
        asked = [number for number in marked if views_of(fake_processes, number)]
        assert len(asked) == 1, fake_processes.argvs_to("gh")

        clock.tick(timedelta(minutes=1))
        explain(client)

    calls = explanation_calls(fake_processes)
    assert len(calls) == 2, fake_processes.argvs_to("claude")
    explained = {
        int(re.search(r"PR #(\d+)", call.arg_after("-p")).group(1)) for call in calls
    }
    assert explained == set(marked), explained


def test_pr_merged_since_the_last_pass_is_not_explained_and_drops_out(
    client, cron_settings, fake_processes
):
    """A merged or closed PR's diff is final, so nothing is started for it.

    The run learns it from GitHub rather than from the row, which still says ``open``
    until the next pass; the answer is written onto the row, and a PR that is not open
    is no longer due at all.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 1)
    serve_view(fake_processes, number, state="MERGED")
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START) as clock:
        explain(client)
        clock.tick(timedelta(minutes=5))
        assert client.post("/crons/explain-diffs/run").status_code == 204

    assert explanation_calls(fake_processes) == []
    assert client.get(f"/pull-requests/{prs[number]['id']}").json()["state"] == "merged"


def test_pr_in_a_repo_with_no_checkout_is_passed_over_without_asking_github(
    client, cron_settings, fake_processes, tmp_path
):
    """There is no safe default checkout, so a PR without one is not explained.

    It is alerted and marked checked, so it waits out its interval instead of starting an
    empty run on every minute's trigger.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cron_settings.REPO_DIRS = {"someone/else": str(elsewhere)}

    with freeze_time(START):
        run = explain(client)

    assert run["status"] == "finished", run
    assert views_of(fake_processes, number) == []
    assert explanation_calls(fake_processes) == []
    [alert] = [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alert["pull_request"]["number"] == number, alert
    assert "REPO_DIRS" in alert["message"], alert
    with freeze_time(START):
        assert client.post("/crons/explain-diffs/run").status_code == 204


def test_one_pr_github_cannot_describe_does_not_cost_the_others_their_turn(
    client, cron_settings, fake_processes
):
    """A ``gh`` failure is caught per PR, alerted, and the next PR still runs.

    The alert quotes ``gh`` and names the PR, because a human has to find out which one
    is broken; the PR is marked checked, so it waits out its interval instead of raising
    the same alert every minute.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 10
    prs = import_pull_requests(client, cron_settings, fake_processes)
    broken, working = sorted(prs)[:2]
    for number in (broken, working):
        mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, working)
    fake_processes.on(
        "gh", "pr", "view", str(broken), returncode=1, stderr="Could not resolve to a PR"
    )
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START):
        run = explain(client)

    assert run["status"] == "finished", run
    assert len(explanation_calls(fake_processes)) == 1
    assert client.get(f"/pull-requests/{prs[working]['id']}").json()["explanation"]
    alerts = [
        alert
        for alert in client.get("/alerts").json()
        if alert["kind"] == "cron_error" and alert["pull_request"]
    ]
    assert len(alerts) == 1, alerts
    assert alerts[0]["pull_request"]["number"] == broken
    assert "Could not resolve to a PR" in alerts[0]["message"], alerts[0]


@pytest.mark.parametrize(
    ("report_path", "write_file", "stored"),
    [
        pytest.param(False, True, True, id="silent_run_found_at_the_asked_path"),
        pytest.param(False, False, False, id="silent_run_left_nothing"),
    ],
)
def test_explanation_path_falls_back_to_the_asked_file_only_when_it_exists(
    client, cron_settings, fake_processes, report_path, write_file, stored
):
    """A run that does not say where it wrote is looked for where it was told to write.

    The file is the point of the run, so losing it because the model went quiet would be
    the tracker's fault. But a pointer to nothing would put a link on the PR that 404s,
    so a quiet run that left no file stores nothing — and, since its head is still
    unexplained, the next due check tries again.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings, report_path=report_path)
    if not write_file:
        fake_processes.replies[-1].side_effect = None

    with freeze_time(START):
        explain(client)

    explanation = client.get(f"/pull-requests/{prs[number]['id']}").json()["explanation"]
    assert (explanation is not None) == stored, explanation
    [call] = explanation_calls(fake_processes)
    session = next(
        s for s in client.get("/sessions").json()
        if s["session_id"] == call.arg_after("--session-id")
    )
    assert session["status"] == "finished", session


def test_checkout_that_is_not_there_names_only_the_explain_step(
    client, cron_settings, fake_processes
):
    """The ``REPO_DIRS`` alert of an explain-diffs run names that run's step, not the pass's.

    An explain-diffs run never briefs or triages, so an alert saying it skipped them
    would send a human looking for a pass that never ran.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    mark(client, prs[number]["id"], 10)
    cron_settings.REPO_DIRS = {PR_REPO: "/nonexistent/checkout"}

    run = explain(client)

    messages = [
        alert["message"]
        for alert in client.get("/alerts").json()
        if alert["cron_run_id"] == run["id"]
    ]
    assert len(messages) == 1, messages
    assert "explain pull request diffs" in messages[0], messages
    assert "brief" not in messages[0] and "triage" not in messages[0], messages
    # Deferred, so the next minute's trigger does not repeat the same alert.
    assert client.post("/crons/explain-diffs/run").status_code == 204


def test_explain_diff_interval_is_set_cleared_validated_and_rechecks_at_once(
    client, cron_settings, fake_processes
):
    """``PUT /pull-requests/{id}/explain-diff`` is the switch, and a new setting counts now.

    A whole number of minutes turns it on and ``null`` turns it off; zero, a negative
    or a fraction is not an interval and is refused with 422, and a PR nobody has
    heard of is a 404. It is a setting rather than a change to the work, so no actor is
    asked for. Setting it forgets the last check, so a PR switched on — or whose
    interval was just shortened — is due on the very next tick, which the endpoint
    shows as 202 where it would otherwise have said 204.
    """
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    pull_request_id = prs[number]["id"]
    assert prs[number]["explain_diff_interval_minutes"] is None

    assert mark(client, pull_request_id, 15)["explain_diff_interval_minutes"] == 15
    assert client.get(f"/pull-requests/{pull_request_id}").json()[
        "explain_diff_interval_minutes"
    ] == 15

    for bad in (0, -3, 1.5, "soon"):
        response = client.put(
            f"/pull-requests/{pull_request_id}/explain-diff", json={"interval_minutes": bad}
        )
        assert response.status_code == 422, (bad, response.content)
    assert client.put(f"/pull-requests/{pull_request_id}/explain-diff", json={}).status_code == 422
    assert client.put(
        "/pull-requests/9999/explain-diff", json={"interval_minutes": 5}
    ).status_code == 404
    assert client.get(f"/pull-requests/{pull_request_id}").json()[
        "explain_diff_interval_minutes"
    ] == 15

    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)
    with freeze_time(START) as clock:
        explain(client)
        clock.tick(timedelta(minutes=1))
        assert client.post("/crons/explain-diffs/run").status_code == 204
        mark(client, pull_request_id, 15)
        assert client.post("/crons/explain-diffs/run").status_code == 202

    assert mark(client, pull_request_id, None)["explain_diff_interval_minutes"] is None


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
    number = explained_number()
    prs = import_pull_requests(client, cron_settings, fake_processes)
    unexplained = next(pr for n, pr in prs.items() if n != number)
    mark(client, prs[number]["id"], 10)
    serve_view(fake_processes, number)
    answer_explanations(fake_processes, cron_settings)

    with freeze_time(START):
        explain(client)

    # The listing nests the explanation and the session behind it, and stays one query.
    with django_assert_num_queries(1):
        listed = client.get("/pull-requests").json()
    assert sum(pr["explanation"] is not None for pr in listed) == 1, listed

    [call] = explanation_calls(fake_processes)
    path = asked_path(call, cron_settings)
    served = client.get(f"/pull-requests/{prs[number]['id']}/explanation")
    assert served.status_code == 200, served.content
    assert "text/html" in served["Content-Type"], served["Content-Type"]
    assert served.content.decode() == path.read_text()

    assert client.get(f"/pull-requests/{unexplained['id']}/explanation").status_code == 404
    assert client.get("/pull-requests/9999/explanation").status_code == 404
    path.unlink()
    assert client.get(f"/pull-requests/{prs[number]['id']}/explanation").status_code == 404
