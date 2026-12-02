import json
from pathlib import Path

import pytest
from freezegun import freeze_time

from tracker import models
from tracker.integrations import claude_runner
from tracker.services import diff_explanations
from tracker.tests import fakes
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    next_run_at,
    raise_ticket_for,
    switched_on,
    tick,
    ticked,
)
from tracker.tests.test_crons_explain_diffs import (
    EXPLAIN_SKILL,
    PR_REPO,
    answer_explanations,
    asked_path,
    explained_numbers,
    explanation_calls,
    is_explanation,
)
from tracker.tests.test_crons_prs import import_pull_requests, listed_pr, number_for

pytestmark = pytest.mark.django_db

NUMBER = 10264
"""The captured PR these tests list the commits of; no ticket has a schedule on it."""

START = "2026-12-01 21:58:00"
"""When the minute's tick takes the ranges asked for here: 4:58 PM Eastern, a time no
default schedule fires at, so a run it starts is the range's alone."""

BASE_REF = "b" * 40
"""What ``baseRefOid`` says: main's tip, which has moved on past the fork point."""

MERGE_BASE = "c0ffee" + "0" * 34
"""The commit the PR grew from, as the compare of main's tip with the head reports it."""


def oid(index: int) -> str:
    """A distinct, full-length, hex commit id for the ``index``-th commit of the branch."""
    return f"{index + 1:04x}" + "a" * 36


def serve_commits(fake_processes, count: int, *, number: int = NUMBER) -> list[str]:
    """Answer ``gh pr view --json commits,...`` with ``count`` commits, oldest first.

    Each commit is the captured PR's first commit renamed, the way ``gh`` prints one,
    and the compare endpoint answers ancestry from their order: a commit earlier on the
    branch is ``ahead`` of by a later one, the merge base is ahead of by every one, and
    ``diverged`` pairs can be named per test. Returns the oids, oldest first.
    """
    template = listed_pr(number)["commits"][0]
    oids = [oid(index) for index in range(count)]
    payload = {
        "baseRefOid": BASE_REF,
        "headRefOid": oids[-1],
        "commits": [
            {
                **template,
                "oid": sha,
                "messageHeadline": f"commit {index}",
                "committedDate": f"2026-09-{10 + index // 24:02d}T{index % 24:02d}:00:00Z",
            }
            for index, sha in enumerate(oids)
        ],
    }
    fake_processes.on(
        "gh", "pr", "view", str(number), "--json", "commits,baseRefOid,headRefOid",
        stdout=json.dumps(payload),
    )
    return oids


def serve_compare(fake_processes, oids: list[str], *, diverged=(), identical=()):
    """Answer ``gh api repos/.../compare/B...H`` from the branch's order.

    ``diverged`` and ``identical`` are pairs ``(base, head)`` that GitHub is to call
    that instead, standing for a force-push or an empty commit the order cannot show.
    """
    order = {MERGE_BASE: -1, **{sha: index for index, sha in enumerate(oids)}}

    def answer(call: fakes.Call) -> str:
        base, head = call.argv[2].rsplit("/", 1)[1].split("...")
        if base == BASE_REF:
            return json.dumps(
                {"status": "diverged", "ahead_by": len(oids), "behind_by": 3,
                 "merge_base_sha": MERGE_BASE}
            )
        if (base, head) in diverged:
            status = "diverged"
        elif (base, head) in identical or base == head:
            status = "identical"
        elif order[base] < order[head]:
            status = "ahead"
        else:
            status = "behind"
        return json.dumps(
            {"status": status, "ahead_by": 1, "behind_by": 0, "merge_base_sha": base}
        )

    fake_processes.replies.append(
        fakes.Reply(
            match=lambda argv: argv[0] == "gh" and argv[1] == "api" and "/compare/" in argv[2],
            stdout_for=answer,
        )
    )


@pytest.fixture
def pull_request(client, cron_settings, fake_processes) -> dict:
    """The imported PR; no schedule is on anywhere."""
    return import_pull_requests(client, cron_settings, fake_processes)[NUMBER]


def ask(client, pull_request_id: int, base: str, head: str):
    return client.post(
        f"/pull-requests/{pull_request_id}/commit-explanations",
        json={"base_sha": base, "head_sha": head},
    )


def test_commits_are_listed_newest_first_in_pages_each_measured_from_the_one_before(
    client, fake_processes, pull_request
):
    """The listing is the branch read backwards, cut into pages, each commit with its base.

    Each commit's base is the commit before it on the branch, so ``base..sha`` is that
    commit's own change and the compare link is that same range on GitHub. The oldest
    commit's base is the fork point — the merge base of main's tip and the head — and
    not ``baseRefOid``, which is main's tip and would compare as diverged. ``total`` and
    ``next_offset`` are what the UI pages with, and an oversized ``limit`` is capped.

    Both ``gh`` calls are reads: a ``pr view`` naming exactly the fields asked for, and
    a compare with no method or field flag that could make it a write.
    """
    oids = serve_commits(fake_processes, 25)
    serve_compare(fake_processes, oids)
    newest_first = list(reversed(oids))

    first = client.get(f"/pull-requests/{pull_request['id']}/commits")
    assert first.status_code == 200, first.content
    page = first.json()
    assert page["total"] == 25 and page["offset"] == 0 and page["next_offset"] == 20, page
    assert page["base_sha"] == MERGE_BASE, page
    assert [item["sha"] for item in page["items"]] == newest_first[:20]
    newest = page["items"][0]
    assert newest["short_sha"] == oids[-1][:7]
    assert newest["headline"] == "commit 24"
    assert newest["author"] == "Brendonk13"
    assert newest["base_sha"] == oids[-2]
    assert newest["compare_url"] == (
        f"https://github.com/{PR_REPO}/compare/{oids[-2]}...{oids[-1]}"
    )
    assert newest["explanation"] is None

    rest = client.get(
        f"/pull-requests/{pull_request['id']}/commits", query_params={"offset": 20}
    ).json()
    assert [item["sha"] for item in rest["items"]] == newest_first[20:]
    assert rest["next_offset"] is None, rest
    oldest = rest["items"][-1]
    assert oldest["sha"] == oids[0] and oldest["base_sha"] == MERGE_BASE, oldest

    capped = client.get(
        f"/pull-requests/{pull_request['id']}/commits", query_params={"limit": 5000}
    ).json()
    assert len(capped["items"]) == 25 and capped["next_offset"] is None

    views = [
        call.argv for call in fake_processes.calls_to("gh")
        if call.argv[1:4] == ["pr", "view", str(NUMBER)]
    ]
    assert views and all("commits,baseRefOid,headRefOid" in argv for argv in views), views
    compares = [
        call.argv for call in fake_processes.calls_to("gh") if call.argv[1] == "api"
        and "/compare/" in call.argv[2]
    ]
    assert compares[0][2] == f"repos/{PR_REPO}/compare/{BASE_REF}...{oids[-1]}"
    for argv in compares:
        assert not {"-X", "--method", "-f", "-F", "--input"} & set(argv), argv


def test_commits_endpoint_is_a_502_quoting_gh_when_github_cannot_answer(
    client, fake_processes, pull_request
):
    """``gh`` failing is GitHub's trouble, answered as a gateway error rather than a 500."""
    fake_processes.on(
        "gh", "pr", "view", str(NUMBER), "--json", "commits,baseRefOid,headRefOid",
        returncode=1, stderr="HTTP 401: Bad credentials",
    )
    response = client.get(f"/pull-requests/{pull_request['id']}/commits")
    assert response.status_code == 502, response.content
    assert "Bad credentials" in response.json()["detail"]
    assert client.get("/pull-requests/9999/commits").status_code == 404


@pytest.mark.parametrize(
    ("base", "head", "said"),
    [
        pytest.param(lambda o: o[0], lambda o: "d" * 40, "is not a commit", id="head_not_in_pr"),
        pytest.param(lambda o: "d" * 40, lambda o: o[2], "is not a commit", id="base_not_in_pr"),
        pytest.param(lambda o: BASE_REF, lambda o: o[2], "is not a commit", id="base_ref_tip"),
        pytest.param(lambda o: o[3], lambda o: o[1], "head comes before base", id="behind"),
        pytest.param(lambda o: o[1], lambda o: o[3], "different lines", id="diverged"),
        pytest.param(lambda o: o[2], lambda o: o[2], "same commit", id="same_commit"),
        pytest.param(lambda o: o[0], lambda o: o[1], "identical", id="identical"),
    ],
)
def test_a_range_that_cannot_be_explained_is_a_400_that_says_why_and_stores_nothing(
    client, fake_processes, pull_request, base, head, said
):
    """Only a range with base strictly before head on this PR can be explained.

    Head has to be one of the PR's commits and base one of them or the fork point —
    main's moving tip is neither. Ancestry is GitHub's word, not the list's order, so a
    pair the compare calls ``behind``, ``diverged`` or ``identical`` is refused with a
    message the UI shows as it is; nothing is stored, so nothing is ever run for it.
    """
    oids = serve_commits(fake_processes, 4)
    serve_compare(fake_processes, oids, diverged={(oids[1], oids[3])}, identical={(oids[0], oids[1])})

    response = ask(client, pull_request["id"], base(oids), head(oids))

    assert response.status_code == 400, response.content
    assert said in response.json()["detail"], response.json()
    if said != "is not a commit":
        assert "base is not an ancestor of head in this PR" in response.json()["detail"]
    assert models.CommitRangeExplanation.objects.count() == 0


def test_the_same_range_asked_for_twice_is_one_row_whatever_length_of_sha_names_it(
    client, fake_processes, pull_request
):
    """Short and full shas for the same commits land on one row, and a repeat is a 200.

    The row is created ``pending`` and shows up on the commit whose own range it is, in
    the PR's list of explanations, and as work due: the minute trigger that answers 204
    with nothing to do starts a run for it, although no ticket has a schedule on.
    """
    oids = serve_commits(fake_processes, 3)
    serve_compare(fake_processes, oids)

    with freeze_time(START):
        assert client.post("/crons/tick").status_code == 204

    created = ask(client, pull_request["id"], oids[0][:7], oids[1][:10].upper())
    assert created.status_code == 201, created.content
    row = created.json()
    assert row["base_sha"] == oids[0] and row["head_sha"] == oids[1], row
    assert row["status"] == "pending" and row["session"] is None, row

    again = ask(client, pull_request["id"], oids[0], oids[1])
    assert again.status_code == 200, again.content
    assert again.json()["id"] == row["id"]
    assert models.CommitRangeExplanation.objects.count() == 1

    items = client.get(f"/pull-requests/{pull_request['id']}/commits").json()["items"]
    by_sha = {item["sha"]: item for item in items}
    assert by_sha[oids[1]]["explanation"]["id"] == row["id"]
    assert by_sha[oids[2]]["explanation"] is None
    listed = client.get(f"/pull-requests/{pull_request['id']}/commit-explanations").json()
    assert [item["id"] for item in listed] == [row["id"]]

    # Not an explanation of the whole PR, and not the same range as one ending there.
    wider = ask(client, pull_request["id"], MERGE_BASE, oids[1])
    assert wider.status_code == 201, wider.content
    assert models.CommitRangeExplanation.objects.count() == 2

    with freeze_time(START):
        assert client.post("/crons/tick").status_code == 202


def test_asking_again_for_a_failed_range_puts_it_back_to_pending(
    client, fake_processes, pull_request
):
    """A failed range is retried by asking for it again: same row, pending, error cleared."""
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    models.CommitRangeExplanation.objects.filter(id=row["id"]).update(
        status=models.CommitRangeExplanationStatus.FAILED, error="exited 1: boom"
    )

    retried = ask(client, pull_request["id"], oids[0], oids[1])

    assert retried.status_code == 200, retried.content
    assert retried.json()["id"] == row["id"]
    assert retried.json()["status"] == "pending" and retried.json()["error"] == ""


def test_pending_range_is_explained_by_the_minute_run_in_its_checkout_with_the_explain_fence(
    client, cron_settings, fake_processes, pull_request
):
    """The minute's tick takes the range up although no schedule is on, and closes it.

    Asking was the request: a range needs no schedule on its ticket — this PR has no
    ticket at all — so the tick that has nothing else to do starts a run for it.

    The session is the same kind as a whole-PR explanation — same purpose, checkout,
    model and fence — but its prompt points at exactly ``git diff base..head`` after
    fetching the branch, and the file it is told to write names both short shas and the
    session. Afterwards the row is ``done`` with that file, it is served as a page, and
    the commit it belongs to shows it. The PR, which nobody asked to have explained
    whole, has no whole-PR one.
    """
    oids = serve_commits(fake_processes, 3)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    answer_explanations(fake_processes, cron_settings)
    assert not models.AutomationSchedule.objects.exists()

    run = ticked(client, START)

    assert run["status"] == "finished" and run["summary"] == "1 explanation", run
    [call] = explanation_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    assert call.cwd == cron_settings.REPO_DIRS[PR_REPO]
    prompt = call.arg_after("-p") or ""
    branch = listed_pr(NUMBER)["headRefName"]
    assert prompt.startswith(EXPLAIN_SKILL), prompt
    assert f"git fetch origin {branch}" in prompt, prompt
    assert f"git diff {oids[0]}..{oids[1]}" in prompt, prompt
    assert "ONLY" in prompt, prompt
    path = asked_path(call, cron_settings)
    assert path.name == (
        f"2026-12-01-explanation-{PR_REPO.replace('/', '-')}-pr{NUMBER}-"
        f"{oids[0][:7]}-{oids[1][:7]}-{session_id}.html"
    ), path.name
    assert set(call.values_after("--allowedTools")) == set(
        diff_explanations.EXPLAIN_ALLOWED_TOOLS
    )
    assert set(call.values_after("--disallowedTools")) == {
        *diff_explanations.EXPLAIN_DISALLOWED_TOOLS,
        *claude_runner.LINGERING_TOOLS,
    }
    assert str(path) in (call.arg_after("--append-system-prompt") or "")

    stored = models.CommitRangeExplanation.objects.get(id=row["id"])
    assert stored.status == models.CommitRangeExplanationStatus.DONE
    assert stored.html_path == str(path)
    assert stored.session.session_id == session_id
    session = next(s for s in client.get("/sessions").json() if s["session_id"] == session_id)
    assert session["purpose"] == "diff_explanation" and session["status"] == "finished"

    served = client.get(f"/pull-requests/{pull_request['id']}/commit-explanations/{row['id']}")
    assert served.status_code == 200, served.content
    assert "text/html" in served["Content-Type"]
    assert served.content.decode() == path.read_text()

    items = client.get(f"/pull-requests/{pull_request['id']}/commits").json()["items"]
    [item] = [item for item in items if item["sha"] == oids[1]]
    assert item["explanation"]["status"] == "done", item
    assert client.get(f"/pull-requests/{pull_request['id']}").json()["explanation"] is None

    # Done is done: nothing is due any more, and asking again is the same row.
    with freeze_time(START):
        assert client.post("/crons/tick").status_code == 204
    assert ask(client, pull_request["id"], oids[0], oids[1]).status_code == 200
    assert models.CommitRangeExplanation.objects.count() == 1


def test_a_range_run_that_dies_fails_the_row_alerts_and_can_be_retried(
    client, cron_settings, fake_processes, pull_request
):
    """A dead range run is reported like every dead managed run, and its row says why.

    The session reads ``failed``, one ``cron_error`` names the range and carries the
    session, and the row is ``failed`` with the run's own words — which is what the
    button shows beside "Retry". Retrying and running again explains it.
    """
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    fake_processes.replies.append(
        fakes.Reply(match=is_explanation, returncode=1, stderr="credit balance too low")
    )

    ticked(client, START)

    failed = models.CommitRangeExplanation.objects.get(id=row["id"])
    assert failed.status == models.CommitRangeExplanationStatus.FAILED
    assert "credit balance too low" in failed.error, failed.error
    [call] = explanation_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    alerts = [a for a in client.get("/alerts").json() if a["session"]]
    assert len(alerts) == 1, alerts
    assert alerts[0]["session"]["session_id"] == session_id
    assert alerts[0]["pull_request"]["number"] == NUMBER
    assert f"Explanation of commits {oids[0][:7]}..{oids[1][:7]}" in alerts[0]["message"]
    assert client.get(
        f"/pull-requests/{pull_request['id']}/commit-explanations/{row['id']}"
    ).status_code == 404

    fake_processes.replies.pop()
    answer_explanations(fake_processes, cron_settings)
    assert ask(client, pull_request["id"], oids[0], oids[1]).json()["status"] == "pending"
    ticked(client, START)
    assert models.CommitRangeExplanation.objects.get(id=row["id"]).status == "done"


def test_a_range_in_a_repo_with_no_checkout_is_failed_with_the_repo_dirs_alert(
    client, cron_settings, fake_processes, pull_request, tmp_path
):
    """No checkout, no session: the row fails naming ``REPO_DIRS``, so it does not spin."""
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cron_settings.REPO_DIRS = {"someone/else": str(elsewhere)}

    run = ticked(client, START)

    assert explanation_calls(fake_processes) == []
    failed = models.CommitRangeExplanation.objects.get(id=row["id"])
    assert failed.status == models.CommitRangeExplanationStatus.FAILED
    assert "REPO_DIRS" in failed.error, failed.error
    [alert] = [a for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alert["pull_request"]["number"] == NUMBER and "REPO_DIRS" in alert["message"]
    with freeze_time(START):
        assert client.post("/crons/tick").status_code == 204


def test_a_range_left_running_by_a_dead_run_is_failed_by_the_next_explaining_run(
    client, cron_settings, fake_processes, pull_request
):
    """Runs are single-flight, so a ``running`` range at the start of one has been orphaned.

    Left alone it would read "Explaining…" for ever and, being neither pending nor
    failed, could not even be retried; so the next run that explains anything fails it
    first, and then does its own work. Here that run is started by another range.
    """
    oids = serve_commits(fake_processes, 3)
    serve_compare(fake_processes, oids)
    orphan = ask(client, pull_request["id"], oids[0], oids[1]).json()
    models.CommitRangeExplanation.objects.filter(id=orphan["id"]).update(
        status=models.CommitRangeExplanationStatus.RUNNING
    )
    fresh = ask(client, pull_request["id"], oids[1], oids[2]).json()
    answer_explanations(fake_processes, cron_settings)

    ticked(client, START)

    orphaned = models.CommitRangeExplanation.objects.get(id=orphan["id"])
    assert orphaned.status == models.CommitRangeExplanationStatus.FAILED
    assert "stopped before it finished" in orphaned.error
    assert models.CommitRangeExplanation.objects.get(id=fresh["id"]).status == "done"
    [call] = explanation_calls(fake_processes)
    assert f"git diff {oids[1]}..{oids[2]}" in call.arg_after("-p")


def test_a_range_orphaned_by_a_dead_worker_is_failed_by_the_next_tick_with_nothing_else_due(
    client, cron_settings, fake_processes, pull_request
):
    """The orphan does not wait for unrelated work to fall due before it can be retried.

    The scheduled run explaining the range died with its worker; the next tick reaps
    that run. Asking for the range again returns the same ``running`` row, so the only
    way out is a run failing it. With no schedule on and no other range pending nothing
    else is due, so a range left ``running`` has to count as work the tick owes — or no
    run would ever come, and the row would read "Explaining…" for good.
    """
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    models.CommitRangeExplanation.objects.filter(id=row["id"]).update(
        status=models.CommitRangeExplanationStatus.RUNNING
    )
    assert ask(client, pull_request["id"], oids[0], oids[1]).json()["status"] == "running"

    tick(client, START)

    orphaned = models.CommitRangeExplanation.objects.get(id=row["id"])
    assert orphaned.status == models.CommitRangeExplanationStatus.FAILED


def test_ranges_people_asked_for_go_before_due_schedules_under_a_tight_allowance(
    client, cron_settings, fake_processes, pull_request
):
    """A range is a button somebody pressed and is watching; a schedule can wait a minute.

    A range on one PR is pending and a ticket's hourly explanation of another falls due
    at 5:00 PM, with one session allowed. The range gets it. The schedule is left due
    rather than given its turn, so the tick at 5:01 explains its PR and only then moves
    it on to 6:00.
    """
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    ticket_id = raise_ticket_for(client, "CON-2386")
    scheduled_number = number_for("CON-2386")
    relinked = client.patch(
        f"/pull-requests/{models.PullRequest.objects.get(number=scheduled_number).id}",
        json={"ticket_id": ticket_id, "actor_session_id": "human"},
    )
    assert relinked.status_code == 200, relinked.content
    switched_on(client, ticket_id, "explain_diff")
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    answer_explanations(fake_processes, cron_settings)

    ticked(client, FIRST_SLOT)

    [call] = explanation_calls(fake_processes)
    assert f"git diff {oids[0]}..{oids[1]}" in call.arg_after("-p"), call.arg_after("-p")
    assert models.CommitRangeExplanation.objects.get(id=row["id"]).status == "done"
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T22:00:00+00:00"

    ticked(client, "2026-12-01 22:01:03")

    calls = explanation_calls(fake_processes)
    assert len(calls) == 2, fake_processes.argvs_to("claude")
    assert explained_numbers(calls[1:]) == {scheduled_number}
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"


def test_a_tick_that_cannot_start_explanations_fails_its_ranges_and_settles_its_schedules(
    client, cron_settings, fake_processes, pull_request
):
    """With ``CLAUDE_BIN`` blank the explain step stands down once, and owes nothing after.

    A range is pending and a ticket's explanation is due, so the 5:00 tick starts a run;
    the step cannot start a session and says so in one alert. Left as they were, both
    would start the same empty run and the same alert every minute until the config is
    fixed. So the due schedule is given its turn, and the range — which has no next
    slot to wait for — is failed with a pointer to the run's alert; asking again once
    the config is fixed is the retry. The tick at 5:01 has nothing due.
    """
    cron_settings.CLAUDE_BIN = ""
    ticket_id = raise_ticket_for(client, "CON-9999")
    switched_on(client, ticket_id, "explain_diff")
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()

    run = ticked(client, FIRST_SLOT)

    alerts = [a["message"] for a in client.get("/alerts").json() if a["cron_run_id"] == run["id"]]
    assert alerts == ["Skipped explain pull request diffs: set CLAUDE_BIN."], alerts
    failed = models.CommitRangeExplanation.objects.get(id=row["id"])
    assert failed.status == models.CommitRangeExplanationStatus.FAILED
    assert failed.error == (
        f"The run could not start explanation sessions; see the alerts of cron run {run['id']}."
    )
    assert next_run_at(ticket_id, "explain_diff") == "2026-12-01T23:00:00+00:00"
    assert tick(client, "2026-12-01 22:01:03").status_code == 204
    assert fake_processes.calls_to("claude") == []


def test_commit_explanation_page_is_404_for_another_prs_range_and_for_a_missing_file(
    client, cron_settings, fake_processes, pull_request
):
    """The page is looked up under its own PR, and a row that outlived its file is a 404."""
    oids = serve_commits(fake_processes, 2)
    serve_compare(fake_processes, oids)
    row = ask(client, pull_request["id"], oids[0], oids[1]).json()
    url = f"/pull-requests/{pull_request['id']}/commit-explanations/{row['id']}"
    assert client.get(url).status_code == 404  # pending: nothing written yet

    answer_explanations(fake_processes, cron_settings)
    ticked(client, START)
    assert client.get(url).status_code == 200

    other = models.PullRequest.objects.exclude(id=pull_request["id"]).first()
    assert client.get(f"/pull-requests/{other.id}/commit-explanations/{row['id']}").status_code == 404
    Path(models.CommitRangeExplanation.objects.get(id=row["id"]).html_path).unlink()
    assert client.get(url).status_code == 404
