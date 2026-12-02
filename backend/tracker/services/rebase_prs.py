"""The nightly rebase: every open PR of ``GITHUB_USER`` brought up to date with ``main``.

A run of kind ``rebase_prs`` walks ``GITHUB_REPOS`` and, in each, the open pull requests
``GITHUB_USER`` has there, strictly one at a time. Two sessions at once would fight over
the same repository's refs and could not be followed by a person reading the run
afterwards, so nothing here is ever parallel.

Most PRs need nothing, and that is found out by ``git`` rather than paid for: ``main``
and the branch are fetched, and a branch that already contains ``main`` is up to date.
A draft, or a PR stacked on another branch rather than on ``main``, is skipped outright.

A branch that is behind gets one headless Claude Code session, in a temporary detached
worktree of its own under ``CRON_WORK_DIR`` so the checkout a person works in is never
moved. The session rebases, resolves every conflict itself, and force-pushes with a
lease pinned to the commit that was fetched. Its word is not taken for the outcome: the
branch is fetched again afterwards, and only a branch that now contains ``main`` counts
as rebased. Anything else becomes a ``pr_rebase_failed`` alert quoting the session.

``CRON_MAX_SESSIONS_PER_RUN`` does not apply here. The run is a nightly sweep a person
turned on to have every PR rebased, and a PR left over would only be rebased a day
later; the sessions are sequential, so the run never has more than one in flight, and
each still runs under ``--max-budget-usd`` and the session timeout.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

from tracker import models
from tracker.integrations import git, github
from tracker.integrations.claude_runner import (
    LINEAR_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import sessions

REBASE_MODEL = "opus"
REBASE_EFFORT = "high"
REBASE_PERMISSION_MODE = "acceptEdits"
"""The session edits files to resolve conflicts, inside its own throwaway worktree."""

REBASE_DIR_NAME = "rebase"
"""The folder under ``CRON_WORK_DIR`` holding the temporary worktrees and the results."""

RESULTS_DIR_NAME = "results"
"""Under ``REBASE_DIR_NAME``: one result file per rebase session. A worktree is named
``<owner>__<repo>-<number>``, so it can never be called this."""

MAX_CHECK_CPUS = 2
"""The most CPUs a session's checks may use; a laptop at 3 AM is still somebody's."""

REBASED = "rebased"
UP_TO_DATE = "up to date"
SKIPPED = "skipped"
FAILED = "failed"

REBASE_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "MultiEdit",
    "Write",
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git rev-parse:*)",
    "Bash(git merge-base:*)",
    "Bash(git ls-files:*)",
    "Bash(git fetch:*)",
    "Bash(git rebase:*)",
    "Bash(git add:*)",
    "Bash(git rm:*)",
    "Bash(git checkout --ours:*)",
    "Bash(git checkout --theirs:*)",
    "Bash(git restore:*)",
    "Bash(git commit:*)",
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(gh repo view:*)",
    "Bash(rg:*)",
    "Bash(grep:*)",
    "Bash(ls:*)",
    "Bash(fd:*)",
    # Quick checks of the files a conflict touched, and the formatters a hook may ask
    # for. Each is one tool, never a script runner that could run anything.
    "Bash(go build:*)",
    "Bash(go vet:*)",
    "Bash(go test:*)",
    "Bash(gofmt:*)",
    "Bash(pnpm exec tsc:*)",
    "Bash(pnpm exec eslint:*)",
    "Bash(pnpm exec prettier:*)",
    "Bash(uv run pytest:*)",
    "Bash(uv run ruff:*)",
)
"""Everything a rebase session may do, apart from its one push (``allowed_tools``).

The job is a rebase: read both sides of a conflict, edit the file, stage it and carry
on. ``git commit`` is here for one case only — a push hook that fails because of the
rebase, whose fix has to land as a commit — and the system prompt says so. The read
commands are the ones every other session gets. Anything not listed is denied, since
nobody is there to approve it.
"""

REBASE_DISALLOWED_TOOLS = (
    "NotebookEdit",
    "Bash(git push --force :*)",
    "Bash(git push -f:*)",
    "Bash(git push --no-verify:*)",
    "Bash(git push --delete:*)",
    "Bash(git push -d:*)",
    "Bash(git push --mirror:*)",
    "Bash(git push --all:*)",
    "Bash(git push --tags:*)",
    "Bash(git push origin:*)",
    "Bash(git commit --no-verify:*)",
    "Bash(git commit -n:*)",
    "Bash(git commit --amend:*)",
    "Bash(git rebase --abort:*)",
    "Bash(git rebase --skip:*)",
    "Bash(git rebase --quit:*)",
    "Bash(git rebase -i:*)",
    "Bash(git rebase --interactive:*)",
    "Bash(git rebase --onto:*)",
    "Bash(git rebase --root:*)",
    "Bash(git rebase --exec:*)",
    "Bash(git rebase -x:*)",
    "Bash(git reset:*)",
    "Bash(git switch:*)",
    "Bash(git stash:*)",
    "Bash(git branch:*)",
    "Bash(git worktree:*)",
    "Bash(git clean:*)",
    "Bash(git merge:*)",
    "Bash(git update-ref:*)",
    "Bash(git filter-branch:*)",
    "Bash(git config:*)",
    "Bash(git -c:*)",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh pr edit:*)",
    "Bash(gh pr ready:*)",
    "Bash(gh api:*)",
    *LINEAR_WRITE_TOOLS,
)
"""Every way a rebase session could lose the PR's work or reach past its one branch.

Deny beats allow, so these close the dangerous corners of the commands allowed above:
a plain force-push or one without hooks, an abort or a skip (a skipped commit is a
dropped one), an interactive rebase (squash, reword), a reset, an amend, and anything
that would move a branch or a worktree other than the throwaway one the session is
in. ``git config`` and ``git -c`` are shut because ``core.hooksPath`` is a way round the
hooks. GitHub is read-only apart from the push, as for every other session.
"""

REBASE_SYSTEM_PROMPT = (
    "Automated nightly rebase from task-tracking, in a temporary detached worktree made "
    "for this one pull request. READ-ONLY on GitHub and Linear: never comment on, "
    "review, merge, close or edit a pull request. Resolve every merge conflict yourself; "
    "never abort, skip or give up because of a conflict. Never squash, drop, reorder or "
    "reword the PR's commits, and change nothing unrelated to the conflicts. Never use "
    "--no-verify. The only push allowed is the exact command you are given. Use at most "
    f"{MAX_CHECK_CPUS} CPUs for any check, and never run a full test suite. Nobody can "
    "approve a command, so keep every Bash call to one plain command: no shell "
    "variables, no command substitution, no chains of ; or &&. A command that needs "
    "approval is denied, not asked about."
)
"""The same rules as the lists, in words the model itself reads."""

REBASE_SCHEMA = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": [REBASED, FAILED]},
        "resolved_conflict_files": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
    },
    "required": ["outcome", "resolved_conflict_files", "note"],
}
"""What a session reports. Only ``note`` is ever believed as-is; the outcome is checked."""

REBASE_ENV = (
    # ``git rebase --continue`` opens an editor for the message; nobody is there.
    ("GIT_EDITOR", "true"),
    # A push that wants a password must fail rather than wait for one.
    ("GIT_TERMINAL_PROMPT", "0"),
    # Go's own parallelism, so a ``go test`` keeps to the CPUs it was given.
    ("GOMAXPROCS", str(MAX_CHECK_CPUS)),
)


@dataclass(frozen=True)
class RebaseReport:
    """What one session said about its rebase."""

    outcome: str = ""
    resolved_conflict_files: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class RebaseTally:
    """How every PR the run looked at ended, and the run's summary line."""

    rebased: int = 0
    up_to_date: int = 0
    skipped: int = 0
    failed: int = 0

    def count(self, outcome: str) -> None:
        attribute = {
            REBASED: "rebased",
            UP_TO_DATE: "up_to_date",
            SKIPPED: "skipped",
            FAILED: "failed",
        }[outcome]
        setattr(self, attribute, getattr(self, attribute) + 1)

    @property
    def summary(self) -> str:
        """The one line ``crons.execute`` shows for the run, e.g. "2 rebased, ..."."""
        return (
            f"{self.rebased} rebased, {self.up_to_date} up to date, "
            f"{self.skipped} skipped, {self.failed} failed"
        )


def rebase_dir() -> Path:
    """``<CRON_WORK_DIR>/rebase``, created if it is not there yet."""
    directory = Path(settings.CRON_WORK_DIR) / REBASE_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def results_dir() -> Path:
    """Where the sessions leave their result files, created if it is not there yet."""
    directory = rebase_dir() / RESULTS_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def worktree_path(repo: str, number: int) -> Path:
    """The throwaway worktree for one PR: ``<CRON_WORK_DIR>/rebase/<owner>__<repo>-<n>``.

    Named after the PR rather than the session, so a worktree a crash left behind is
    found — and cleared — by the next run over the same PR.
    """
    return rebase_dir() / f"{repo.replace('/', '__')}-{number}"


def result_path(session: models.Session) -> str:
    """Where one session is asked to write its result, named after the session."""
    return str(results_dir() / f"{session.session_id}.json")


def push_command(branch: str, lease: str) -> str:
    """The one push a session may run: its branch, only if GitHub still has ``lease``.

    ``--force-with-lease`` pinned to the commit that was fetched, so a push somebody
    made after the fetch is never overwritten; the session's push is refused instead.
    """
    return (
        f"git push --force-with-lease=refs/heads/{branch}:{lease} origin "
        f"HEAD:refs/heads/{branch}"
    )


def allowed_tools(branch: str, lease: str) -> tuple[str, ...]:
    """``REBASE_ALLOWED_TOOLS`` plus the exact push for this PR, and no other push.

    The push is allowed as an exact command rather than a prefix, so nothing — not
    ``--no-verify``, not another branch — can be appended to it.
    """
    return (*REBASE_ALLOWED_TOOLS, f"Bash({push_command(branch, lease)})")


def rebase_prompt(
    repo: str,
    pull_request: github.PullRequestSummary,
    *,
    head: str,
    main: str,
    path: str,
) -> str:
    """Tell the session what to rebase, how to treat conflicts, how to push and report."""
    branch = pull_request.branch
    return "\n".join(
        [
            f"Rebase pull request #{pull_request.number} in {repo} onto the newest main.",
            f"PR: {pull_request.url}",
            f"Branch: {branch}. This worktree is checked out, detached, at its commit "
            f"{head}. origin/main is at {main}.",
            "",
            "1. Run: git rebase origin/main",
            "2. When the rebase stops on conflicts, resolve every conflict yourself. "
            "Read both sides: what this PR changed and what main changed since. Write the "
            "result that keeps the PR's intent while adopting main's changes. Then git "
            "add (or git rm) each resolved file and run git rebase --continue. Repeat "
            "until the rebase is done. Never run git rebase --abort or --skip, and never "
            "give up because of conflicts.",
            "3. Never squash, drop, reorder or reword the PR's commits, and do not change "
            "anything unrelated to the conflicts.",
            "4. If you resolved conflicts and it is practical, run quick checks relevant "
            "to the conflicted files only (build, vet, lint or the tests of the touched "
            f"package), using at most {MAX_CHECK_CPUS} CPUs (for example go test -p "
            f"{MAX_CHECK_CPUS}; GOMAXPROCS is already {MAX_CHECK_CPUS}). Never run a full "
            "test suite.",
            "5. Push with exactly this command, and no other push:",
            f"   {push_command(branch, head)}",
            "   Git hooks run on push; never use --no-verify. If a hook fails because of "
            "the rebase, fix the cause, commit the fix with git commit -m, and run the "
            "same push command again. If the push is rejected because the branch on "
            f"GitHub moved away from {head}, stop and report failed.",
            f"6. Finally write this JSON to {path} and return the same object as your "
            "structured output:",
            '   {"outcome": "rebased" or "failed", "resolved_conflict_files": '
            '["<path>", ...], "note": "<one or two sentences>"}',
            '   outcome is "rebased" only when the push succeeded. The note says what you '
            "resolved, or why you could not finish.",
        ]
    )


def parse_report(payload) -> RebaseReport | None:
    """Read a session's result object defensively, or ``None`` when it is not one."""
    if not isinstance(payload, dict) or not isinstance(payload.get("outcome"), str):
        return None
    files = payload.get("resolved_conflict_files")
    return RebaseReport(
        outcome=payload["outcome"],
        resolved_conflict_files=[str(f) for f in files] if isinstance(files, list) else [],
        note=str(payload.get("note") or ""),
    )


def read_report(session: models.Session, result: ClaudeResult) -> RebaseReport | None:
    """The session's report, from its structured output or else from its result file.

    Asked for twice for the reason a triage is: either copy can go missing on its own.
    """
    report = parse_report(result.structured)
    if report is not None:
        return report
    try:
        written = json.loads(Path(result_path(session)).read_text())
    except (OSError, ValueError):
        return None
    return parse_report(written)


def close_session(
    session: models.Session, result: ClaudeResult, report: RebaseReport | None
) -> None:
    """Close the session row out, finished or failed, with its own note as the summary.

    No ``cron_error`` is written for a dead session here: whether the PR was rebased is
    decided by the check after it, and a failure is reported once, as
    ``pr_rebase_failed``.
    """
    summary = report.note if report else ""
    if result.ok:
        sessions.finish_session(session, last_message=result.result_text, summary=summary)
    else:
        sessions.fail_session(
            session, last_message=result.stderr or result.result_text, summary=summary
        )


def why_not_rebased(result: ClaudeResult | None, report: RebaseReport | None) -> str:
    """Why a PR whose branch still lacks main was not rebased, quoting the session."""
    if result is not None and not result.ok:
        reason = f"the session {sessions.failure_reason(result)}"
        return f"{reason}. {report.note}" if report and report.note else reason
    if report is None:
        return "the session left no result, and the branch on GitHub does not contain main"
    if report.outcome == REBASED:
        return (
            "the session said it rebased, but the branch on GitHub does not contain "
            f"main. {report.note}".strip()
        )
    return report.note or "the session gave up without saying why"


def record_failure(
    run: models.CronRun,
    repo: str,
    pull_request: github.PullRequestSummary,
    reason: str,
    session: models.Session | None = None,
) -> models.Alert:
    """Leave the ``pr_rebase_failed`` alert for one PR, linked to its row when we have one."""
    row = (
        models.PullRequest.objects.filter(repo=repo, number=pull_request.number)
        .select_related("ticket")
        .first()
    )
    return models.Alert.objects.create(
        kind=models.AlertKind.PR_REBASE_FAILED,
        cron_run=run,
        session=session,
        pull_request=row,
        ticket=row.ticket if row else None,
        message=f"Could not rebase PR #{pull_request.number} in {repo} onto main: {reason}",
    )


def run_session(
    run: models.CronRun,
    runner: ClaudeRunner,
    repo: str,
    pull_request: github.PullRequestSummary,
    *,
    directory: Path,
    head: str,
    main: str,
) -> tuple[models.Session, ClaudeResult]:
    """Start the one rebase session for one PR in ``directory``, and wait for it.

    As with every managed session, the row is written before the process starts, and is
    linked to the PR's ticket when the PR is one this app knows.
    """
    row = (
        models.PullRequest.objects.filter(repo=repo, number=pull_request.number)
        .select_related("ticket")
        .first()
    )
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.PR_REBASE,
        directory=str(directory),
        model=REBASE_MODEL,
        effort=REBASE_EFFORT,
        ticket=row.ticket if row else None,
        cron_run=run,
    )
    request = ClaudeRequest(
        prompt=rebase_prompt(
            repo, pull_request, head=head, main=main, path=result_path(session)
        ),
        cwd=str(directory),
        session_id=session.session_id,
        model=session.model,
        effort=session.effort,
        timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
        permission_mode=REBASE_PERMISSION_MODE,
        add_dirs=(str(results_dir()),),
        json_schema=REBASE_SCHEMA,
        allowed_tools=allowed_tools(pull_request.branch, head),
        disallowed_tools=REBASE_DISALLOWED_TOOLS,
        append_system_prompt=REBASE_SYSTEM_PROMPT,
        max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        env=REBASE_ENV,
    )
    try:
        result = runner.run(request)
    except OSError as error:
        # A ``claude`` that cannot even be started is this PR's failure, not the run's.
        result = ClaudeResult(exit_code=127, stderr=str(error))
    return session, result


def rebase_pull_request(
    run: models.CronRun,
    runner: ClaudeRunner,
    repo: str,
    repo_dir: str,
    pull_request: github.PullRequestSummary,
) -> str:
    """Bring one PR up to date with main, if it needs it; how it ended.

    Drafts and PRs on another base are skipped. A branch that already contains main is
    up to date and costs no session. Otherwise a session rebases it in a throwaway
    worktree, which is removed however the session ended, and the branch is fetched
    again: only a branch that now contains the main that was fetched before is counted
    as rebased. (The main fetched *before* is the yardstick, so a merge to main during
    the session does not turn a good rebase into a failure.)
    """
    if pull_request.is_draft or pull_request.base_branch != git.MAIN_BRANCH:
        return SKIPPED
    try:
        main, head = git.fetch(repo_dir, pull_request.branch)
        if git.is_ancestor(repo_dir, main, head):
            return UP_TO_DATE
    except git.GitError as error:
        record_failure(run, repo, pull_request, str(error))
        return FAILED

    directory = worktree_path(repo, pull_request.number)
    # A crash in an earlier run may have left this PR's worktree behind.
    git.remove_worktree(repo_dir, directory)
    try:
        try:
            git.add_worktree(repo_dir, directory, head)
        except git.GitError as error:
            record_failure(run, repo, pull_request, str(error))
            return FAILED
        session, result = run_session(
            run, runner, repo, pull_request, directory=directory, head=head, main=main
        )
    finally:
        git.remove_worktree(repo_dir, directory)

    report = read_report(session, result)
    close_session(session, result, report)
    try:
        _main, pushed = git.fetch(repo_dir, pull_request.branch)
        rebased = git.is_ancestor(repo_dir, main, pushed)
    except git.GitError as error:
        record_failure(
            run,
            repo,
            pull_request,
            f"could not check the branch after the session: {error}",
            session=session,
        )
        return FAILED
    if rebased:
        return REBASED
    record_failure(run, repo, pull_request, why_not_rebased(result, report), session=session)
    return FAILED


def no_checkout(run: models.CronRun, repo: str) -> models.Alert:
    """Say that a watched repository has no checkout to rebase its PRs in."""
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        message=(
            f"Could not rebase the pull requests in {repo}: REPO_DIRS has no checkout "
            f"for {repo}."
        ),
    )


def rebase_open_prs(run: models.CronRun) -> RebaseTally:
    """The ``rebase pull requests`` step: every open PR of ``GITHUB_USER``, in turn.

    One repository that cannot be read, and one PR that cannot be rebased, each cost
    only themselves: an alert says why and the next one gets its turn. Nothing is ever
    done in parallel.
    """
    runner = ClaudeRunner(settings.CLAUDE_BIN)
    client = github.GhClient()
    tally = RebaseTally()
    for repo in settings.GITHUB_REPOS:
        repo_dir = settings.REPO_DIRS.get(repo)
        if not repo_dir:
            no_checkout(run, repo)
            continue
        try:
            listed = client.open_prs(repo, settings.GITHUB_USER)
        except github.GitHubError as error:
            models.Alert.objects.create(
                kind=models.AlertKind.CRON_ERROR,
                cron_run=run,
                message=f"Could not list the open pull requests in {repo}: {error}",
            )
            continue
        for pull_request in listed:
            try:
                outcome = rebase_pull_request(run, runner, repo, repo_dir, pull_request)
            except Exception as error:  # one PR's surprise must not cost the others
                record_failure(run, repo, pull_request, str(error))
                outcome = FAILED
            tally.count(outcome)
    return tally
