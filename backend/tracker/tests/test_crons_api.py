import re
import sys

import httpx
import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction

from tracker import models
from tracker.services import crons
from tracker.tests import fakes
from tracker.tests.conftest import run_cron

pytestmark = pytest.mark.django_db


def test_post_crons_run_starts_a_run_and_launches_a_detached_worker(
    client, cron_settings, fake_processes
):
    """The web request records the run; a detached worker does the work (§4 C5.1).

    ``runserver`` autoreloads, so a run done inside the Django process would be killed
    half-finished the next time a file is saved. The endpoint therefore answers 202
    with a run that is already ``running``, and the only thing it starts is one
    process at the ``popen`` boundary (S3): this project's ``manage.py run_cron <id>``
    under the interpreter now serving the request, in its own session so it outlives
    the reload. ``GET /crons/summary`` is how the frontend sees that a run is in
    flight.
    """
    response = client.post("/crons/run")

    assert response.status_code == 202, response.content
    run = response.json()
    assert run["status"] == "running"
    assert run["trigger"] == "api"

    assert len(fake_processes.popen_calls) == 1, fake_processes.popen_calls
    worker = fake_processes.popen_calls[0]
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert worker.argv == [sys.executable, manage_py, "run_cron", str(run["id"])]
    assert worker.kwargs.get("start_new_session") is True

    assert client.get("/crons/summary").json()["running"] is True


def test_second_post_while_running_returns_the_same_run_with_200_and_launches_nothing(
    client, cron_settings, fake_processes
):
    """One cron run at a time; a second POST joins it rather than failing (§4 C5.2).

    Two triggers can fire at once — a system cron line and the frontend button — and a
    second run would import the same tickets and spawn the same sessions twice. A
    caller that arrives while one is in flight is not doing anything wrong, so it is
    told 200 with the run already going (202 is reserved for "I started one"), and
    nothing new appears at the ``popen`` boundary (S3).
    """
    first = client.post("/crons/run")
    assert first.status_code == 202, first.content

    second = client.post("/crons/run")

    assert second.status_code == 200, second.content
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["status"] == "running"

    assert len(fake_processes.popen_calls) == 1, fake_processes.popen_calls
    assert len(client.get("/crons/runs").json()) == 1


def test_run_whose_worker_process_is_gone_is_marked_failed_and_a_new_run_can_start(
    client, cron_settings, fake_processes
):
    """A worker can die without ever closing its run (§4 C5.3).

    The machine reboots, the process is killed, the laptop lid closes mid-run: nothing
    gets the chance to write ``finished`` or ``failed``, so the row stays ``running``
    for ever and single flight (C5.2) then refuses every later trigger — crons are dead
    until someone edits the database. So the next POST asks the one question that can be
    answered from outside the worker, at the ``pid_alive`` boundary (S3): is the process
    that was going to do this run still there? When it is not, that run is closed as
    ``failed``, an operator-visible ``cron_error`` says which run was abandoned, and the
    caller gets the fresh run it asked for — 202, a new id, its own worker.
    """
    abandoned = client.post("/crons/run")
    assert abandoned.status_code == 202, abandoned.content
    assert abandoned.json()["pid"] == fake_processes.popen_calls[0].pid

    fake_processes.alive = lambda pid: False

    started = client.post("/crons/run")

    assert started.status_code == 202, started.content
    assert started.json()["status"] == "running"
    assert started.json()["id"] != abandoned.json()["id"]

    runs = {run["id"]: run for run in client.get("/crons/runs").json()}
    assert runs[abandoned.json()["id"]]["status"] == "failed", runs
    assert runs[started.json()["id"]]["status"] == "running", runs

    alerts = [
        alert
        for alert in client.get("/alerts").json()
        if alert["kind"] == "cron_error"
        and alert["cron_run_id"] == abandoned.json()["id"]
    ]
    assert len(alerts) == 1, client.get("/alerts").json()


def test_run_cron_command_with_an_existing_id_executes_that_run(
    client, cron_settings, fake_processes, linear_transport
):
    """The worker finishes the run the endpoint already recorded (§4 C5.4, §5).

    ``POST /crons/run`` and the worker are two halves of one pass: the request records
    the row and answers 202 with its id (C5.1), and the detached ``manage.py run_cron
    <id>`` is handed that id precisely so it does *that* run. A worker that started a
    run of its own instead would leave the recorded row ``running`` for ever — single
    flight (C5.2) would then refuse every later trigger until the stale reaper (C5.3)
    killed it — and the frontend, which follows the id it was given, would watch a run
    that nobody was doing. So afterwards there is still exactly one run, the one the
    API handed out, and it is ``finished``.

    The command's other mode (``--new``) is what every other lane uses; here the id is
    the whole point, so the run is given real work to report: the Linear pages import
    tickets and the ``gh pr list`` capture imports pull requests, and ``claude`` is
    answered harmlessly because briefs are C2's subject, not this one. ``summary`` is
    the one line the header shows for the last run, so it has to say what the pass did
    — how many tickets and how many pull requests it dealt with — and the counts are
    read back from the API rather than written down here.
    """
    linear_transport.serve("linear/assigned_page1.json", "linear/assigned_page2.json")
    fake_processes.on("claude", stdout=fakes.claude_result(result="brief skipped"))
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")

    response = client.post("/crons/run")
    assert response.status_code == 202, response.content
    run_id = response.json()["id"]

    call_command("run_cron", str(run_id))

    runs = client.get("/crons/runs").json()
    assert [run["id"] for run in runs] == [run_id], runs
    run = runs[0]
    assert run["status"] == "finished", run
    assert run["trigger"] == "api", run
    assert run["finished_at"] is not None, run

    tickets = len(client.get("/tickets").json())
    pull_requests = len(client.get("/pull-requests").json())
    assert tickets and pull_requests, (tickets, pull_requests)
    assert re.search(rf"\b{tickets}\b[^.]*\btickets?\b", run["summary"], re.IGNORECASE), run
    assert re.search(
        rf"\b{pull_requests}\b[^.]*\b(pull requests?|PRs?)\b", run["summary"], re.IGNORECASE
    ), run


def unreachable_linear(cron_settings, linear_transport) -> None:
    """The Linear host cannot be reached at all: every request raises."""
    linear_transport.fail(httpx.ConnectError("connection refused"))


def missing_repo_checkout(cron_settings, linear_transport) -> None:
    """Linear works, so tickets arrive, but the configured checkout is not there."""
    linear_transport.serve("linear/assigned_page1.json")
    cron_settings.REPO_DIRS = {"mosaic-avantos/avantos": "/nonexistent/checkout"}


@pytest.mark.parametrize(
    ("break_a_step", "expected_in_message"),
    [
        pytest.param(unreachable_linear, "connection refused", id="linear_unreachable"),
        pytest.param(missing_repo_checkout, "REPO_DIRS", id="repo_dir_missing"),
    ],
)
def test_unexpected_problem_in_a_step_is_isolated_to_that_step_and_alerted(
    client, cron_settings, fake_processes, linear_transport, break_a_step, expected_in_message
):
    """One bad step must not cost the whole pass (§2, §4 C5.5).

    A cron pass is several independent steps, and the things that break them are not
    the tidy failures the code was written around: the network is down, or a path in
    the environment points at nothing. Neither is a reason to lose the steps that
    would have worked, and neither may escape as a traceback into a detached worker
    where nobody reads it — so in both cases the run still reaches ``finished`` and
    the reason lands on the alerts page, which is the only place a human looks.

    The two cases are the two shapes that failure takes. An unreachable Linear is a
    surprise from outside our code, and the alert has to carry what actually went
    wrong rather than a generic "step failed", or the operator cannot tell a dead
    network from a bad API key. A ``REPO_DIRS`` entry naming a directory that does
    not exist is unusable configuration (§2): the alert names the variable to fix,
    and the cron never quietly guesses another directory to run a session in.
    """
    break_a_step(cron_settings, linear_transport)
    fake_processes.on("claude", stdout=fakes.claude_result(result="no brief"))

    run = run_cron(client)

    assert run["status"] == "finished", run

    alerts = client.get("/alerts").json()
    matching = [
        alert
        for alert in alerts
        if alert["kind"] == "cron_error" and expected_in_message in alert["message"]
    ]
    assert len(matching) == 1, alerts


def import_and_mark_a_pull_request(client, cron_settings, fake_processes) -> dict:
    """Import the captured PRs with a GitHub-only pass, and mark one to be explained.

    Linear is left unconfigured so the pass has nothing to brief, and the comment feeds
    are silent so nothing is triaged; the pass itself runs in-process and is finished
    by the time this returns, so it is not what any later single-flight check sees.
    """
    cron_settings.LINEAR_API_KEY = ""
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    run_cron(client)
    pull_request = client.get("/pull-requests").json()[0]
    marked = client.put(
        f"/pull-requests/{pull_request['id']}/explain-diff", json={"interval_minutes": 10}
    )
    assert marked.status_code == 200, marked.content
    return marked.json()


def test_explain_diffs_trigger_answers_204_and_records_nothing_when_no_pr_is_due(
    client, cron_settings, fake_processes
):
    """A minute cron that found nothing to do leaves no trace (explain-diffs).

    ``POST /crons/explain-diffs/run`` is meant to be hit every minute, so a row per
    minute that says "nothing was due" would bury the runs that did something. With no
    PR marked, nothing is due: the answer is 204 with no body, no run is recorded, and
    no worker is started.
    """
    cron_settings.LINEAR_API_KEY = ""
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")
    run_cron(client)
    runs_before = client.get("/crons/runs").json()

    response = client.post("/crons/explain-diffs/run")

    assert response.status_code == 204, response.content
    assert response.content == b""
    assert client.get("/crons/runs").json() == runs_before
    assert fake_processes.popen_calls == []


def test_explain_diffs_trigger_starts_one_worker_when_a_pr_is_due_and_joins_it_after(
    client, cron_settings, fake_processes
):
    """A due PR is a run, and the run behaves like a pass's: 202, then 200 to join it.

    The worker is the same ``manage.py run_cron <id>`` a pass is given — the run row
    already says which kind it is, so the worker needs nothing more than the id.
    """
    import_and_mark_a_pull_request(client, cron_settings, fake_processes)

    started = client.post("/crons/explain-diffs/run")

    assert started.status_code == 202, started.content
    run = started.json()
    assert run["kind"] == "explain_diffs", run
    assert run["status"] == "running", run
    assert run["trigger"] == "api", run
    assert len(fake_processes.popen_calls) == 1, fake_processes.popen_calls
    worker = fake_processes.popen_calls[0]
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert worker.argv == [sys.executable, manage_py, "run_cron", str(run["id"])]

    joined = client.post("/crons/explain-diffs/run")

    assert joined.status_code == 200, joined.content
    assert joined.json()["id"] == run["id"]
    assert len(fake_processes.popen_calls) == 1, fake_processes.popen_calls


def test_a_pass_and_an_explain_diffs_run_can_be_in_flight_together_but_not_two_of_either(
    client, cron_settings, fake_processes
):
    """Single flight is per kind.

    The two kinds are different jobs on different clocks, so a pass in flight is no
    reason for the minute's explain-diffs check to wait, nor the other way round: both
    triggers answer 202 and start their own worker. A second trigger of either kind
    joins its own run with 200. The header's summary stays about passes, so a minute
    cron in flight never makes the header claim a pass is running.

    The endpoints check before they insert; the database is the last word, and it
    refuses a second running row of the same kind while accepting one of the other.
    """
    import_and_mark_a_pull_request(client, cron_settings, fake_processes)

    explain = client.post("/crons/explain-diffs/run")
    assert explain.status_code == 202, explain.content
    summary = client.get("/crons/summary").json()
    assert summary["running"] is False, summary
    assert summary["last_run"]["kind"] == "pass", summary

    sweep = client.post("/crons/run")
    assert sweep.status_code == 202, sweep.content
    assert sweep.json()["kind"] == "pass"
    assert len(fake_processes.popen_calls) == 2, fake_processes.popen_calls
    summary = client.get("/crons/summary").json()
    assert summary["running"] is True and summary["last_run"]["id"] == sweep.json()["id"]

    assert client.post("/crons/run").json()["id"] == sweep.json()["id"]
    assert client.post("/crons/explain-diffs/run").json()["id"] == explain.json()["id"]
    assert len(fake_processes.popen_calls) == 2, fake_processes.popen_calls

    running = [run for run in client.get("/crons/runs").json() if run["status"] == "running"]
    assert sorted(run["kind"] for run in running) == ["explain_diffs", "pass"], running

    for kind in (models.CronRunKind.PASS, models.CronRunKind.EXPLAIN_DIFFS):
        with pytest.raises(IntegrityError), transaction.atomic():
            crons.start_run(models.CronRunTrigger.COMMAND, kind=kind)
