"""Comment fixes: a session that fixes the review comments a person picked, and says so.

Triage judges a review comment and stops there: it may not touch the code, because an
opinion written unattended is not a change anybody agreed to. This is the step after a
person has agreed. From the ticket's comment-triage tab they pick one or several
comments on one pull request, choose a model, and a session makes the fixes in the
ticket's checkout — one commit per comment — pushes the branch, and answers each
comment on GitHub with the commit that fixed it. A comment the session decides needs
no change is skipped and left unanswered, for the person to answer in their own words.

It is the second run this app starts that may write (after ``custom_prompts``), and it
writes somewhere other people read: the PR branch and the review thread. So it runs
only in ``Ticket.working_directory``, and only while that checkout is on the PR's own
branch — checked when the button is pressed (``fix_refusal``) and again when the
worker starts (``fix_on_demand``), because a person can switch branches in between.
It is single flight per ticket (``TicketPrompt.FIX_COMMENTS``): two sessions committing
in one working tree would stage and push each other's half-made work.

What each comment came to is kept per comment (``CommentFix``), since one run is about
several comments and each comes out differently.
"""

import json
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction

from tracker import models
from tracker.integrations import git, github
from tracker.integrations.claude_runner import (
    LINEAR_READ_TOOLS,
    LINEAR_WRITE_TOOLS,
    MCP_READ_TOOLS,
    MCP_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import pull_requests, sessions, triage

FIX_MODELS = ("opus", "sonnet", "haiku")
"""The models a person may choose for a fix session, strongest first."""

DEFAULT_FIX_MODEL = "opus"
"""What a fix session runs on when its run names no model."""

FIX_EFFORT = "high"
FIX_PERMISSION_MODE = "acceptEdits"
"""Editing files is the whole job, and nobody is there to accept each edit."""

FIX_DIR_NAME = "comment_fixes"
"""The folder under ``CRON_WORK_DIR`` that holds one report per fix session."""

HUNK_TAIL_LINES = 12
"""How much of a comment's diff hunk the prompt quotes: the end, where the line is.

GitHub's hunk for an inline comment runs from the top of the hunk down to the line
commented on, so its last lines are the ones the reviewer was looking at; the rest
only costs tokens.
"""

NO_WORKING_DIRECTORY = (
    "Set this ticket's working directory first: fixing review comments commits and "
    "pushes from it."
)

FIX_ALREADY_RUNNING = "A fix session is already running on this ticket."

FIX_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "Write",
    "Edit",
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "Bash",
    *LINEAR_READ_TOOLS,
    *MCP_READ_TOOLS,
)
"""Everything a fix session may touch: the checkout, the shell, and read-only context.

The grant is a custom prompt's (``custom_prompts.PROMPT_ALLOWED_TOOLS``) with one
change: Linear is opened for reading only. A custom prompt is free text, and a person
who typed "update the issue" meant it; a fix is about code and the review thread, and
nobody asked it to move a Linear issue. ``Bash`` is still allowed whole, because the
targeted test or linter a fix should run is different in every repository, and a list
of commands would deny whichever one nobody predicted. ``gh`` comes with it, which is
how the session replies on GitHub; the deny list below is what keeps it from doing
anything else there.
"""

FIX_DISALLOWED_TOOLS = (
    *MCP_WRITE_TOOLS,
    *LINEAR_WRITE_TOOLS,
    # History other people have already pulled is never rewritten.
    "Bash(git push --force:*)",
    "Bash(git push -f:*)",
    "Bash(git push --force-with-lease:*)",
    # The branch is checked before the session starts; nothing may move off it.
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git rebase:*)",
    "Bash(git reset:*)",
    "Bash(git stash:*)",
    # A reply is the one thing it may say on GitHub; the PR's fate is a person's call.
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh pr review:*)",
)
"""Every way a fix session could do more than fix, commit, push and reply.

The run is unattended under ``--permission-prompts none``, so anything not denied here
is permitted. Three groups, for three hazards. Writes to Slack, Notion, Datadog,
LaunchDarkly and Linear: the session reads them for context and speaks for nobody
there. Rewriting the branch: a force push replaces commits a reviewer has already
read, and moving the checkout — ``checkout``, ``switch``, ``rebase``, ``reset``,
``stash`` — would leave a person's working tree somewhere other than where they left
it, or commit the fix onto the wrong branch. Acting on the PR itself: merging,
closing and reviewing are decisions about the whole PR, which nobody asked this run
to make.

A prefix list cannot close every spelling — ``git push origin +branch`` force-pushes
without the flag — so the system prompt says the same thing in words.
"""

FIX_ENV = (("GIT_EDITOR", "true"),)
"""No editor for ``git`` to open: a commit that asked for one would hang the run."""

FIX_SYSTEM_PROMPT = (
    "Automated run started by a person from task-tracking to fix review comments on "
    "PR #{number} ({repo}) for ticket {ticket}. You may edit files in the working "
    "directory {directory}, commit, run `git push` (never with --force, -f, "
    "--force-with-lease or a + refspec), and reply on GitHub to the comments you were "
    "given, and nothing else on GitHub. Stay on the branch `{branch}`: never checkout, "
    "switch, rebase, reset or stash. Never run a full test suite; run only the tests "
    "and linters for the files you touched, with at most 2 CPUs. Linear, Slack, "
    "Notion, Datadog and LaunchDarkly are READ-ONLY: never send, create, update or "
    "delete anything there. Nobody can answer a permission prompt, so a command that "
    "needs approval is denied, not asked about."
)
"""What the run may and may not do, in words the model itself reads.

The deny list is a fence and this is the reason for it: a model that knows the branch
must not move reads a denied ``git checkout`` as a stop rather than a puzzle to get
around, and the two rules no tool rule can hold — no ``+`` refspec, no full suite — are
said only here.
"""

FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "comment_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["fixed", "skipped", "failed"]},
                    "commit_sha": {"type": "string"},
                    "reply_url": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": ["comment_id", "status", "summary"],
            },
        },
    },
    "required": ["items"],
}
"""What a fix session reports: one item per comment it was given, by GitHub id.

``commit_sha`` and ``reply_url`` are not required because a skipped comment has
neither, and demanding them would only invite an invented one. ``summary`` is: it is
what the tab shows beside the comment, and for a skip it is the only explanation.
"""


class FixAlreadyRunning(Exception):
    """A fix run is already in flight on this ticket; the database refused a second."""


def fix_dir() -> Path:
    """The directory fix reports are written into, created if it is not there yet.

    Under ``CRON_WORK_DIR`` beside the triage analyses, and not in the checkout, where
    a report file would be one more untracked file for the session to leave out of
    every commit.
    """
    directory = Path(settings.CRON_WORK_DIR) / FIX_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def report_path(session: models.Session) -> str:
    """Where one session is asked to leave its report: named after the session, so the
    file read back is provably the one this run wrote."""
    return str(fix_dir() / f"{session.session_id}.json")


def comment_label(comment: models.PRComment) -> str:
    """A comment as a refusal names it: by the link a person can open."""
    return comment.url or f"Comment {comment.id}"


def checkout_problem(ticket: models.Ticket, pull_request: models.PullRequest) -> str | None:
    """Why the ticket's checkout cannot take a fix to this PR right now, or ``None``.

    Asked twice — when the button is pressed and when the worker starts — because the
    answer is about a directory a person keeps working in, and it can change between
    the two. The checkout has to exist, and has to be on the PR's branch: a fix
    committed anywhere else is pushed to the wrong pull request, or to none.
    """
    directory = ticket.working_directory
    if not directory or not Path(directory).is_dir():
        return NO_WORKING_DIRECTORY
    try:
        branch = git.current_branch(directory)
    except git.GitError as error:
        return f"Could not tell which branch {directory} is on: {error}"
    if branch != pull_request.branch:
        return (
            f"This ticket's working directory is on `{branch}`, not PR "
            f"#{pull_request.number}'s branch `{pull_request.branch}`."
        )
    return None


def selected_comments(
    ticket: models.Ticket, comment_ids: list[int]
) -> list[models.PRComment]:
    """The picked comments that are on this ticket's pull requests, oldest first."""
    return list(
        models.PRComment.objects.filter(
            id__in=set(comment_ids), pull_request__ticket=ticket
        ).select_related("pull_request")
    )


def fix_refusal(ticket: models.Ticket, comment_ids: list[int], model: str) -> str | None:
    """Why these comments cannot be fixed on this ticket now, or ``None`` when they can.

    Checked before a run is recorded, so the button answers with the reason at once
    instead of starting a worker that can only say it in an alert. Everything that
    depends only on rows and the checkout is checked here; what GitHub will say to the
    push is left to the run.

    The one write is closing runs whose worker is gone (``crons.reap_stale``), as
    ``on_demand.start_or_join`` does first: otherwise a dead run's comments would read
    "already being fixed" for ever.
    """
    if not comment_ids:
        return "Pick at least one comment to fix."
    if model not in FIX_MODELS:
        return f"Unknown model {model!r}: pick one of {', '.join(FIX_MODELS)}."
    comments = selected_comments(ticket, comment_ids)
    missing = set(comment_ids) - {comment.id for comment in comments}
    if missing:
        return f"Comment {min(missing)} is not a comment on this ticket's pull requests."
    if len({comment.pull_request_id for comment in comments}) > 1:
        return "Pick comments from one pull request at a time."
    pull_request = comments[0].pull_request
    if pull_request.state != models.PullRequestState.OPEN:
        return f"PR #{pull_request.number} is not open."
    for comment in comments:
        if comment.author == settings.GITHUB_USER:
            return f"{comment_label(comment)} is your own comment."
    problem = checkout_problem(ticket, pull_request)
    if problem is not None:
        return problem
    # Imported here, not at the top: ``crons`` imports this module for its step.
    from tracker.services import crons

    crons.reap_stale()
    in_flight = (
        models.CommentFix.objects.filter(
            comment__in=comments,
            status=models.CommentFixStatus.RUNNING,
            run__status=models.CronRunStatus.RUNNING,
        )
        .select_related("comment")
        .first()
    )
    if in_flight is not None:
        return f"{comment_label(in_flight.comment)} is already being fixed."
    return None


def start_fix(
    ticket: models.Ticket, comments: list[models.PRComment], model: str
) -> models.CronRun:
    """Record a fix run for these comments and hand it to a detached worker.

    The run and its ``CommentFix`` rows are written in one transaction, so the tab
    never shows a run that is about no comment, nor a comment "being fixed" by no run.
    A fix run already in flight on the ticket is refused by the database
    (``one_running_on_demand_run_per_ticket_automation``) rather than by a check here,
    because two presses can race; the loser is told with ``FixAlreadyRunning`` instead
    of joining, since its comments are not the ones the running session was given.
    """
    from tracker.services import crons

    crons.reap_stale()
    try:
        with transaction.atomic():
            run = crons.start_run(
                models.CronRunTrigger.API,
                kind=models.CronRunKind.ON_DEMAND,
                ticket=ticket,
                automation=models.TicketPrompt.FIX_COMMENTS,
                model=model,
            )
            models.CommentFix.objects.bulk_create(
                [models.CommentFix(run=run, comment=comment) for comment in comments]
            )
    except IntegrityError as error:
        raise FixAlreadyRunning(FIX_ALREADY_RUNNING) from error
    crons.spawn_worker(run)
    return run


def hunk_tail(diff_hunk: str) -> str:
    """The last lines of a diff hunk: the ones the comment hangs off."""
    return "\n".join(diff_hunk.splitlines()[-HUNK_TAIL_LINES:])


def triage_guidance(judgement: dict | None) -> list[str]:
    """What the triage concluded about a comment, as lines of the prompt.

    Passed on as guidance, not orders: the triage was written unattended against the
    code as it stood then, and the session in front of the code now is better placed
    to judge.
    """
    if not isinstance(judgement, dict):
        return []
    lines = []
    verdict = str(judgement.get("verdict") or "")
    reason = str(judgement.get("verdict_reason") or "")
    if verdict or reason:
        said = " - ".join(part for part in (verdict, reason) if part)
        lines.append(f"   Triage verdict: {said}")
    plan = judgement.get("plan")
    if isinstance(plan, list) and plan:
        lines.append("   Triage plan:")
        lines += [f"     - {step}" for step in plan]
    return lines


def comment_block(
    index: int, comment: models.PRComment, judgement: dict | None
) -> list[str]:
    """One comment, with everything the session needs to find and judge it."""
    where = ""
    if comment.path:
        where = f" on {comment.path}" + (f":{comment.line}" if comment.line else "")
    lines = [
        f"{index}. {comment.kind} {comment.github_id} by {comment.author}{where}",
        f"   URL: {comment.url}",
        "   Comment:",
        *[f"   > {line}" for line in (comment.body.splitlines() or [""])],
    ]
    if comment.diff_hunk:
        lines += ["   Code it is about (end of the diff hunk):", "   ```diff"]
        lines += [f"   {line}" for line in hunk_tail(comment.diff_hunk).splitlines()]
        lines.append("   ```")
    lines += triage_guidance(judgement)
    return lines


def fix_prompt(
    pull_request: models.PullRequest,
    fixes: list[models.CommentFix],
    path: str,
) -> str:
    """Tell the session which comments to fix, and exactly how to finish each one.

    The steps are numbered because their order matters: the branch is confirmed before
    anything is written, every commit is made before the one push, and no reply is
    posted until that push has landed — a reply naming a commit nobody can fetch is
    worse than no reply. One commit per comment is what lets each reply name the commit
    that answers it, and a reviewer revert one fix without the others.

    The report is asked for twice, as triage's is (``triage.triage_prompt``): as a file
    at ``path`` and as the structured output, because either can go missing on its own.
    """
    repo = pull_request.repo
    number = pull_request.number
    judgements = triage.judgements_from_files([fix.comment for fix in fixes])
    lines = [
        f"Fix review comments on PR #{number} in {repo} "
        f"(branch `{pull_request.branch}`, {pull_request.url}).",
        "",
        "The comments to address:",
    ]
    for index, fix in enumerate(fixes, start=1):
        comment = fix.comment
        judgement = (
            comment.triage if comment.triage is not None else judgements.get(comment.id)
        )
        lines += comment_block(index, comment, judgement)
    lines += [
        "",
        "Any triage verdict or plan above was written earlier by another session. Treat "
        "it as guidance, not orders: the code in front of you decides.",
        "",
        "Do this, in order:",
        f"1. Run `git rev-parse --abbrev-ref HEAD`. If it is not `{pull_request.branch}`, "
        "stop: change nothing, and report every comment as failed with the branch you "
        "found.",
        "2. Run `git pull --ff-only` so you work on the branch as it is on GitHub. If it "
        "fails, stop and report every comment as failed with git's message.",
        "3. For each comment, decide whether the code should change. If no change is "
        "warranted, skip it: status skipped, no commit and NO reply on GitHub; say why "
        "in its summary.",
        "4. Make the fix. Run only the tests and linters for the files you touched, "
        "never a full test suite, with at most 2 CPUs.",
        "5. Make ONE COMMIT PER COMMENT. Stage only the files you changed for that "
        "comment (never `git add -A` or `git add .`), and reference the comment's URL "
        "in the commit message.",
        "6. After all commits, run `git push` (never with --force, -f, "
        "--force-with-lease or a + refspec). If the push fails, report every comment "
        "you committed for as failed with the push error, and post no replies.",
        "7. Reply on each fixed comment with the full 40-character commit SHA that "
        "fixed it:",
        f"   - review_comment: `gh api -X POST repos/{repo}/pulls/{number}/comments/"
        '<github id>/replies -f body="Fixed in <sha>: <one-line summary>" '
        "--jq .html_url` (it prints the reply's URL).",
        f"   - issue_comment or review: `gh pr comment {number} --repo {repo} --body "
        '"..."` with a body that quotes the first line of the comment with `> `, '
        "links to its URL, then says `Fixed in <sha>: <one-line summary>` (gh prints "
        "the new comment's URL).",
        "   Reply to no comment you skipped or failed.",
        f"8. Write the report JSON to {path} and return the same object as your "
        "structured output: one item per comment above, with comment_id (the GitHub "
        "id), status (fixed, skipped or failed), commit_sha, reply_url and a one or "
        "two sentence summary.",
    ]
    return "\n".join(lines)


def fix_system_prompt(
    ticket: models.Ticket, pull_request: models.PullRequest, directory: str
) -> str:
    """The grant, naming the PR, the ticket, the checkout and the branch it must stay on."""
    key = ticket.linear_identifier or f"#{ticket.id}"
    return FIX_SYSTEM_PROMPT.format(
        number=pull_request.number,
        repo=pull_request.repo,
        ticket=f"{key} ({ticket.title})",
        directory=directory,
        branch=pull_request.branch,
    )


def parse_report(payload) -> list[dict] | None:
    """The items of one report, or ``None`` when ``payload`` is not a report.

    The run is unattended, so the payload is whatever a model chose to emit; only an
    object with a list of items is one, and items that are not objects are dropped.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return None
    return [item for item in payload["items"] if isinstance(item, dict)]


def read_report(session: models.Session, result: ClaudeResult) -> list[dict]:
    """What the session said about each comment, from whichever answer survived.

    The structured output first, then the file the prompt asked for (as
    ``triage.read_analysis`` does). Neither surviving is an empty report, which leaves
    every comment unreported — and so failed — rather than guessed at.
    """
    items = parse_report(result.structured)
    if items is not None:
        return items
    try:
        written = json.loads(Path(report_path(session)).read_text())
    except OSError, ValueError:
        return []
    return parse_report(written) or []


def fail_fixes(fixes: list[models.CommentFix], reason: str) -> None:
    """Mark every fix in a run failed, with the one reason none of them happened."""
    for fix in fixes:
        fix.status = models.CommentFixStatus.FAILED
        fix.note = reason
        fix.save(update_fields=["status", "note", "updated_at"])


def as_github_id(value) -> int | None:
    """A reported ``comment_id`` as an integer, however the model spelled it."""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def apply_report(fixes: list[models.CommentFix], items: list[dict]) -> None:
    """Write what the session reported onto each fix, matched by GitHub id.

    A comment the session said nothing about is failed rather than left ``running``:
    the run is over, and "running" would promise an answer that is never coming. A
    status outside the three the schema allows is read as ``failed`` for the same
    reason — an outcome nobody can interpret is not a fix.
    """
    reported = {}
    for item in items:
        github_id = as_github_id(item.get("comment_id"))
        if github_id is not None:
            reported.setdefault(github_id, item)
    allowed = {
        models.CommentFixStatus.FIXED,
        models.CommentFixStatus.SKIPPED,
        models.CommentFixStatus.FAILED,
    }
    for fix in fixes:
        item = reported.get(fix.comment.github_id)
        if item is None:
            fix.status = models.CommentFixStatus.FAILED
            fix.note = "The session did not report on this comment."
        else:
            status = str(item.get("status") or "")
            fix.status = status if status in allowed else models.CommentFixStatus.FAILED
            fix.commit_sha = str(item.get("commit_sha") or "")[:64]
            fix.reply_url = str(item.get("reply_url") or "")
            fix.note = str(item.get("summary") or "")
        fix.save(update_fields=["status", "commit_sha", "reply_url", "note", "updated_at"])


def record_cannot_start(
    run: models.CronRun, pull_request: models.PullRequest, reason: str
) -> models.Alert:
    """Say that the fix could not start, on the run, the ticket and the PR at once.

    The press was checked, but a person keeps working in that checkout, and a branch
    switched or a worktree removed between the press and the worker would have the
    session commit to the wrong place. Nothing is started, and the reason goes where
    the tab (``on_demand.problems``) and the alerts page both find it.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=run.ticket,
        pull_request=pull_request,
        message=f"Could not fix comments on PR #{pull_request.number}: {reason}",
    )


def refresh_comments(pull_request: models.PullRequest) -> None:
    """Re-read the PR's conversation, so the replies just posted are stored.

    A card reads as answered once its thread ends in the user's own comment, and the
    replies this run posted are exactly that; without a re-read they stay invisible
    until something else reads the PR. Best effort: the fixes are already recorded,
    and GitHub being unreachable now is no reason to call the run a failure.
    """
    try:
        pull_requests.store_comments(github.GhClient(), pull_request)
    except github.GitHubError, OSError:
        pass


def fix_on_demand(run: models.CronRun) -> list[models.Session]:
    """Fix the comments this run was asked about, in one session, and record each outcome.

    The worker's step (``crons.ON_DEMAND_STEPS``). The checkout is checked again first
    (``checkout_problem``); a checkout that moved since the press fails every fix and
    starts nothing. Otherwise one session gets every comment, because they are on one
    branch and the one push at the end has to carry all of their commits.

    As with every managed run, the session row is written before the process starts.
    A session that dies fails every fix with its reason, since nothing it may have
    done can be trusted to have been pushed; one that finishes has its report written
    onto the fixes it names.
    """
    ticket = run.ticket
    fixes = list(
        run.comment_fixes.select_related("comment__pull_request").order_by("comment_id")
    )
    if ticket is None or not fixes:
        return []
    pull_request = fixes[0].comment.pull_request
    problem = checkout_problem(ticket, pull_request)
    if problem is not None:
        fail_fixes(fixes, problem)
        record_cannot_start(run, pull_request, problem)
        return []
    directory = ticket.working_directory
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.COMMENT_FIX,
        directory=directory,
        model=run.model or DEFAULT_FIX_MODEL,
        effort=FIX_EFFORT,
        ticket=ticket,
        cron_run=run,
    )
    result = ClaudeRunner(settings.CLAUDE_BIN).run(
        ClaudeRequest(
            prompt=fix_prompt(pull_request, fixes, report_path(session)),
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            permission_mode=FIX_PERMISSION_MODE,
            add_dirs=(str(fix_dir()),),
            json_schema=FIX_SCHEMA,
            allowed_tools=FIX_ALLOWED_TOOLS,
            disallowed_tools=FIX_DISALLOWED_TOOLS,
            append_system_prompt=fix_system_prompt(ticket, pull_request, directory),
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
            env=FIX_ENV,
        )
    )
    if not result.ok:
        message = (
            f"Fixing comments on PR #{pull_request.number} failed: "
            f"{sessions.failure_reason(result)}"
        )
        sessions.record_failure(
            session, result, ticket=ticket, pull_request=pull_request, message=message
        )
        fail_fixes(fixes, message)
        return [session]
    apply_report(fixes, read_report(session, result))
    sessions.finish_session(session, last_message=result.result_text)
    refresh_comments(pull_request)
    return [session]
