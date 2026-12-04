"""The comment-triage tab: every review comment on a ticket's PRs, its code and its triage.

The rows the tab reads are written by two things already covered elsewhere — reading a
PR's comment feeds and triaging them — so the first tests here pin down only what is new
in each: the diff hunk kept (and backfilled) with a comment, and a triage's judgements
kept on the comments they judge. The rest reads ``GET /tickets/{id}/comment-triage``
over hand-built rows, because what it decides — which comments make a card, what counts
as answered, where a judgement is found, what a fix's status really is — is about rows,
not about how they arrived.
"""

import json
from pathlib import Path

import pytest

from tracker import models
from tracker.integrations import github
from tracker.services import pull_requests, triage
from tracker.tests.fakes import fixture_json
from tracker.tests.test_automation_schedules import FIRST_SLOT, create_ticket, tick
from tracker.tests.test_crons_prs import serve_feed, serve_view
from tracker.tests.test_crons_triage import (
    REVIEW_COMMENTS,
    analysis_for,
    answer_triage,
    ticket_with_triage_on,
    triaged_number,
)

pytestmark = pytest.mark.django_db

REPO = "mosaic-avantos/avantos"
ME = "Brendonk13"
REVIEWER = "garciavalter"


@pytest.fixture
def github_user(settings):
    settings.GITHUB_USER = ME
    return settings


def make_pr(ticket_id: int | None, number: int = 10172, **fields) -> models.PullRequest:
    defaults = {
        "url": f"https://github.com/{REPO}/pull/{number}",
        "title": f"PR {number}",
        "branch": f"brendon/con-{number}",
        "state": "open",
    }
    return models.PullRequest.objects.create(
        repo=REPO, number=number, ticket_id=ticket_id, **{**defaults, **fields}
    )


def make_comment(
    pull_request: models.PullRequest,
    github_id: int,
    *,
    kind: str = "review_comment",
    author: str = REVIEWER,
    in_reply_to_id: int | None = None,
    **fields,
) -> models.PRComment:
    anchor = {
        "review_comment": f"discussion_r{github_id}",
        "issue_comment": f"issuecomment-{github_id}",
        "review": f"pullrequestreview-{github_id}",
    }[kind]
    defaults = {
        "body": f"Comment {github_id}",
        "url": f"{pull_request.url}#{anchor}",
        "path": "backend/app.py" if kind == "review_comment" else "",
        "line": 12 if kind == "review_comment" else None,
    }
    return models.PRComment.objects.create(
        pull_request=pull_request,
        kind=kind,
        github_id=github_id,
        in_reply_to_id=in_reply_to_id,
        author=author,
        **{**defaults, **fields},
    )


def make_session(session_id: str = "5f0c1f4e-0000-4000-8000-000000000001", **fields):
    defaults = {
        "name": f"session-{session_id}",
        "directory": "/repo",
        "purpose": "pr_triage",
    }
    return models.Session.objects.create(session_id=session_id, **{**defaults, **fields})


def tab(client, ticket_id: int) -> dict:
    response = client.get(f"/tickets/{ticket_id}/comment-triage")
    assert response.status_code == 200, response.content
    return response.json()


def cards_of(client, ticket_id: int, number: int = 10172) -> list[dict]:
    [pull_request] = [
        pr for pr in tab(client, ticket_id)["pull_requests"] if pr["number"] == number
    ]
    return pull_request["comments"]


JUDGEMENT = {
    "id": "T1",
    "url": "",
    "author": REVIEWER,
    "comment": "This can be nil.",
    "verdict": "valid",
    "needs_code_change": True,
    "verdict_reason": "The pointer is never checked.",
    "background": "The handler reads it before the guard.",
    "plan": ["Add a nil check.", "Add a test."],
    "confidence": 90,
    "confidence_reason": "Read the code.",
    "suggested_comment": "",
    "evidence": [{"file": "backend/app.py", "line": 12, "note": "read before the guard"}],
    "confidence_raise": "Run the test.",
}


# ---- storing what the tab reads ----


def test_a_comments_diff_hunk_is_stored_and_backfilled_without_touching_its_triage(
    cron_settings, fake_processes
):
    """A comment stored before hunks were kept gets one on the next read of its PR.

    The upsert writes the hunk and nothing else, so what this app wrote itself — that
    and when a session judged the comment, and what it concluded — survives the re-read.
    """
    pull_request = make_pr(None)
    captured = fixture_json(REVIEW_COMMENTS)
    without_hunks = [{**item, "diff_hunk": None} for item in captured]
    serve_feed(fake_processes, "", "[]")
    serve_feed(fake_processes, "/pulls/10172/comments", json.dumps(without_hunks))

    pull_requests.store_comments(github.GhClient(), pull_request)

    assert set(pull_request.comments.values_list("diff_hunk", flat=True)) == {""}
    session = make_session()
    first = pull_request.comments.get(github_id=captured[0]["id"])
    first.triaged_by = session
    first.triage = {"verdict": "valid"}
    first.save()

    serve_feed(fake_processes, "/pulls/10172/comments", json.dumps(captured))
    pull_requests.store_comments(github.GhClient(), pull_request)

    stored = {c.github_id: c for c in pull_request.comments.all()}
    assert len(stored) == len(captured)
    for item in captured:
        assert stored[item["id"]].diff_hunk == item["diff_hunk"]
    first.refresh_from_db()
    assert first.triaged_by_id == session.session_id
    assert first.triage == {"verdict": "valid"}


def test_refreshing_the_tab_reads_open_prs_again_and_backfills_their_code(
    client, cron_settings, fake_processes
):
    """The refresh button re-reads each open PR, so a comment stored without its hunk
    shows its code on the tab without waiting for the next triage."""
    number = fixture_json("gh/pr_list.json")[0]["number"]
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id, number)
    captured = fixture_json(REVIEW_COMMENTS)
    root = next(item for item in captured if item.get("in_reply_to_id") is None)
    make_comment(pull_request, root["id"], author=root["user"]["login"], diff_hunk="")
    serve_view(fake_processes, number)
    serve_feed(fake_processes, "", "[]")
    serve_feed(fake_processes, f"/pulls/{number}/comments", json.dumps([root]))

    response = client.post(f"/tickets/{ticket_id}/comment-triage/refresh")

    assert response.status_code == 200, response.content
    [pr] = [pr for pr in response.json()["pull_requests"] if pr["number"] == number]
    [card] = [card for card in pr["comments"] if card["github_id"] == root["id"]]
    assert card["diff_hunk"] == root["diff_hunk"]


def test_a_refresh_that_cannot_read_a_pr_says_what_gh_said(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    make_pr(ticket_id, 10172)
    fake_processes.on("gh", "pr", "view", returncode=1, stderr="HTTP 404: Not Found")

    response = client.post(f"/tickets/{ticket_id}/comment-triage/refresh")

    assert response.status_code == 502
    assert "PR #10172" in response.json()["detail"]
    assert "HTTP 404" in response.json()["detail"]


def test_judgements_are_kept_on_the_comments_they_judge_matched_by_url():
    """An item's ``id`` is the skill's label, so the URL is the match; a trailing slash
    is forgiven, and an item naming no stored comment is dropped."""
    pull_request = make_pr(None)
    first = make_comment(pull_request, 101)
    second = make_comment(pull_request, 102)
    analysis = triage.parse_analysis(
        {
            "summary": "",
            "items": [
                {**JUDGEMENT, "id": "T1", "url": first.url + "/"},
                {
                    **JUDGEMENT,
                    "id": "C9",
                    "url": "https://github.com/o/r/pull/1#issuecomment-9",
                },
            ],
        }
    )

    judged = triage.store_judgements(pull_request, analysis)

    assert [comment.id for comment in judged] == [first.id]
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.triage == {**JUDGEMENT, "id": "T1", "url": first.url + "/"}
    assert second.triage is None


def test_a_scheduled_triage_keeps_each_judgement_on_its_comment(
    client, cron_settings, fake_processes
):
    """The judgements are written by the triage run itself, verbatim, extra fields too."""
    number = triaged_number()
    ticket_with_triage_on(client, cron_settings, fake_processes)
    captured = fixture_json(REVIEW_COMMENTS)
    analysis = analysis_for(number)
    target = next(c for c in captured if c["id"] == 3983457063)
    analysis["items"][0] = {**analysis["items"][0], "url": target["html_url"], "extra": 1}
    answer_triage(fake_processes, cron_settings, analysis)

    tick(client, FIRST_SLOT)

    comment = models.PRComment.objects.get(github_id=target["id"])
    assert comment.triage == analysis["items"][0]
    assert comment.triaged_by_id is not None
    assert comment.diff_hunk == target["diff_hunk"]


# ---- reading the tab ----


def test_only_github_users_and_devin_are_triaged(github_user):
    """Bots other than Devin post status, not review, so nothing triages them."""
    pull_request = make_pr(None)
    human = make_comment(pull_request, 1)
    devin = make_comment(
        pull_request, 2, kind="review", author="devin-ai-integration[bot]", is_bot=True
    )
    for github_id, bot in enumerate(
        ["github-actions[bot]", "linear[bot]", "datadog[bot]"], start=3
    ):
        make_comment(pull_request, github_id, kind="issue_comment", author=bot, is_bot=True)

    assert [c.id for c in triage.pending_comments(pull_request)] == [human.id, devin.id]


def test_unknown_ticket_is_404(client):
    assert client.get("/tickets/999/comment-triage").status_code == 404


def test_cards_are_conversations_open_prs_first_and_the_users_own_threads_left_out(
    client, github_user, fake_processes, tmp_path
):
    """An inline thread is one card with its later comments as replies; a PR comment or
    a review note is a card of its own; a conversation the user started is no card.
    Reading the tab never asks GitHub."""
    ticket_id = create_ticket(client)
    models.Ticket.objects.filter(id=ticket_id).update(working_directory=str(tmp_path))
    merged = make_pr(ticket_id, number=10300, state="merged")
    open_pr = make_pr(ticket_id, number=10172)
    make_pr(None, number=10400)  # another ticket's work, or nobody's
    root = make_comment(open_pr, 1, diff_hunk="@@ -1 +1 @@\n+x = None")
    make_comment(open_pr, 2, in_reply_to_id=1, author="someone-else")
    mine = make_comment(open_pr, 3, in_reply_to_id=2, author=ME, body="Done.")
    make_comment(open_pr, 4, author=ME, body="Note to self")
    make_comment(open_pr, 5, in_reply_to_id=4, author=REVIEWER)
    issue = make_comment(
        open_pr, 1, kind="issue_comment", author="datadog[bot]", is_bot=True
    )
    review = make_comment(open_pr, 7, kind="review", body="Looks fine overall")
    make_comment(merged, 8)

    body = tab(client, ticket_id)

    assert body["github_user"] == ME
    assert body["models"] == ["opus", "sonnet", "haiku"]
    assert body["default_model"] == "opus"
    assert body["working_directory"] == str(tmp_path)
    assert body["fix_running"] is False
    assert [(pr["number"], pr["state"]) for pr in body["pull_requests"]] == [
        (10172, "open"),
        (10300, "merged"),
    ]
    cards = body["pull_requests"][0]["comments"]
    assert [card["id"] for card in cards] == [root.id, issue.id, review.id]
    thread = cards[0]
    assert thread["github_id"] == 1
    assert thread["kind"] == "review_comment"
    assert thread["path"] == "backend/app.py" and thread["line"] == 12
    assert thread["diff_hunk"] == "@@ -1 +1 @@\n+x = None"
    assert [(r["author"], r["is_mine"]) for r in thread["replies"]] == [
        ("someone-else", False),
        (ME, True),
    ]
    assert thread["replies"][1]["id"] == mine.id
    assert thread["answered"] is True
    # An issue comment sharing a review comment's GitHub id is not in its thread.
    assert cards[1]["replies"] == [] and cards[1]["is_bot"] is True
    assert cards[1]["answered"] is False
    assert cards[2]["kind"] == "review" and cards[2]["path"] == ""
    assert cards[0]["triage"] is None and cards[0]["fix"] is None
    assert fake_processes.calls == []


def test_a_thread_ending_with_a_reviewer_is_not_answered(client, github_user):
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    make_comment(pull_request, 1)
    make_comment(pull_request, 2, in_reply_to_id=1, author=ME)
    make_comment(pull_request, 3, in_reply_to_id=2, author=REVIEWER, body="Not quite.")

    [card] = cards_of(client, ticket_id)

    assert card["answered"] is False
    assert len(card["replies"]) == 2


def test_a_judgement_is_read_off_the_comment_and_normalised(client, github_user):
    """Evidence written as objects becomes lines; a stray string plan becomes a list."""
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    session = make_session(name="brave-otter")
    judged = make_comment(
        pull_request,
        1,
        triaged_by=session,
        triage={**JUDGEMENT, "plan": "Add a nil check.", "confidence": "not sure"},
    )
    models.PRComment.objects.filter(id=judged.id).update(triaged_at="2026-12-01T10:00:00Z")

    [card] = cards_of(client, ticket_id)

    assert card["triage"] == {
        "verdict": "valid",
        "verdict_reason": "The pointer is never checked.",
        "needs_code_change": True,
        "plan": ["Add a nil check."],
        "confidence": None,
        "confidence_reason": "Read the code.",
        "background": "The handler reads it before the guard.",
        "suggested_comment": "",
        "evidence": ["backend/app.py:12 — read before the guard"],
        "session_id": session.session_id,
        "session_name": "brave-otter",
        "triaged_at": "2026-12-01T10:00:00Z",
    }


def test_a_judgement_on_a_reply_stands_for_its_thread(client, github_user):
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    session = make_session()
    make_comment(pull_request, 1)
    make_comment(
        pull_request, 2, in_reply_to_id=1, triaged_by=session, triage={"verdict": "invalid"}
    )
    make_comment(
        pull_request, 3, in_reply_to_id=2, triaged_by=session, triage={"verdict": "valid"}
    )

    [card] = cards_of(client, ticket_id)

    assert card["triage"]["verdict"] == "valid"
    assert card["triage"]["plan"] == [] and card["triage"]["confidence"] is None


def test_an_older_triage_is_read_from_its_analysis_file_and_nothing_is_written(
    client, github_user, settings, tmp_path
):
    """A comment triaged before judgements were kept has its item only in that run's
    file, named after the session; reading the tab finds it there and stores nothing."""
    settings.CRON_WORK_DIR = str(tmp_path / "var")
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    session = make_session()
    comment = make_comment(pull_request, 1, triaged_by=session)
    other = make_comment(pull_request, 2, triaged_by=session)
    files = Path(settings.CRON_WORK_DIR) / "triage"
    files.mkdir(parents=True)
    (files / f"{session.session_id}.json").write_text(
        json.dumps(
            {
                "pr": {},
                "summary": "",
                "items": [{**JUDGEMENT, "url": comment.url, "evidence": "One line."}],
            }
        )
    )

    cards = cards_of(client, ticket_id)

    assert cards[0]["triage"]["verdict"] == "valid"
    assert cards[0]["triage"]["evidence"] == ["One line."]
    assert cards[0]["triage"]["session_id"] == session.session_id
    assert cards[1]["id"] == other.id and cards[1]["triage"] is None
    comment.refresh_from_db()
    assert comment.triage is None


def test_no_triage_directory_reads_as_no_judgement_and_is_not_created(
    client, github_user, settings, tmp_path
):
    settings.CRON_WORK_DIR = str(tmp_path / "nowhere")
    ticket_id = create_ticket(client)
    make_comment(make_pr(ticket_id), 1, triaged_by=make_session())

    [card] = cards_of(client, ticket_id)

    assert card["triage"] is None
    assert not (tmp_path / "nowhere").exists()


def fix_run(ticket_id: int, status: str = "running", **fields) -> models.CronRun:
    return models.CronRun.objects.create(
        trigger="api",
        kind="on_demand",
        ticket_id=ticket_id,
        automation="fix_comments",
        status=status,
        model="sonnet",
        **fields,
    )


def test_a_fix_shows_its_run_session_and_a_reply_answers_the_card(client, github_user):
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    comment = make_comment(pull_request, 1)
    old = fix_run(ticket_id, status="finished")
    models.CommentFix.objects.create(run=old, comment=comment, status="failed", note="old")
    run = fix_run(ticket_id, status="finished")
    session = make_session(purpose="comment_fix", directory="/work/3")
    session.cron_run = run
    session.save()
    models.CommentFix.objects.create(
        run=run,
        comment=comment,
        status="fixed",
        commit_sha="a" * 40,
        reply_url=f"{comment.url}-reply",
        note="Added the nil check.",
    )

    [card] = cards_of(client, ticket_id)

    fix = card["fix"]
    assert fix["run_id"] == run.id
    assert fix["status"] == "fixed"
    assert fix["model"] == "sonnet"
    assert fix["commit_sha"] == "a" * 40
    assert fix["note"] == "Added the nil check."
    assert fix["session"] == {
        "session_id": session.session_id,
        "name": session.name,
        "directory": "/work/3",
    }
    assert fix["problems"] == []
    assert card["answered"] is True


def test_a_running_fix_whose_run_is_over_reads_failed_with_the_runs_error(
    client, github_user
):
    ticket_id = create_ticket(client)
    pull_request = make_pr(ticket_id)
    reaped_comment = make_comment(pull_request, 1)
    live_comment = make_comment(pull_request, 2)
    reaped = fix_run(ticket_id, status="failed", error="Worker process 7 is gone.")
    models.CommentFix.objects.create(run=reaped, comment=reaped_comment)
    models.Alert.objects.create(
        kind="cron_error", cron_run=reaped, message="Run 1 abandoned."
    )
    live = fix_run(ticket_id)
    models.CommentFix.objects.create(run=live, comment=live_comment)

    body = tab(client, ticket_id)
    reaped_card, live_card = body["pull_requests"][0]["comments"]

    assert reaped_card["fix"]["status"] == "failed"
    assert reaped_card["fix"]["problems"] == [
        "Worker process 7 is gone.",
        "Run 1 abandoned.",
    ]
    assert reaped_card["fix"]["session"] is None
    assert live_card["fix"]["status"] == "running"
    assert live_card["fix"]["problems"] == []
    assert body["fix_running"] is True


def test_the_tab_is_a_fixed_number_of_queries(
    client, github_user, django_assert_max_num_queries
):
    ticket_id = create_ticket(client)
    for number in (1, 2):
        pull_request = make_pr(ticket_id, number=number)
        for github_id in range(1, 6):
            comment = make_comment(
                pull_request,
                github_id,
                triaged_by=make_session(
                    f"5f0c1f4e-0000-4000-8000-{number:06d}{github_id:06d}"
                ),
            )
            run = fix_run(ticket_id, status="finished")
            models.CommentFix.objects.create(run=run, comment=comment, status="skipped")

    with django_assert_max_num_queries(7):
        tab(client, ticket_id)
