"""The comment-triage tab: every review comment on a ticket's PRs, and what came of it.

Triage judges comments and fixes make changes, but both are about one comment at a
time, and the person deciding what to do next needs to see them together: the comment,
the code it is about, what the triage concluded, and whether a fix has been tried and
how it went. This module builds that picture for one ticket (``ticket_comment_triage``)
from what is stored — the comments a PR read cached, their judgements, their fixes — so
reading the tab never asks GitHub or starts anything.

One card per conversation, not per comment. An inline review thread is one question
followed by its answers, so the thread's first comment is the card and the rest are its
replies; a comment on the PR itself, or a review's note, is a conversation of one. A
thread the user started is not a card at all: it is an answer, or a note to self, and
nobody owes it anything.
"""

from django.conf import settings
from django.db.models import Prefetch

from tracker import models
from tracker.integrations import github
from tracker.services import comment_fixes, pull_requests, triage


def refresh_from_github(ticket: models.Ticket, client: github.GhClient) -> list[str]:
    """Re-read every open PR of this ticket from GitHub; return what could not be read.

    The tab reads only what is stored, and the store is as old as the last triage or
    import. A person looking at the tab may want what was said since, and comments
    stored before ``diff_hunk`` was kept have no code to show until they are read
    again (``store_comments`` backfills it). This is that read, asked for by a button.

    Each PR is read on its own, so one ``gh`` failure costs only that PR, and the
    failures come back as sentences for the caller to show. A PR GitHub now says is
    merged or closed has its state written and its comments read all the same: its
    conversation still belongs on the tab.
    """
    problems = []
    for pull_request in ticket.pull_requests.filter(state=models.PullRequestState.OPEN):
        try:
            pull_requests.refresh(client, pull_request)
            pull_requests.store_comments(client, pull_request)
        except github.GitHubError as error:
            problems.append(f"PR #{pull_request.number}: {error}")
    return problems


def ticket_comment_triage(ticket: models.Ticket) -> dict:
    """Everything the comment-triage tab shows for one ticket, shaped as the API sends it.

    The ticket's pull requests come open first, because those are the ones a fix can
    still go to, and otherwise in their usual order. Every relation the cards read —
    comments with the session that judged them, each comment's fixes with their run,
    the run's sessions and its alerts — is prefetched, so the whole tab is a fixed
    handful of queries however many comments there are.

    The judgements of comments triaged before they were kept on the row are read from
    the analysis files those runs left (``triage.judgements_from_files``), all at once
    and without writing anything back.
    """
    pull_requests = list(
        ticket.pull_requests.prefetch_related(
            Prefetch(
                "comments",
                queryset=models.PRComment.objects.select_related("triaged_by").order_by(
                    "id"
                ),
            ),
            Prefetch(
                "comments__fixes",
                queryset=models.CommentFix.objects.select_related("run").prefetch_related(
                    Prefetch(
                        "run__sessions",
                        queryset=models.Session.objects.order_by(
                            "created_at", "session_id"
                        ),
                    ),
                    Prefetch(
                        "run__alerts",
                        queryset=models.Alert.objects.filter(
                            kind=models.AlertKind.CRON_ERROR
                        ).order_by("created_at", "id"),
                    ),
                ),
            ),
        )
    )
    # Stable, so the model's own order holds within the open and the rest.
    pull_requests.sort(key=lambda pr: pr.state != models.PullRequestState.OPEN)
    every_comment = [c for pr in pull_requests for c in pr.comments.all()]
    from_files = triage.judgements_from_files(every_comment)
    fix_running = models.CronRun.objects.filter(
        kind=models.CronRunKind.ON_DEMAND,
        status=models.CronRunStatus.RUNNING,
        ticket=ticket,
        automation=models.TicketPrompt.FIX_COMMENTS,
    ).exists()
    return {
        "github_user": settings.GITHUB_USER,
        "models": list(comment_fixes.FIX_MODELS),
        "default_model": comment_fixes.DEFAULT_FIX_MODEL,
        "working_directory": ticket.working_directory or None,
        "fix_running": fix_running,
        "pull_requests": [
            {
                "id": pr.id,
                "repo": pr.repo,
                "number": pr.number,
                "url": pr.url,
                "title": pr.title,
                "branch": pr.branch,
                "state": pr.state,
                "comments": cards(pr, from_files),
            }
            for pr in pull_requests
        ],
    }


def threads(
    comments: list[models.PRComment],
) -> list[tuple[models.PRComment, list[models.PRComment]]]:
    """The conversations on one PR as ``(root, thread)``, in the order they began.

    ``comments`` are oldest first, and each thread keeps that order, root included.
    Only inline review comments thread (``in_reply_to_id``), and the three feeds number
    their items separately, so a review comment's parent is looked for among review
    comments alone: an issue comment that happened to share the id is not its parent.
    """
    review_comments = {
        comment.github_id: comment
        for comment in comments
        if comment.kind == models.PRCommentKind.REVIEW_COMMENT
    }
    roots: dict[int, models.PRComment] = {}
    by_root: dict[int, list[models.PRComment]] = {}
    for comment in comments:
        root = (
            triage.thread_root(comment, review_comments)
            if comment.kind == models.PRCommentKind.REVIEW_COMMENT
            else comment
        )
        roots[root.id] = root
        by_root.setdefault(root.id, []).append(comment)
    return [(roots[root_id], thread) for root_id, thread in by_root.items()]


def cards(pull_request: models.PullRequest, from_files: dict[int, dict]) -> list[dict]:
    """One card per conversation on this PR that somebody other than the user started."""
    result = []
    for root, thread in threads(list(pull_request.comments.all())):
        if root.author == settings.GITHUB_USER:
            continue
        replies = [comment for comment in thread if comment.id != root.id]
        fix = latest_fix(root)
        result.append(
            {
                "id": root.id,
                "github_id": root.github_id,
                "kind": root.kind,
                "author": root.author,
                "is_bot": root.is_bot,
                "body": root.body,
                "path": root.path,
                "line": root.line,
                "url": root.url,
                "diff_hunk": root.diff_hunk,
                "answered": answered(thread, fix),
                "replies": [
                    {
                        "id": reply.id,
                        "author": reply.author,
                        "body": reply.body,
                        "url": reply.url,
                        "is_mine": reply.author == settings.GITHUB_USER,
                    }
                    for reply in replies
                ],
                "triage": card_judgement(root, replies, from_files),
                "fix": fix_out(fix) if fix is not None else None,
            }
        )
    return result


def latest_fix(comment: models.PRComment) -> models.CommentFix | None:
    """The newest fix tried on a comment, from the prefetch (newest first)."""
    fixes = list(comment.fixes.all())
    return fixes[0] if fixes else None


def answered(thread: list[models.PRComment], fix: models.CommentFix | None) -> bool:
    """Whether the reviewer has had an answer.

    Either the conversation ends with the user — the same rule triage uses to stop
    judging a thread (``triage.pending_comments``) — or a fix has replied on GitHub
    and the PR has not been re-read since to show that reply as a comment. A fix that
    was skipped, or replied nowhere, answered nobody.
    """
    if thread[-1].author == settings.GITHUB_USER:
        return True
    return (
        fix is not None
        and fix.status == models.CommentFixStatus.FIXED
        and bool(fix.reply_url)
    )


def card_judgement(
    root: models.PRComment,
    replies: list[models.PRComment],
    from_files: dict[int, dict],
) -> dict | None:
    """What triage concluded about a conversation, from the comment that carries it.

    The root is asked first, since the question is the thing judged. A thread whose
    root was judged under an older rule, or arrived after a reply did, may carry its
    judgement on a reply instead, so the newest reply that has one comes next. Each of
    those is looked for on the row first and then in the analysis file its session
    left, and the session named is the one that judged that comment.
    """
    for comment in [root, *reversed(replies)]:
        item = comment.triage if comment.triage is not None else from_files.get(comment.id)
        if isinstance(item, dict):
            return judgement(item, comment)
    return None


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _evidence_line(value) -> str:
    """One piece of evidence as a line of text, whatever shape the skill wrote it in.

    The skill has written evidence as plain sentences and as ``{file, line, note}``
    objects; the tab shows a list of lines, so an object becomes ``file:line — note``.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        where = _text(value.get("file"))
        line = value.get("line")
        if where and isinstance(line, int) and not isinstance(line, bool):
            where = f"{where}:{line}"
        note = _text(value.get("note"))
        return " — ".join(part for part in (where, note) if part)
    return "" if value is None else str(value)


def _lines(value) -> list[str]:
    """A list of strings out of a field the skill may have written as one or as many."""
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    return [line for line in (_evidence_line(v) for v in values) if line]


def _confidence(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def judgement(item: dict, source: models.PRComment) -> dict:
    """One triage item in the shape the tab reads, with the session that wrote it.

    The item is whatever an unattended model wrote, so every field is read defensively:
    a missing string is empty, a plan or evidence written as one string is a list of
    one, and a confidence that is not a number is unknown rather than zero.
    """
    session = source.triaged_by
    return {
        "verdict": _text(item.get("verdict")),
        "verdict_reason": _text(item.get("verdict_reason")),
        "needs_code_change": item.get("needs_code_change") is True,
        "plan": _lines(item.get("plan")),
        "confidence": _confidence(item.get("confidence")),
        "confidence_reason": _text(item.get("confidence_reason")),
        "background": _text(item.get("background")),
        "suggested_comment": _text(item.get("suggested_comment")),
        "evidence": _lines(item.get("evidence")),
        "session_id": session.session_id if session is not None else None,
        "session_name": session.name if session is not None else None,
        "triaged_at": source.triaged_at,
    }


def fix_out(fix: models.CommentFix) -> dict:
    """One fix in the shape the tab reads, with the status it effectively has.

    A fix is written ``running`` when its run starts and settled by the run's step. A
    run that ends without settling it — its worker died and was reaped, or the step
    raised — leaves the row claiming ``running`` for a session that is gone, so while
    the run is not running such a fix is reported ``failed``, and the run's own error
    and alerts are its problems. A failed run with nothing to say still gets a reason.
    """
    run = fix.run
    status = fix.status
    problems: list[str] = []
    run_over = run.status != models.CronRunStatus.RUNNING
    if run.status == models.CronRunStatus.FAILED and run.error:
        problems.append(run.error)
    problems += [alert.message for alert in run.alerts.all()]
    if status == models.CommentFixStatus.RUNNING and run_over:
        status = models.CommentFixStatus.FAILED
        if not problems:
            problems.append("The run ended without reporting on this comment.")
    run_sessions = list(run.sessions.all())
    session = run_sessions[0] if run_sessions else None
    return {
        "id": fix.id,
        "run_id": run.id,
        "status": status,
        "model": run.model,
        "commit_sha": fix.commit_sha,
        "reply_url": fix.reply_url,
        "note": fix.note,
        "session": (
            {
                "session_id": session.session_id,
                "name": session.name,
                "directory": session.directory,
            }
            if session is not None
            else None
        ),
        "problems": problems,
        "created_at": fix.created_at,
        "updated_at": fix.updated_at,
    }
