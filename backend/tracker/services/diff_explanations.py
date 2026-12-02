"""Diff explanations: a headless ``/explain-diff-html`` session per pull request, kept current.

A pull request that is still moving is hard to review from its diff alone: every push
changes what there is to understand, and the explanation a person read yesterday may
describe code that is no longer there. So a person turns on a ticket's explain-diff
schedule, and when it falls due GitHub is asked about each of the ticket's open pull
requests. When the branch has moved since the last explanation, a Claude Code session
writes a fresh one; when it has not, nothing is started, because an explanation of the
same commit is the same explanation.

The session runs in the working copy configured for that PR's repository, because the
skill explains a change against the code around it, and the wrong checkout explains the
wrong system.

The same run also works through the commit ranges people asked to have explained (see
``commit_ranges``): the same skill, the same fence, the same kind of session, pointed
at ``git diff base..head`` instead of the whole PR. They ride on the minute's tick
rather than a clock of their own because a person pressed a button and is waiting, and
one allowance should cover every explanation session a minute can start.
"""

from pathlib import Path

from django.conf import settings
from django.utils import timezone

from tracker import models
from tracker.integrations import github
from tracker.integrations.claude_runner import (
    LINEAR_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import automations, commit_ranges, sessions
from tracker.services import pull_requests as pull_request_service

EXPLAIN_MODEL = "opus"
EXPLAIN_EFFORT = "medium"

EXPLAIN_SKILL = "/explain-diff-html"
"""The skill that does the explaining; the session is only the thing that starts it."""

EXPLAIN_SCRATCH_DIR = "/tmp"
"""Where the skill falls back to when it wants somewhere to put a draft."""

EXPLANATIONS_DIR_NAME = "explanations"
"""The folder under ``CRON_WORK_DIR`` that holds one HTML file per explanation run."""

EXPLAIN_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "Write",
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(gh repo view:*)",
    "Bash(git fetch:*)",
    "Bash(git show:*)",
    "Bash(git log:*)",
    "Bash(git diff:*)",
    "Bash(git rev-parse:*)",
    "Bash(rg:*)",
    "Bash(grep:*)",
    "Bash(ls:*)",
)
"""Everything an explanation run is allowed to touch.

The job is to read: the diff, and enough of the code around it to explain what the
change does to the system it lands in. ``git fetch`` and ``git show`` are here for the
same reason as in a triage — the checkout is very likely parked on another branch, so
the PR's own code can only be read out of the fetched ref. ``gh api`` is not: the diff
and the PR's description are all this skill reads from GitHub, and ``gh pr view``/
``diff`` already answer both. ``Write`` stays, and only for the one HTML file the run
is asked for; the deny list and the system prompt are what keep it pointed there.
"""

EXPLAIN_DISALLOWED_TOOLS = (
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh api -X:*)",
    "Bash(gh api --method:*)",
    "Bash(gh api graphql:*)",
    "Bash(gh api -f:*)",
    "Bash(gh api -F:*)",
    "Bash(gh api --input:*)",
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git stash:*)",
    "Bash(git rebase:*)",
    "Bash(git reset:*)",
    *LINEAR_WRITE_TOOLS,
)
"""Every way an explanation run could say something on GitHub or disturb the checkout.

The run is unattended under ``--permission-prompts none``, which denies silently, so an
omission here is permission rather than a question to a human. The list is the triage
deny list on purpose: both runs read a PR in a checkout a person is standing in, and
both must leave GitHub and the working tree exactly as they found them. An explanation
has even less reason than a triage to write anywhere but its own file, so ``Edit`` is
shut with the rest. The list is named rather than inlined so a reader can audit it
against §6 at a glance.
"""

EXPLAIN_SYSTEM_PROMPT = (
    "Automated run from task-tracking. READ-ONLY on GitHub and Linear: never post a "
    "comment or a review, never create, update or archive anything. "
    "The checkout may not be on the PR branch: git fetch origin <branch> and read with "
    "git show origin/<branch>:<path> or gh pr diff. Never check the branch out. "
    "Write only the one HTML file you are asked for, at exactly {path}. "
    "Never write inside the repository. Never run a test suite."
)
"""The same rules as the deny list, in words the model itself reads.

As with triage, the fence is explained so the model does not walk into it: a blocked
``git checkout`` otherwise reads as a dead end rather than a redirection to ``git
show``. What the deny list cannot say is where the one file goes, so the path is named
here as well as in the prompt; the skill's own habit is ``/tmp``, and a file there is
one the tracker would never find.
"""

EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "html_path": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["html_path", "summary"],
}
"""What the run has to hand back.

The explanation itself is a file on disk, so the only thing the cron needs from the
process is where it landed — plus a sentence to show on the sessions page without
opening the HTML.
"""


def explanations_dir() -> Path:
    """The directory explanations are written into, created if it is not there yet.

    It lives under ``CRON_WORK_DIR`` because the cron owns that place: the checkout is
    what the explanation reads and must not touch, and ``/tmp`` is where the skill
    falls back when it is given nowhere better, which a reboot empties.
    """
    directory = Path(settings.CRON_WORK_DIR) / EXPLANATIONS_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def explanation_path(pull_request: models.PullRequest, session: models.Session) -> str:
    """Where one run is asked to write its explanation.

    The skill insists the name starts with today's date, so it does. The rest names the
    PR a person would look for — the repository, with its slash made safe for a file
    name, and the number — and ends in the session, so a later run about the same PR
    can never be credited with the previous run's file, and the file read back is
    provably the one this run was told to write.
    """
    repo = pull_request.repo.replace("/", "-")
    name = (
        f"{timezone.localdate().isoformat()}-explanation-{repo}-pr{pull_request.number}-"
        f"{session.session_id}.html"
    )
    return str(explanations_dir() / name)


def explain_prompt(pull_request: models.PullRequest, path: str) -> str:
    """Point the skill at one pull request, and at the one file it may write.

    The PR is named the way GitHub names it — number, repository, branch — and with the
    head commit this run is explaining, so the explanation is of that commit even if a
    push lands mid-run. The skill picks its own file name by default, and the tracker
    could not find one it chose, so the path is given exactly and asked for back as the
    structured output.
    """
    return (
        f"{EXPLAIN_SKILL} for PR #{pull_request.number} in {pull_request.repo} "
        f"(branch {pull_request.branch}, head {pull_request.head_sha}).\n"
        f"The checkout may be on another branch: run git fetch origin "
        f"{pull_request.branch}, then read the change with git show or gh pr diff "
        f"{pull_request.number} --repo {pull_request.repo}. Never check the branch out.\n"
        f"Write the single HTML file to exactly {path} and return "
        f'{{"html_path": "{path}", "summary": "<one sentence>"}} as your structured '
        f"output. Do not post anything."
    )


def range_explanation_path(
    explanation: models.CommitRangeExplanation, session: models.Session
) -> str:
    """Where one run is asked to write its explanation of a commit range.

    Named like a whole-PR explanation — the date the skill insists on, the repository,
    the PR — plus both ends of the range, short, so a person scanning the folder can
    tell which slice a file explains; and the session last, for the same reason as
    ``explanation_path``: the file read back is provably this run's.
    """
    pull_request = explanation.pull_request
    repo = pull_request.repo.replace("/", "-")
    name = (
        f"{timezone.localdate().isoformat()}-explanation-{repo}-pr{pull_request.number}-"
        f"{commit_ranges.short(explanation.base_sha)}-"
        f"{commit_ranges.short(explanation.head_sha)}-{session.session_id}.html"
    )
    return str(explanations_dir() / name)


def range_prompt(explanation: models.CommitRangeExplanation, path: str) -> str:
    """Point the skill at one slice of a PR's history, and at the one file it may write.

    The whole point of a range is that it is *not* the PR, so the prompt says so twice:
    the diff to read is ``git diff base..head`` and nothing else, and ``gh pr diff`` —
    the skill's usual source, which prints the whole PR — is named as the wrong one.
    Both commits are on the PR's branch (the endpoint checked), so fetching the branch
    is all it takes to have them in a checkout parked elsewhere.
    """
    pull_request = explanation.pull_request
    base, head = explanation.base_sha, explanation.head_sha
    return (
        f"{EXPLAIN_SKILL} for the commits {base}..{head} of PR #{pull_request.number} "
        f"in {pull_request.repo} (branch {pull_request.branch}).\n"
        f"Explain ONLY the change between these two commits, not the whole PR. The "
        f"checkout may be on another branch: run git fetch origin {pull_request.branch}, "
        f"then read the change with git diff {base}..{head} and git log {base}..{head}, "
        f"and the code around it with git show {head}:<path>. Do not use gh pr diff: it "
        f"shows the whole PR. Never check the branch out.\n"
        f"Write the single HTML file to exactly {path} and return "
        f'{{"html_path": "{path}", "summary": "<one sentence>"}} as your structured '
        f"output. Do not post anything."
    )


def explain_system_prompt(path: str) -> str:
    """The read-only rule, naming the one file this run may write."""
    return EXPLAIN_SYSTEM_PROMPT.format(path=path)


def pending_ranges():
    """The commit ranges waiting for a session, oldest request first.

    Oldest first for the same reason due schedules are taken longest overdue first: when
    a run's allowance is spent, what is left over is what was asked for most recently,
    so nobody's request is starved by a stream of newer ones.
    """
    return models.CommitRangeExplanation.objects.filter(
        status=models.CommitRangeExplanationStatus.PENDING
    ).select_related("pull_request", "pull_request__ticket").order_by("created_at", "id")


def work_due(now) -> bool:
    """Whether the minute's tick owes any explanation right now.

    Either a ticket's explain-diff schedule has fallen due or a person has asked for a
    range. A pending range does not wait for any schedule — asking is the request — and
    its ticket does not need one turned on.

    A range still marked ``running`` counts too. This is only asked when no scheduled
    run is working — the tick joins one in flight before it asks, and a run asks before
    it starts anything — so such a range belonged to a worker that died, and a run is
    owed to close it out (``abandon_running_ranges``). Otherwise, with nothing else due,
    it would read "Explaining…" until some unrelated schedule happened to fire.
    """
    return (
        bool(automations.due(models.Automation.EXPLAIN_DIFF, now))
        or models.CommitRangeExplanation.objects.filter(
            status__in=[
                models.CommitRangeExplanationStatus.PENDING,
                models.CommitRangeExplanationStatus.RUNNING,
            ]
        ).exists()
    )


def fail_range(explanation: models.CommitRangeExplanation, error: str) -> None:
    """Close one range out as failed, with the reason a person will see on its button."""
    explanation.status = models.CommitRangeExplanationStatus.FAILED
    explanation.error = error
    explanation.save(update_fields=["status", "error", "updated_at"])


def stand_down(run: models.CronRun) -> None:
    """Settle the due work of a run whose explain step stood down before it began.

    Due schedules are given their turn, so they wait for their next slot. Pending
    ranges have no slot to wait for, and one left pending would start this same empty
    run — and this same alert — every minute until the config is fixed; so they are
    failed with a pointer to the run's alert, and asking again once it is fixed is the
    retry.
    """
    automations.advance_due(models.Automation.EXPLAIN_DIFF)
    for explanation in pending_ranges():
        fail_range(
            explanation,
            f"The run could not start explanation sessions; see the alerts of cron run "
            f"{run.id}.",
        )


def abandon_running_ranges() -> list[models.CommitRangeExplanation]:
    """Fail every range still marked ``running``, before this run starts any of its own.

    Scheduled runs are single-flight, so at the start of one no other is working:
    a range that still says ``running`` belonged to a run whose worker died or was
    reaped, and nothing will ever finish it. Left alone it would show "Explaining…"
    for ever and, being neither pending nor failed, could not even be retried.
    """
    abandoned = list(
        models.CommitRangeExplanation.objects.filter(
            status=models.CommitRangeExplanationStatus.RUNNING
        )
    )
    for explanation in abandoned:
        fail_range(explanation, "The run explaining this range stopped before it finished.")
    return abandoned


def no_checkout(run: models.CronRun, pull_request: models.PullRequest) -> models.Alert:
    """Record that a pull request has no working copy to be explained in.

    Turning the schedule on is a request a person made, as pressing the button is, so
    passing the PR over in silence would leave them waiting for an explanation that can
    never come; the alert names the setting they have to fill in.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=(
            f"Could not explain PR #{pull_request.number}: REPO_DIRS has no checkout "
            f"for {pull_request.repo}."
        ),
    )


def no_range_checkout(
    run: models.CronRun, explanation: models.CommitRangeExplanation
) -> models.Alert:
    """Record that a range was asked for in a repository with no working copy.

    The range is failed with the same sentence, so the button that asked for it says
    why instead of spinning; the alert is what reaches a person who was not looking.
    """
    pull_request = explanation.pull_request
    message = (
        f"Could not explain commits {commit_ranges.short(explanation.base_sha)}.."
        f"{commit_ranges.short(explanation.head_sha)} of PR #{pull_request.number}: "
        f"REPO_DIRS has no checkout for {pull_request.repo}."
    )
    fail_range(explanation, message)
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=message,
    )


def is_explained(pull_request: models.PullRequest) -> bool:
    """Whether the PR already has an explanation of the commit it is on now.

    This is the idempotency of the schedule. It fires again and again over the same
    pull requests, and an explanation is an expensive session, so "needs explaining" has
    to mean "the head moved since the last explanation", not "the slot came round". The
    explanation remembers the commit it was written for (``DiffExplanation.head_sha``),
    so the same code is never explained twice however often the schedule fires. The row
    is read fresh rather than through the reverse accessor, because a cached "no
    explanation" would outlive the run that wrote one.
    """
    return models.DiffExplanation.objects.filter(
        pull_request=pull_request, head_sha=pull_request.head_sha
    ).exists()


def fail_check(
    run: models.CronRun, pull_request: models.PullRequest, error: Exception
) -> models.Alert:
    """Record that GitHub could not say what became of one PR, so the rest still run.

    One PR ``gh`` cannot describe — deleted, renamed, a repo access that lapsed — must
    not cost every other PR its turn, so the failure is caught per PR and
    becomes an alert naming it. The alert quotes ``gh``, because it is the only thing
    that knows what went wrong.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=f"Could not check PR #{pull_request.number} for a new diff: {error}",
    )


def record_failure(
    pull_request: models.PullRequest,
    session: models.Session,
    result: ClaudeResult,
) -> models.Alert:
    """Close out a dead explanation run and tell a human about it, as a triage does.

    Nothing is stored about the explanation: a run that died may have written half a
    file, and the explanation already on the PR — if any — is still the last one that
    finished. Leaving it untouched is also what makes this a retry: its ``head_sha``
    still differs from the PR's, so the next time the schedule fires it is explained
    again.
    """
    return sessions.record_failure(
        session,
        result,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=(
            f"Explanation of PR #{pull_request.number} failed: "
            f"{sessions.failure_reason(result)}"
        ),
    )


def written_html(structured, asked_path: str) -> str | None:
    """Where the run actually left its explanation, if it left one at all.

    The path the run reports is preferred, because the skill is the only thing that
    knows what it wrote. A run that stays silent is fallen back on the path it was
    told to use, but only if a file is really there: a pointer to nothing would make
    the PR row offer a link that 404s.
    """
    structured = structured if isinstance(structured, dict) else {}
    reported = structured.get("html_path")
    if isinstance(reported, str) and reported:
        return reported
    if Path(asked_path).is_file():
        return asked_path
    return None


def record_explanation(
    pull_request: models.PullRequest,
    session: models.Session,
    result: ClaudeResult,
    *,
    head_sha: str,
    asked_path: str,
) -> models.DiffExplanation | None:
    """Write down what one finished run produced: its explanation, and its closing state.

    ``head_sha`` is the commit the run was pointed at, read before it started: a push
    that lands mid-run moves the PR's head, and crediting the explanation with the new
    commit would mark code nobody explained as explained. A PR keeps one explanation,
    so a later run replaces the pointer instead of leaving a reader to choose.

    A run that did not end cleanly produced nothing to write down, so it is recorded as
    a failure instead — and only as a failure, never as both. A run that ended cleanly
    but left no file is closed as finished with nothing stored, so the next time the
    schedule fires it is tried again.
    """
    if not result.ok:
        record_failure(pull_request, session, result)
        return None
    structured = result.structured if isinstance(result.structured, dict) else {}
    html_path = written_html(structured, asked_path)
    explanation = None
    if html_path is not None:
        explanation, _created = models.DiffExplanation.objects.update_or_create(
            pull_request=pull_request,
            defaults={"html_path": html_path, "head_sha": head_sha, "session": session},
        )
    sessions.finish_session(
        session,
        last_message=result.result_text,
        summary=str(structured.get("summary") or ""),
    )
    return explanation


def record_range_explanation(
    explanation: models.CommitRangeExplanation,
    session: models.Session,
    result: ClaudeResult,
    *,
    asked_path: str,
) -> models.CommitRangeExplanation:
    """Write down what one finished range run produced, as ``record_explanation`` does.

    A dead run is recorded as a failure in the one shared way — the session reads
    ``failed`` and a ``cron_error`` carries it — and the range is failed with the same
    reason, so its button offers a retry. A run that ended cleanly but left no file is
    different from the whole-PR case: there, the schedule's next slot tries again by itself,
    but a range has no next check, so it is failed too, without an alert (the session
    finished; it just had nothing to show) so that a person can ask again.
    """
    pull_request = explanation.pull_request
    if not result.ok:
        reason = sessions.failure_reason(result)
        sessions.record_failure(
            session,
            result,
            ticket=pull_request.ticket,
            pull_request=pull_request,
            message=(
                f"Explanation of commits {commit_ranges.short(explanation.base_sha)}.."
                f"{commit_ranges.short(explanation.head_sha)} of PR "
                f"#{pull_request.number} failed: {reason}"
            ),
        )
        fail_range(explanation, reason)
        return explanation
    structured = result.structured if isinstance(result.structured, dict) else {}
    html_path = written_html(structured, asked_path)
    sessions.finish_session(
        session,
        last_message=result.result_text,
        summary=str(structured.get("summary") or ""),
    )
    if html_path is None:
        fail_range(explanation, "The run finished without writing an explanation.")
        return explanation
    explanation.status = models.CommitRangeExplanationStatus.DONE
    explanation.html_path = html_path
    explanation.error = ""
    explanation.save(update_fields=["status", "html_path", "error", "updated_at"])
    return explanation


def start_session(
    run: models.CronRun, pull_request: models.PullRequest, directory: str
) -> models.Session:
    """The managed session row for one explanation, written before its process starts.

    ``directory`` is the repository's configured checkout; a pull request whose ticket
    was pointed at its own worktree is explained from there instead.
    """
    return sessions.create_managed_session(
        purpose=models.SessionPurpose.DIFF_EXPLANATION,
        directory=sessions.directory_for(pull_request.ticket, directory),
        model=EXPLAIN_MODEL,
        effort=EXPLAIN_EFFORT,
        ticket=pull_request.ticket,
        cron_run=run,
    )


def run_session(
    runner: ClaudeRunner, session: models.Session, *, prompt: str, path: str
) -> ClaudeResult:
    """Run one explanation session under the explain fence, writing only ``path``.

    Whole-PR and range explanations differ only in what the prompt points at; the
    tools, the deny list, the system prompt and the directories granted are the same,
    and are kept in one place so the two can never drift apart on what is allowed.
    """
    return runner.run(
        ClaudeRequest(
            prompt=prompt,
            cwd=session.directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            add_dirs=(str(explanations_dir()), EXPLAIN_SCRATCH_DIR),
            json_schema=EXPLAIN_SCHEMA,
            allowed_tools=EXPLAIN_ALLOWED_TOOLS,
            disallowed_tools=EXPLAIN_DISALLOWED_TOOLS,
            append_system_prompt=explain_system_prompt(path),
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )


def explain_pull_request(
    run: models.CronRun,
    runner: ClaudeRunner,
    pull_request: models.PullRequest,
    directory: str,
) -> models.Session:
    """Run one explanation session for the commit a pull request is on now.

    As with briefs and triage, the session row is written before the process is
    started, and linked to the PR's ticket so the sessions page can say what it is for.
    """
    # Read before the run, because what this session explains is the commit it
    # was pointed at; a push landing mid-run was never in front of it.
    head_sha = pull_request.head_sha
    session = start_session(run, pull_request, directory)
    path = explanation_path(pull_request, session)
    result = run_session(
        runner, session, prompt=explain_prompt(pull_request, path), path=path
    )
    record_explanation(pull_request, session, result, head_sha=head_sha, asked_path=path)
    return session


def explain_ranges(run: models.CronRun, runner: ClaudeRunner) -> list[models.Session]:
    """Explain the pending commit ranges, oldest request first, within the allowance.

    A range needs no schedule — asking for it was the request — only a checkout of its
    repository. One without is failed and alerted rather than left
    pending, where it would start an empty run every minute. The row is marked
    ``running`` with its session before the process starts, so the UI can say
    "Explaining…" and a run that dies mid-way leaves a row ``abandon_running_ranges``
    can find. A range that does not fit the allowance stays pending for the next minute.
    """
    started = []
    for explanation in pending_ranges():
        if sessions.remaining_session_budget(run) <= 0:
            break
        pull_request = explanation.pull_request
        directory = settings.REPO_DIRS.get(pull_request.repo)
        if not directory:
            no_range_checkout(run, explanation)
            continue
        session = start_session(run, pull_request, directory)
        explanation.status = models.CommitRangeExplanationStatus.RUNNING
        explanation.session = session
        explanation.error = ""
        explanation.save(update_fields=["status", "session", "error", "updated_at"])
        path = range_explanation_path(explanation, session)
        result = run_session(
            runner, session, prompt=range_prompt(explanation, path), path=path
        )
        record_range_explanation(explanation, session, result, asked_path=path)
        started.append(session)
    return started


def explain_ticket(
    run: models.CronRun,
    ticket: models.Ticket,
    runner: ClaudeRunner,
    client: github.GhClient,
    *,
    again: bool,
) -> tuple[list[models.Session], int]:
    """Explain the open pull requests of one ticket, at the commit each is on now.

    Returns the sessions started, and how many of the ticket's PRs were left unlooked
    at because the run's session allowance was spent.

    GitHub is asked about each PR first, because the stored row is only as fresh as the
    last time something asked; what it says is written onto the row. A PR merged or
    closed since then is not explained: its diff is final, and whatever explanation it
    has already describes it. A PR whose repository has no configured working copy, or
    that ``gh`` cannot describe, says why in an alert and the rest still get their turn.

    ``again`` is the difference between the clock and a person. The clock passes over a
    PR whose explanation already describes its head (``is_explained``), which is what
    makes a schedule cheap to leave on. A person who asks wants it written, whether or
    not the head has moved.
    """
    waiting = list(
        ticket.pull_requests.filter(state=models.PullRequestState.OPEN).select_related(
            "ticket"
        )
    )
    started = []
    for index, pull_request in enumerate(waiting):
        directory = settings.REPO_DIRS.get(pull_request.repo)
        if not directory:
            no_checkout(run, pull_request)
            continue
        try:
            pull_request_service.refresh(client, pull_request)
        except github.GitHubError as error:
            fail_check(run, pull_request, error)
            continue
        if pull_request.state != models.PullRequestState.OPEN:
            continue
        if not again and is_explained(pull_request):
            continue
        if sessions.remaining_session_budget(run) <= 0:
            return started, len(waiting) - index
        started.append(explain_pull_request(run, runner, pull_request, directory))
    return started, 0


def explain_scheduled(run: models.CronRun) -> list[models.Session]:
    """Explain what the minute's tick owes: asked-for commit ranges, then due tickets.

    The commit ranges people asked for go first (``explain_ranges``), from the same
    allowance: a range is a button somebody just pressed and is watching, where a
    schedule is a standing request that the next minute serves as well as this one.

    Then each ticket whose explain-diff schedule has fallen due is looked at once and
    waits for its next slot (``automations.advance``), whether or not anything needed
    explaining — "the branch has not moved" is the usual answer. A ticket the run could
    not finish because its allowance ran out is left due instead, so the next minute's
    tick takes it up again; the PRs already explained cost it nothing, since their
    explanations now describe their heads. The work is deferred, never dropped.

    A ticket a person is having explained by hand at this moment is given its turn
    without being looked at: two sessions over the same commit would pay twice for one
    explanation.
    """
    runner = ClaudeRunner(settings.CLAUDE_BIN)
    client = github.GhClient()
    abandon_running_ranges()
    started = explain_ranges(run, runner)
    for schedule in automations.due(models.Automation.EXPLAIN_DIFF, timezone.now()):
        if automations.running_on_demand(schedule.ticket, models.Automation.EXPLAIN_DIFF):
            automations.advance(schedule)
            continue
        sessions_started, left = explain_ticket(
            run, schedule.ticket, runner, client, again=False
        )
        started += sessions_started
        if not left:
            automations.advance(schedule)
    return started


def explain_on_demand(run: models.CronRun) -> list[models.Session]:
    """Explain the open pull requests of the one ticket a person asked about.

    Nothing that makes the clock leave a PR alone applies, because asking was the
    request: the ticket's explain-diff schedule, and whether its head has moved since
    the last explanation — a person who asks again wants it written again. Otherwise
    this is what the schedule does (``explain_ticket``). A run a person asked for has
    no next minute to leave work to, so PRs left over when the allowance ran out are
    said in an alert.
    """
    ticket = run.ticket
    if ticket is None:
        return []
    started, left = explain_ticket(
        run,
        ticket,
        ClaudeRunner(settings.CLAUDE_BIN),
        github.GhClient(),
        again=True,
    )
    if left:
        sessions.record_allowance_spent(run, ticket=ticket, left=left, noun="pull request")
    return started


def latest_for_ticket(ticket: models.Ticket) -> models.DiffExplanation | None:
    """The newest explanation among a ticket's pull requests, if any has one.

    An explanation is of a pull request, and a pull request is work on a ticket, so a
    ticket's explanations are the ones its pull requests carry. Nothing is copied onto
    the ticket: a PR a person re-links to another ticket takes its explanation with
    it, which a second pointer could only get wrong. Newest means last written, since
    a run replaces its PR's explanation and moves ``updated_at``.
    """
    return (
        models.DiffExplanation.objects.filter(pull_request__ticket=ticket)
        .select_related("pull_request")
        .order_by("-updated_at", "-id")
        .first()
    )
