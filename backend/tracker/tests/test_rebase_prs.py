"""The nightly rebase: the global schedule, its endpoints, and what a run does.

Every process is faked at the ``processes`` boundary (S3): no real ``git``, ``gh`` or
``claude`` is ever started. ``git`` is answered per ref, so a test says what GitHub's
branch and main point at, and whether one contains the other; a session's reply can
move a branch, which is how "the session pushed" looks from outside.
"""

import json
import sys
from pathlib import Path

import pytest
from django.core.management import call_command
from freezegun import freeze_time

from tracker import models
from tracker.services import rebase_prs
from tracker.tests.fakes import claude_result

pytestmark = pytest.mark.django_db

REPO = "mosaic-avantos/avantos"
OTHER_REPO = "mosaic-avantos/infra"
MAIN = "a" * 40

# A Tuesday afternoon in Eastern time (UTC-5 in December): 4:57 PM EST.
NOW = "2026-12-01 21:57:00"
# 3:00 AM Eastern the next morning is 08:00 UTC.
SLOT = "2026-12-02T08:00:00+00:00"
NEXT_SLOT = "2026-12-03T08:00:00+00:00"


def listed_pr(number: int, *, draft: bool = False, base: str = "main") -> dict:
    """One item of ``gh pr list --json ...``, in the shape ``gh`` prints."""
    return {
        "number": number,
        "title": f"PR {number}",
        "url": f"https://github.com/{REPO}/pull/{number}",
        "body": "",
        "headRefName": branch(number),
        "headRefOid": head(number),
        "state": "OPEN",
        "author": {"login": "Brendonk13"},
        "commits": [],
        "isDraft": draft,
        "baseRefName": base,
    }


def branch(number: int) -> str:
    return f"brendonkeirle/con-{number}-work"


def head(number: int) -> str:
    return f"{number:040d}"


def rebased_head(number: int) -> str:
    return f"{number:039d}f"


def serve_prs(fake, *prs: dict, repo: str = REPO) -> None:
    fake.on("gh", "pr", "list", "--repo", repo, stdout=json.dumps(list(prs)))


def serve_git(fake, *numbers: int, up_to_date: tuple[int, ...] = ()) -> None:
    """Origin's main is ``MAIN``; each PR's branch is at ``head(n)``.

    Every branch is behind main unless it is named in ``up_to_date``.
    """
    fake.on("git", "merge-base", "--is-ancestor", returncode=1)
    fake.on("git", "rev-parse", "refs/remotes/origin/main", stdout=f"{MAIN}\n")
    for number in numbers:
        fake.on("git", "rev-parse", f"refs/remotes/origin/{branch(number)}", stdout=head(number))
    for number in up_to_date:
        fake.on("git", "merge-base", "--is-ancestor", MAIN, head(number), returncode=0)


def serve_sessions(fake, *, push: bool = True, outcome: str = "rebased", note: str = "") -> None:
    """Answer every ``claude`` as a session that rebased (and, if ``push``, pushed).

    A push is what makes the branch on GitHub move to a commit that contains main, so
    the fetch after the session sees it.
    """

    def session(call):
        prompt = call.arg_after("-p")
        number = int(prompt.split("#", 1)[1].split(" ", 1)[0])
        if push:
            fake.on(
                "git", "rev-parse", f"refs/remotes/origin/{branch(number)}",
                stdout=rebased_head(number),
            )
            fake.on(
                "git", "merge-base", "--is-ancestor", MAIN, rebased_head(number),
                returncode=0,
            )

    fake.on(
        "claude",
        side_effect=session,
        stdout=claude_result(
            {
                "outcome": outcome,
                "resolved_conflict_files": ["api/handler.go"],
                "note": note or "Resolved one conflict in api/handler.go.",
            }
        ),
    )


def run_rebase() -> models.CronRun:
    """One ``rebase_prs`` run, done in-process as its detached worker would do it."""
    call_command("run_cron", "--kind", "rebase_prs")
    return models.CronRun.objects.filter(kind="rebase_prs").order_by("-id").first()


def git_calls(fake, *words: str) -> list:
    return [call for call in fake.calls_to("git") if all(word in call.argv for word in words)]


# ---- what a run does -------------------------------------------------------------


def test_drafts_and_prs_on_another_base_are_skipped_without_touching_git(
    cron_settings, fake_processes
):
    """A draft is not ready for review; a stacked PR must never be rebased onto main."""
    serve_prs(fake_processes, listed_pr(1, draft=True), listed_pr(2, base="other-branch"))

    run = run_rebase()

    assert run.status == "finished", run.error
    assert run.summary == "0 rebased, 0 up to date, 2 skipped, 0 failed"
    assert fake_processes.calls_to("git") == []
    assert fake_processes.calls_to("claude") == []
    assert not models.Alert.objects.exists()


def test_a_branch_that_already_contains_main_starts_no_session(cron_settings, fake_processes):
    """The pre-check is ``git``'s, and costs nothing: no worktree, no session."""
    serve_prs(fake_processes, listed_pr(7))
    serve_git(fake_processes, 7, up_to_date=(7,))

    run = run_rebase()

    assert run.summary == "0 rebased, 1 up to date, 0 skipped, 0 failed"
    [fetch] = git_calls(fake_processes, "fetch")
    repo_dir = cron_settings.REPO_DIRS[REPO]
    assert fetch.argv == [
        "git", "-C", repo_dir, "fetch", "origin",
        "+refs/heads/main:refs/remotes/origin/main",
        f"+refs/heads/{branch(7)}:refs/remotes/origin/{branch(7)}",
    ]
    assert fetch.timeout is not None
    assert git_calls(fake_processes, "worktree") == []
    assert fake_processes.calls_to("claude") == []


def test_each_pr_behind_main_gets_one_session_in_its_own_worktree_one_at_a_time(
    cron_settings, fake_processes
):
    """Strictly sequential: one PR's worktree is gone before the next one's is made.

    The session runs in a detached worktree under ``CRON_WORK_DIR``, is told the PR,
    the branch and the commit it was fetched at, and may push only with the exact
    lease-pinned command; the dangerous forms of push and rebase are denied.
    """
    serve_prs(fake_processes, listed_pr(11), listed_pr(12))
    serve_git(fake_processes, 11, 12)
    serve_sessions(fake_processes)

    run = run_rebase()

    assert run.summary == "2 rebased, 0 up to date, 0 skipped, 0 failed", run.summary
    assert not models.Alert.objects.exists()

    worktree_11 = str(Path(cron_settings.CRON_WORK_DIR) / "rebase" / "mosaic-avantos__avantos-11")
    worktree_12 = str(Path(cron_settings.CRON_WORK_DIR) / "rebase" / "mosaic-avantos__avantos-12")
    order = []
    for call in fake_processes.calls:
        if call.program == "claude":
            order.append(("claude", call.cwd))
        elif "worktree" in call.argv:
            order.append((call.argv[4], call.argv[-1] if call.argv[4] == "remove" else call.argv[-2]))
    assert order == [
        ("remove", worktree_11),  # a crash may have left one behind
        ("add", worktree_11),
        ("claude", worktree_11),
        ("remove", worktree_11),
        ("remove", worktree_12),
        ("add", worktree_12),
        ("claude", worktree_12),
        ("remove", worktree_12),
    ], order
    [add_11, _add_12] = git_calls(fake_processes, "worktree", "add")
    assert add_11.argv[-4:] == ["--force", "--detach", worktree_11, head(11)]

    first = fake_processes.calls_to("claude")[0]
    prompt = first.arg_after("-p")
    push = (
        f"git push --force-with-lease=refs/heads/{branch(11)}:{head(11)} origin "
        f"HEAD:refs/heads/{branch(11)}"
    )
    for needle in (f"https://github.com/{REPO}/pull/11", branch(11), head(11), push,
                   "git rebase origin/main", "--no-verify", "never give up"):
        assert needle in prompt, needle
    assert first.arg_after("--model") == "opus"
    allowed = first.values_after("--allowedTools")
    assert f"Bash({push})" in allowed
    assert "Bash(git push --force-with-lease:*)" not in allowed
    denied = first.values_after("--disallowedTools")
    for rule in ("Bash(git push --force :*)", "Bash(git push -f:*)",
                 "Bash(git push --no-verify:*)", "Bash(git rebase --abort:*)",
                 "Bash(git reset:*)", "Bash(gh pr merge:*)", "Bash(gh pr close:*)",
                 "Bash(gh pr comment:*)"):
        assert rule in denied, rule
    assert first.env["GIT_EDITOR"] == "true"
    assert first.env["GOMAXPROCS"] == "2"

    sessions = list(models.Session.objects.order_by("created_at"))
    assert [s.purpose for s in sessions] == ["pr_rebase", "pr_rebase"]
    assert {s.cron_run_id for s in sessions} == {run.id}
    assert [s.directory for s in sessions] == [worktree_11, worktree_12]
    assert all(s.status == "finished" for s in sessions)


def test_more_prs_than_the_session_allowance_all_get_their_session(
    cron_settings, fake_processes
):
    """``CRON_MAX_SESSIONS_PER_RUN`` does not apply to the nightly sweep."""
    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    serve_prs(fake_processes, listed_pr(21), listed_pr(22), listed_pr(23))
    serve_git(fake_processes, 21, 22, 23)
    serve_sessions(fake_processes)

    run = run_rebase()

    assert run.summary == "3 rebased, 0 up to date, 0 skipped, 0 failed"
    assert len(fake_processes.calls_to("claude")) == 3


def test_a_branch_that_still_lacks_main_after_the_session_raises_an_alert(
    cron_settings, fake_processes
):
    """Verify, don't trust: the session's "rebased" counts for nothing if GitHub disagrees.

    The alert is linked to the PR row (and its ticket) and quotes the session's note,
    and the next PR still gets its turn.
    """
    pull_request = models.PullRequest.objects.create(
        repo=REPO, number=31, url="u", title="t", state="open", branch=branch(31)
    )
    serve_prs(fake_processes, listed_pr(31), listed_pr(32))
    serve_git(fake_processes, 31, 32, up_to_date=(32,))
    serve_sessions(fake_processes, push=False, note="Pushed, I think.")

    run = run_rebase()

    assert run.summary == "0 rebased, 1 up to date, 0 skipped, 1 failed", run.summary
    [alert] = models.Alert.objects.all()
    assert alert.kind == "pr_rebase_failed"
    assert alert.pull_request_id == pull_request.id
    assert alert.cron_run_id == run.id
    assert alert.session is not None
    assert alert.message.startswith(f"Could not rebase PR #31 in {REPO} onto main:")
    assert "does not contain main" in alert.message
    assert "Pushed, I think." in alert.message


def test_a_session_that_gives_up_is_quoted_in_the_alert(cron_settings, fake_processes):
    serve_prs(fake_processes, listed_pr(41))
    serve_git(fake_processes, 41)
    serve_sessions(
        fake_processes, push=False, outcome="failed", note="The push hook failed on lint."
    )

    run = run_rebase()

    assert run.summary == "0 rebased, 0 up to date, 0 skipped, 1 failed"
    [alert] = models.Alert.objects.all()
    assert alert.kind == "pr_rebase_failed"
    assert alert.message.endswith("The push hook failed on lint.")
    assert alert.pull_request is None  # no row for this PR: the alert still says which


def test_a_session_that_times_out_is_failed_and_its_worktree_still_removed(
    cron_settings, fake_processes
):
    serve_prs(fake_processes, listed_pr(51))
    serve_git(fake_processes, 51)
    fake_processes.on("claude", timeout=True)

    run = run_rebase()

    assert run.summary == "0 rebased, 0 up to date, 0 skipped, 1 failed"
    [alert] = models.Alert.objects.all()
    assert "timed out" in alert.message
    assert models.Session.objects.get().status == "failed"
    assert git_calls(fake_processes, "worktree", "remove")[-1].argv[-1].endswith("avantos-51")


def test_a_repo_with_no_checkout_is_alerted_and_the_others_still_rebased(
    cron_settings, fake_processes
):
    cron_settings.GITHUB_REPOS = [OTHER_REPO, REPO]
    serve_prs(fake_processes, listed_pr(61))
    serve_git(fake_processes, 61, up_to_date=(61,))

    run = run_rebase()

    assert run.summary == "0 rebased, 1 up to date, 0 skipped, 0 failed"
    [alert] = models.Alert.objects.all()
    assert alert.kind == "cron_error"
    assert alert.message == (
        f"Could not rebase the pull requests in {OTHER_REPO}: REPO_DIRS has no checkout "
        f"for {OTHER_REPO}."
    )
    assert [c for c in fake_processes.calls_to("gh") if OTHER_REPO in c.argv] == []


def test_a_checkout_that_is_not_a_directory_stops_the_step(cron_settings, fake_processes):
    """Unusable ``REPO_DIRS`` is bad config, alerted like for every other session step."""
    cron_settings.REPO_DIRS = {REPO: "/nonexistent/checkout"}

    run = run_rebase()

    assert run.summary == ""
    [alert] = models.Alert.objects.all()
    assert alert.message.startswith("Skipped rebase pull requests: REPO_DIRS names")
    assert fake_processes.calls == []


def test_a_blank_setting_skips_the_step(cron_settings, fake_processes):
    cron_settings.GITHUB_USER = ""

    run_rebase()

    [alert] = models.Alert.objects.all()
    assert alert.message == "Skipped rebase pull requests: set GITHUB_USER."


# ---- the schedule and its endpoints ------------------------------------------------


def patch(client, **body):
    return client.patch("/automations/rebase_prs", json=body)


def turned_on(client, at: str = NOW) -> dict:
    with freeze_time(at):
        response = patch(client, enabled=True)
    assert response.status_code == 200, response.content
    return response.json()


def test_the_list_describes_the_rebase_off_at_three_in_the_morning(client):
    [automation] = client.get("/automations").json()

    assert automation == {
        "automation": "rebase_prs",
        "label": "Rebase open PRs onto main",
        "description": automation["description"],
        "enabled": False,
        "cron": "0 3 * * *",
        "next_runs": [],
        "last_run": None,
        "running": False,
    }
    assert automation["description"].endswith(".")
    assert not models.GlobalAutomationSchedule.objects.exists()


def test_turning_it_on_waits_for_the_next_slot_in_eastern_time(client):
    automation = turned_on(client)

    assert automation["enabled"] is True
    assert automation["next_runs"] == [
        "2026-12-02T08:00:00Z", "2026-12-03T08:00:00Z", "2026-12-04T08:00:00Z"
    ]
    row = models.GlobalAutomationSchedule.objects.get()
    assert row.next_run_at.isoformat() == SLOT


def test_changing_the_expression_moves_the_slot_and_off_clears_it(client):
    turned_on(client)
    with freeze_time(NOW):
        moved = patch(client, cron="30  4 * * 1-5")
    assert moved.status_code == 200, moved.content
    assert moved.json()["cron"] == "30 4 * * 1-5"
    assert models.GlobalAutomationSchedule.objects.get().next_run_at.isoformat() == (
        "2026-12-02T09:30:00+00:00"
    )

    off = patch(client, enabled=False).json()

    assert off["enabled"] is False and off["next_runs"] == []
    assert off["cron"] == "30 4 * * 1-5"
    assert models.GlobalAutomationSchedule.objects.get().next_run_at is None


@pytest.mark.parametrize(
    "body", [{"cron": "61 * * * *"}, {"cron": "* * * *"}, {"enabled": None}, {"cron": None}]
)
def test_an_expression_that_cannot_be_scheduled_or_a_null_is_refused(client, body):
    response = patch(client, **body)

    assert response.status_code == 422, response.content
    assert not models.GlobalAutomationSchedule.objects.exists()


def test_an_unknown_automation_is_refused(client):
    assert client.patch("/automations/nope", json={"enabled": True}).status_code == 422
    assert client.post("/automations/nope/run").status_code == 422


def test_run_starts_a_rebase_run_even_when_off_and_a_second_press_joins_it(
    client, cron_settings, fake_processes
):
    started = client.post("/automations/rebase_prs/run")

    assert started.status_code == 202, started.content
    assert started.json()["kind"] == "rebase_prs"
    assert started.json()["status"] == "running"
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert [c.argv for c in fake_processes.popen_calls] == [
        [sys.executable, manage_py, "run_cron", str(started.json()["id"])]
    ]

    joined = client.post("/automations/rebase_prs/run")

    assert joined.status_code == 200, joined.content
    assert joined.json()["id"] == started.json()["id"]
    assert len(fake_processes.popen_calls) == 1
    [automation] = client.get("/automations").json()
    assert automation["running"] is True
    assert automation["last_run"]["id"] == started.json()["id"]
    assert automation["enabled"] is False


def test_the_tick_starts_the_rebase_when_its_slot_comes(client, cron_settings, fake_processes):
    turned_on(client)

    with freeze_time("2026-12-02 08:00:30"):
        response = client.post("/crons/tick")

    assert response.status_code == 202, response.content
    assert response.json()["kind"] == "rebase_prs"
    assert models.GlobalAutomationSchedule.objects.get().next_run_at.isoformat() == NEXT_SLOT
    with freeze_time("2026-12-02 08:01:30"):
        assert client.post("/crons/tick").status_code == 204
    assert len(fake_processes.popen_calls) == 1


def test_a_tick_within_the_grace_window_still_runs_the_missed_slot(
    client, cron_settings, fake_processes
):
    turned_on(client)

    with freeze_time("2026-12-02 09:59:00"):  # 4:59 AM: an hour and 59 minutes late
        response = client.post("/crons/tick")

    assert response.status_code == 202, response.content
    assert response.json()["kind"] == "rebase_prs"


def test_a_slot_missed_by_more_than_the_grace_window_is_not_run(
    client, cron_settings, fake_processes
):
    """The laptop slept through 3 AM: rebasing at 9 AM would push under a working person."""
    turned_on(client)

    with freeze_time("2026-12-02 14:00:00"):  # 9:00 AM Eastern
        response = client.post("/crons/tick")

    assert response.status_code == 204, response.content
    assert not models.CronRun.objects.exists()
    assert fake_processes.popen_calls == []
    assert models.GlobalAutomationSchedule.objects.get().next_run_at.isoformat() == NEXT_SLOT


def test_a_tick_with_both_due_starts_both_and_answers_with_the_scheduled_run(
    client, cron_settings, fake_processes
):
    turned_on(client)
    created = client.post("/tickets", json={"title": "t", "actor_session_id": "human"})
    ticket_id = created.json()["id"]
    with freeze_time(NOW):
        client.patch(
            f"/tickets/{ticket_id}/automations",
            json={"pr_triage": {"enabled": True}, "actor_session_id": "human"},
        )

    with freeze_time("2026-12-02 08:00:30"):
        response = client.post("/crons/tick")

    assert response.status_code == 202, response.content
    assert response.json()["kind"] == "scheduled"
    assert sorted(run.kind for run in models.CronRun.objects.all()) == [
        "rebase_prs", "scheduled"
    ]
    assert len(fake_processes.popen_calls) == 2


def test_a_rebase_run_that_stands_down_gives_a_due_schedule_its_turn(
    client, cron_settings, fake_processes
):
    """Started by hand after the slot came but before a tick took it: not run twice."""
    turned_on(client)
    cron_settings.GITHUB_USER = ""

    with freeze_time("2026-12-02 08:00:10"):
        run_rebase()

    assert models.GlobalAutomationSchedule.objects.get().next_run_at.isoformat() == NEXT_SLOT


def test_the_summary_counts_every_outcome():
    tally = rebase_prs.RebaseTally()
    for outcome in (rebase_prs.REBASED, rebase_prs.REBASED, rebase_prs.UP_TO_DATE,
                    rebase_prs.SKIPPED, rebase_prs.FAILED):
        tally.count(outcome)

    assert tally.summary == "2 rebased, 1 up to date, 1 skipped, 1 failed"


def test_one_rebase_run_at_a_time_is_held_by_the_database(client, cron_settings, fake_processes):
    """``one_running_cron_run_per_kind`` covers the new kind, beside a scheduled run."""
    from django.db import IntegrityError, transaction

    from tracker.services import crons

    assert client.post("/automations/rebase_prs/run").status_code == 202
    crons.start_run(models.CronRunTrigger.COMMAND, kind=models.CronRunKind.SCHEDULED)

    with pytest.raises(IntegrityError), transaction.atomic():
        crons.start_run(models.CronRunTrigger.COMMAND, kind=models.CronRunKind.REBASE_PRS)
