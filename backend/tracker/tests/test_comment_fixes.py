"""Comment fixes: a session that fixes the review comments a person picked, and replies.

Each test presses ``POST /tickets/{id}/comment-fixes`` and, where the run gets that far,
does it in-process the way its detached worker would. The session may commit and push
in a person's checkout and speak on GitHub in their name, so every refusal is pinned
down by its sentence, and where it runs and which tools it is denied are asserted from
the argv the real ``claude`` would have seen. ``git`` and ``gh`` are the fake
processes; nothing real is started.
"""

import json
import re
from pathlib import Path

import pytest
from django.core.management import call_command

from tracker import models
from tracker.services import comment_fixes
from tracker.tests import fakes
from tracker.tests.test_automation_schedules import create_ticket
from tracker.tests.test_comment_triage import make_comment, make_pr

pytestmark = pytest.mark.django_db

ME = "Brendonk13"
BRANCH = "brendon/con-10172"
NO_DIRECTORY = (
    "Set this ticket's working directory first: fixing review comments commits and "
    "pushes from it."
)


@pytest.fixture
def worktree(tmp_path):
    path = tmp_path / "3_fix"
    path.mkdir()
    return path


@pytest.fixture
def on_branch(fake_processes):
    """The ticket's checkout is on the PR's branch, as ``git`` reports it."""

    def answer(branch: str = BRANCH, **reply):
        fake_processes.on(
            "git", "rev-parse", "--abbrev-ref", "HEAD", stdout=f"{branch}\n", **reply
        )

    answer()
    return answer


@pytest.fixture
def setup(client, cron_settings, worktree):
    """A ticket working in ``worktree``, its open PR, and two reviewer comments on it."""
    ticket_id = create_ticket(client, title="Nil pointer")
    models.Ticket.objects.filter(id=ticket_id).update(working_directory=str(worktree))
    pull_request = make_pr(ticket_id, branch=BRANCH)
    first = make_comment(
        pull_request, 1001, diff_hunk="@@ -1,2 +1,3 @@\n x := 1\n+y := x.z"
    )
    second = make_comment(
        pull_request, 1002, kind="issue_comment", body="Please add a test.\nThanks"
    )
    return ticket_id, pull_request, first, second


def press(client, ticket_id: int, comment_ids, model: str = "sonnet"):
    return client.post(
        f"/tickets/{ticket_id}/comment-fixes",
        json={"comment_ids": comment_ids, "model": model},
    )


def refused(
    client, fake_processes, ticket_id, comment_ids, detail, model="sonnet", status=400
):
    response = press(client, ticket_id, comment_ids, model)
    assert response.status_code == status, response.content
    assert response.json() == {"detail": detail}
    assert fake_processes.popen_calls == []
    return response


def fix_runs() -> list[models.CronRun]:
    return list(models.CronRun.objects.filter(automation="fix_comments"))


def started(client, ticket_id: int, comment_ids, model: str = "sonnet") -> dict:
    response = press(client, ticket_id, comment_ids, model)
    assert response.status_code == 202, response.content
    return response.json()


def card(body: dict, comment_id: int) -> dict:
    return next(
        c for pr in body["pull_requests"] for c in pr["comments"] if c["id"] == comment_id
    )


def run_worker(run: models.CronRun) -> None:
    call_command("run_cron", str(run.id))


# ---- refusals ----


def test_no_comments_and_an_unknown_model_are_refused(
    client, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, _second = setup

    refused(client, fake_processes, ticket_id, [], "Pick at least one comment to fix.")
    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id],
        "Unknown model 'gpt-9': pick one of opus, sonnet, haiku.",
        model="gpt-9",
    )
    assert fix_runs() == []


def test_a_comment_that_is_not_on_this_tickets_prs_is_refused(
    client, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, _second = setup
    elsewhere = make_comment(make_pr(None, number=999), 1)

    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id, elsewhere.id],
        f"Comment {elsewhere.id} is not a comment on this ticket's pull requests.",
    )
    refused(
        client,
        fake_processes,
        ticket_id,
        [123456],
        "Comment 123456 is not a comment on this ticket's pull requests.",
    )


def test_comments_on_two_prs_or_on_a_closed_one_are_refused(
    client, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, _second = setup
    merged = make_pr(ticket_id, number=10300, state="merged", branch=BRANCH)
    on_merged = make_comment(merged, 1)

    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id, on_merged.id],
        "Pick comments from one pull request at a time.",
    )
    refused(client, fake_processes, ticket_id, [on_merged.id], "PR #10300 is not open.")


def test_the_users_own_comment_is_refused(client, fake_processes, on_branch, setup):
    ticket_id, pull_request, first, _second = setup
    mine = make_comment(pull_request, 1003, author=ME)

    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id, mine.id],
        f"{mine.url} is your own comment.",
    )


@pytest.mark.parametrize("directory", ["", "gone"])
def test_a_ticket_without_an_existing_checkout_is_refused(
    client, fake_processes, on_branch, setup, tmp_path, directory
):
    ticket_id, _pr, first, _second = setup
    models.Ticket.objects.filter(id=ticket_id).update(
        working_directory=str(tmp_path / directory) if directory else ""
    )

    refused(client, fake_processes, ticket_id, [first.id], NO_DIRECTORY)
    assert fix_runs() == []


def test_a_checkout_on_another_branch_or_not_a_checkout_is_refused(
    client, fake_processes, on_branch, setup, worktree
):
    ticket_id, _pr, first, _second = setup
    on_branch("main")

    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id],
        f"This ticket's working directory is on `main`, not PR #10172's branch `{BRANCH}`.",
    )

    on_branch("", returncode=128, stderr="fatal: not a git repository")
    refused(
        client,
        fake_processes,
        ticket_id,
        [first.id],
        f"Could not tell which branch {worktree} is on: git rev-parse exited 128: "
        "fatal: not a git repository",
    )
    [git_call, *_] = fake_processes.calls_to("git")
    assert git_call.argv == [
        "git",
        "-C",
        str(worktree),
        "rev-parse",
        "--abbrev-ref",
        "HEAD",
    ]


def test_a_comment_already_being_fixed_is_refused_and_another_fix_is_a_409(
    client, fake_processes, on_branch, setup
):
    """Single flight per ticket: one checkout cannot take two committing sessions."""
    ticket_id, _pr, first, second = setup
    body = started(client, ticket_id, [first.id])
    assert body["fix_running"] is True

    response = press(client, ticket_id, [first.id])
    assert response.status_code == 400, response.content
    assert response.json() == {"detail": f"{first.url} is already being fixed."}

    response = press(client, ticket_id, [second.id])
    assert response.status_code == 409, response.content
    assert response.json() == {"detail": "A fix session is already running on this ticket."}
    assert len(fix_runs()) == 1
    assert len(fake_processes.popen_calls) == 1


def test_a_fix_whose_worker_died_is_reaped_so_the_comment_can_be_fixed_again(
    client, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, _second = setup
    started(client, ticket_id, [first.id])
    fake_processes.alive = lambda pid: False

    body = started(client, ticket_id, [first.id])

    assert card(body, first.id)["fix"]["status"] == "running"
    old, new = sorted(fix_runs(), key=lambda run: run.id)
    assert old.status == "failed"
    assert new.status == "running"


# ---- starting ----


def test_a_press_records_the_run_with_its_model_and_a_running_fix_per_comment(
    client, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, second = setup

    body = started(client, ticket_id, [second.id, first.id], model="haiku")

    [run] = fix_runs()
    assert run.kind == "on_demand"
    assert run.ticket_id == ticket_id
    assert run.model == "haiku"
    assert run.status == "running"
    assert sorted(run.comment_fixes.values_list("comment_id", "status")) == [
        (first.id, "running"),
        (second.id, "running"),
    ]
    [worker] = fake_processes.popen_calls
    assert worker.argv[-2:] == ["run_cron", str(run.id)]
    assert run.pid == worker.pid
    for comment in (first, second):
        fix = card(body, comment.id)["fix"]
        assert fix["status"] == "running"
        assert fix["run_id"] == run.id
        assert fix["model"] == "haiku"
        assert fix["session"] is None
    assert body["fix_running"] is True


# ---- the worker ----


def report(*items) -> dict:
    return {"items": list(items)}


def test_the_session_fixes_on_the_chosen_model_in_the_checkout_and_its_report_is_kept(
    client, cron_settings, fake_processes, on_branch, setup, worktree
):
    """The argv, and what the report does to each fix.

    Edits accepted, on the model the person chose; every tool a custom prompt has but
    Linear only to read; no force push, no moving the branch, no acting on the PR. A
    comment the report says nothing about is failed, not left running. Afterwards the
    PR's comments are read again, so the replies just posted are stored.
    """
    ticket_id, pull_request, first, second = setup
    started(client, ticket_id, [first.id, second.id])
    sha = "0123456789abcdef0123456789abcdef01234567"
    reply_url = f"{first.url}-reply"
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result(
            report(
                {
                    "comment_id": first.github_id,
                    "status": "fixed",
                    "commit_sha": sha,
                    "reply_url": reply_url,
                    "summary": "Guarded the nil pointer.",
                }
            )
        ),
    )

    run_worker(fix_runs()[0])

    [call] = fake_processes.calls_to("claude")
    assert call.cwd == str(worktree)
    assert call.arg_after("--model") == "sonnet"
    assert call.arg_after("--effort") == "high"
    assert call.arg_after("--permission-mode") == "acceptEdits"
    assert call.arg_after("--permission-prompts") == "none"
    assert json.loads(call.arg_after("--json-schema")) == comment_fixes.FIX_SCHEMA
    assert call.arg_after("--add-dir") == str(
        Path(cron_settings.CRON_WORK_DIR) / "comment_fixes"
    )
    assert call.arg_after("--max-budget-usd") == str(cron_settings.CLAUDE_MAX_BUDGET_USD)
    assert call.timeout == cron_settings.CLAUDE_SESSION_TIMEOUT_SECONDS
    assert call.env["GIT_EDITOR"] == "true"

    allowed = call.values_after("--allowedTools")
    disallowed = call.values_after("--disallowedTools")
    for tool in ("Edit", "Write", "Bash", "mcp__plugin_linear_linear__get_*"):
        assert tool in allowed, allowed
    assert "mcp__plugin_linear_linear__*" not in allowed
    for rule in (
        "Bash(git push --force:*)",
        "Bash(git push -f:*)",
        "Bash(git push --force-with-lease:*)",
        "Bash(git checkout:*)",
        "Bash(git switch:*)",
        "Bash(git rebase:*)",
        "Bash(git reset:*)",
        "Bash(git stash:*)",
        "Bash(gh pr merge:*)",
        "Bash(gh pr close:*)",
        "Bash(gh pr review:*)",
        "mcp__plugin_linear_linear__save_*",
        "mcp__plugin_slack_slack__slack_send_*",
    ):
        assert rule in disallowed, rule

    prompt = call.arg_after("-p")
    assert f"PR #10172 in {pull_request.repo}" in prompt
    assert BRANCH in prompt
    assert first.url in prompt and second.url in prompt
    assert "+y := x.z" in prompt
    assert "> Please add a test." in prompt
    assert "ONE COMMIT PER COMMENT" in prompt
    assert f"repos/{pull_request.repo}/pulls/10172/comments/<github id>/replies" in prompt
    assert f"gh pr comment 10172 --repo {pull_request.repo}" in prompt
    system_prompt = call.arg_after("--append-system-prompt")
    assert "READ-ONLY" in system_prompt and BRANCH in system_prompt

    session = models.Session.objects.get(pk=call.arg_after("--session-id"))
    assert session.purpose == "comment_fix"
    assert session.model == "sonnet"
    assert session.status == "finished"
    assert session.directory == str(worktree)

    body = client.get(f"/tickets/{ticket_id}/comment-triage").json()
    fixed = card(body, first.id)
    assert fixed["fix"]["status"] == "fixed"
    assert fixed["fix"]["commit_sha"] == sha
    assert fixed["fix"]["reply_url"] == reply_url
    assert fixed["fix"]["note"] == "Guarded the nil pointer."
    assert fixed["fix"]["session"]["session_id"] == session.session_id
    assert fixed["answered"] is True
    unreported = card(body, second.id)["fix"]
    assert unreported["status"] == "failed"
    assert unreported["note"] == "The session did not report on this comment."
    assert body["fix_running"] is False
    assert fix_runs()[0].summary == "1 session"
    # The conversation is read again, so the replies just posted are stored.
    assert any(
        "repos/mosaic-avantos/avantos/pulls/10172/comments" in call.argv
        for call in fake_processes.calls_to("gh")
    )


def test_the_report_is_read_from_its_file_when_the_structured_output_is_missing(
    client, cron_settings, fake_processes, on_branch, setup
):
    ticket_id, _pr, first, _second = setup
    started(client, ticket_id, [first.id])
    reports = str(Path(cron_settings.CRON_WORK_DIR) / "comment_fixes")

    def write(call: fakes.Call) -> None:
        [path] = re.findall(re.escape(reports) + r"/[\w-]+\.json", call.arg_after("-p"))
        Path(path).write_text(
            json.dumps(
                report(
                    {
                        "comment_id": first.github_id,
                        "status": "skipped",
                        "summary": "Fine as is.",
                    }
                )
            )
        )

    fake_processes.on(
        "claude", stdout=fakes.claude_result(result="Done."), side_effect=write
    )

    run_worker(fix_runs()[0])

    fix = card(client.get(f"/tickets/{ticket_id}/comment-triage").json(), first.id)["fix"]
    assert fix["status"] == "skipped"
    assert fix["note"] == "Fine as is."
    assert fix["commit_sha"] == ""


def test_a_session_that_dies_fails_every_fix_and_raises_an_alert(
    client, fake_processes, on_branch, setup
):
    ticket_id, pull_request, first, second = setup
    started(client, ticket_id, [first.id, second.id])
    fake_processes.on("claude", returncode=1, stderr="credit balance too low")

    run_worker(fix_runs()[0])

    reason = "Fixing comments on PR #10172 failed: exited 1: credit balance too low"
    body = client.get(f"/tickets/{ticket_id}/comment-triage").json()
    for comment in (first, second):
        fix = card(body, comment.id)["fix"]
        assert fix["status"] == "failed"
        assert fix["note"] == reason
        assert fix["problems"] == [reason]
    [alert] = models.Alert.objects.filter(kind="cron_error")
    assert alert.ticket_id == ticket_id
    assert alert.pull_request_id == pull_request.id
    assert alert.session.status == "failed"


def test_a_checkout_moved_off_the_branch_after_the_press_starts_no_session(
    client, fake_processes, on_branch, setup
):
    ticket_id, pull_request, first, _second = setup
    started(client, ticket_id, [first.id])
    on_branch("main")

    run_worker(fix_runs()[0])

    assert fake_processes.calls_to("claude") == []
    reason = (
        f"This ticket's working directory is on `main`, not PR #10172's branch `{BRANCH}`."
    )
    fix = card(client.get(f"/tickets/{ticket_id}/comment-triage").json(), first.id)["fix"]
    assert fix["status"] == "failed"
    assert fix["note"] == reason
    assert fix["problems"] == [f"Could not fix comments on PR #10172: {reason}"]
    [alert] = models.Alert.objects.filter(kind="cron_error")
    assert alert.ticket_id == ticket_id
    assert alert.pull_request_id == pull_request.id
    assert fix_runs()[0].summary == "0 sessions"
