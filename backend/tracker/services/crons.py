"""The cron: one run over the work this app watches, recorded as a ``CronRun``.

A run is one of three kinds (``CronRunKind``). A ``pass`` is the fifteen-minute sweep:
import tickets, brief them, import pull requests, triage their comments. An
``explain_diffs`` run is the minute-by-minute check of the PRs someone asked to have
explained. An ``on_demand`` run is one of those automations done for one ticket because
a person asked (``services.on_demand``). All are the same machinery — a row, a detached
worker, steps checked against their config and isolated from each other — and differ
only in which steps they run.

The command and the API are both thin wrappers over ``start_run`` and ``execute``, so
a run behaves the same however it was triggered.
"""

import sys
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from tracker import models
from tracker.integrations import github, linear, processes
from tracker.services import (
    briefs,
    diff_explanations,
    linear_import,
    pull_requests,
    ticket_checks,
    triage,
)


def start_run(
    trigger: models.CronRunTrigger | str,
    pid: int | None = None,
    kind: models.CronRunKind | str = models.CronRunKind.PASS,
    *,
    ticket: models.Ticket | None = None,
    automation: models.Automation | str | None = None,
) -> models.CronRun:
    """Record a run as ``running`` before any work happens, so a crash is still visible.

    ``ticket`` and ``automation`` are what an ``on_demand`` run was asked for; the
    clock-driven kinds leave both out.
    """
    return models.CronRun.objects.create(
        trigger=trigger, pid=pid, kind=kind, ticket=ticket, automation=automation
    )


def running_run(
    kind: models.CronRunKind | str = models.CronRunKind.PASS,
) -> models.CronRun | None:
    """The run of ``kind`` currently in flight, if any.

    ``one_running_cron_run_per_kind`` means there is at most one per kind, so callers
    can treat this as the run rather than as the newest of several. A run of the other
    kind is not in the way: the two are different jobs on different clocks.
    """
    return models.CronRun.objects.filter(
        status=models.CronRunStatus.RUNNING, kind=kind
    ).first()


def reap_stale() -> list[models.CronRun]:
    """Close out runs whose worker process is gone, so the cron is not dead for ever.

    A worker can die without ever writing ``finished`` or ``failed`` — the machine
    reboots, the process is killed, the lid closes mid-run. The row then stays
    ``running`` and single flight refuses every later trigger, so crons stop until
    someone edits the database. The one question that can be answered from outside a
    dead worker is whether its pid is still a live process, asked at the ``pid_alive``
    boundary (S3); when it is not, the run is failed with an error saying so and an
    operator-visible ``cron_error`` names it. A run with no pid yet has not been
    abandoned — nothing was ever started for it to lose — so it is left alone.
    """
    reaped = []
    for run in models.CronRun.objects.filter(
        status=models.CronRunStatus.RUNNING, pid__isnull=False
    ):
        if processes.pid_alive(run.pid):
            continue
        run.status = models.CronRunStatus.FAILED
        run.error = f"Worker process {run.pid} is gone; the run was abandoned."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "error", "finished_at"])
        models.Alert.objects.create(
            kind=models.AlertKind.CRON_ERROR,
            cron_run=run,
            message=f"Cron run {run.id} was abandoned: worker process {run.pid} is gone.",
        )
        reaped.append(run)
    return reaped


WORKER_DIR_NAME = "crons"
"""The folder under ``CRON_WORK_DIR`` that keeps one log per detached worker."""


def worker_log_path(run: models.CronRun) -> Path:
    """Where a worker's output is kept, named after the run it belongs to.

    Nobody is watching the terminal a detached worker would otherwise inherit, so a
    traceback written on the way down would be lost. It lives under ``CRON_WORK_DIR``
    beside the other things the cron owns, and is named after the run so the log of the
    run you are looking at is the one you can find.
    """
    directory = Path(settings.CRON_WORK_DIR) / WORKER_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"run-{run.id}.log"


def spawn_worker(run: models.CronRun) -> models.CronRun:
    """Hand the run to a detached worker process and record its pid.

    ``runserver`` autoreloads, so a run done inside the Django process would be killed
    half-finished the next time a file is saved. The worker is therefore started in its
    own session, which detaches it from the web process's process group and lets it
    outlive the reload. It runs under the interpreter now serving the request so it sees
    the same virtualenv, and its pid is stored so a later pass can tell a live run from
    a stalled one.
    """
    log_path = worker_log_path(run)
    argv = [sys.executable, str(settings.BASE_DIR / "manage.py"), "run_cron", str(run.id)]
    with log_path.open("ab") as log:
        worker = processes.popen(argv, stdout=log, stderr=log, start_new_session=True)
    run.pid = worker.pid
    run.save(update_fields=["pid"])
    return run


# What each step of the pass needs from the environment (§2). A step whose settings
# are not all filled in cannot run, so it is skipped rather than half-done.
IMPORT_TICKETS = "import tickets from Linear"
WRITE_BRIEFS = "write ticket briefs"
IMPORT_PRS = "import pull requests from GitHub"
TRIAGE_PRS = "triage pull request comments"
EXPLAIN_DIFFS = "explain pull request diffs"
CHECK_REQUIREMENTS = "check requirements"
ASK_QUESTIONS = "ask questions"

STEP_SETTINGS = {
    IMPORT_TICKETS: ("LINEAR_API_KEY", "LINEAR_ASSIGNEE_EMAIL"),
    WRITE_BRIEFS: ("CLAUDE_BIN", "BRIEFS_DIR", "REPO_DIRS"),
    IMPORT_PRS: ("GITHUB_USER", "GITHUB_REPOS"),
    TRIAGE_PRS: ("GITHUB_USER", "REPO_DIRS", "CLAUDE_BIN", "CRON_WORK_DIR"),
    EXPLAIN_DIFFS: ("CLAUDE_BIN", "REPO_DIRS", "CRON_WORK_DIR"),
    CHECK_REQUIREMENTS: ("CLAUDE_BIN", "REPO_DIRS"),
    ASK_QUESTIONS: ("CLAUDE_BIN", "REPO_DIRS"),
}

REPO_DIRS_SETTING = "REPO_DIRS"

# The steps that run a session inside a checkout. An entry naming a directory that is
# not there stops these and only these; the rest of the run never touches a repo.
REPO_DIR_STEPS = [
    step for step, names in STEP_SETTINGS.items() if REPO_DIRS_SETTING in names
]

def missing_settings(step: str) -> list[str]:
    """The names of the settings ``step`` needs that are blank."""
    return [name for name in STEP_SETTINGS[step] if not getattr(settings, name, None)]


def skip_step(run: models.CronRun, step: str, missing: list[str]) -> models.Alert:
    """Record why a step did not run.

    The cron runs unattended, so bad config must not raise and must never fall back to a
    guessed value — it leaves an alert naming the variables a human has to set.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        message=f"Skipped {step}: set {', '.join(missing)}.",
    )


def unusable_repo_dirs() -> list[str]:
    """The configured checkouts that are not a directory on this machine.

    ``REPO_DIRS`` is read once at startup from the environment, so a path in it is a
    claim about this machine that nothing has checked. A checkout that was moved,
    renamed or never cloned is unusable config rather than a runtime surprise: the
    steps that need one cannot start a session in a directory that is not there.
    """
    return [path for path in settings.REPO_DIRS.values() if not Path(path).is_dir()]


def repo_dir_steps(run: models.CronRun) -> list[str]:
    """The checkout-bound steps this run would have done, in the order it runs them.

    Only the run's own kind counts: an explain-diffs run that stands down has not
    skipped the pass's briefs, and an alert saying it had would send a human looking
    for a pass that never ran.
    """
    return [step for step in steps_for(run) if step in REPO_DIR_STEPS]


def skip_unusable_repo_dirs(run: models.CronRun, unusable: list[str]) -> models.Alert:
    """Record, once for the run, that every checkout-bound step is standing down.

    Like any other bad config this must not raise and must never fall back to a guessed
    checkout, so the alert names the variable a human has to fix and the paths it points
    at nowhere. The steps share the one setting and would otherwise write the same
    sentence once each, so the alert is written for the run rather than per step, and
    names only the steps of the run's own kind.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        message=(
            f"Skipped {', '.join(repo_dir_steps(run))}: {REPO_DIRS_SETTING} names "
            f"{', '.join(unusable)}, which is not a directory."
        ),
    )


def fail_step(run: models.CronRun, step: str, error: Exception) -> models.Alert:
    """Record that a step raised, so the rest of the pass can carry on.

    The cron runs unattended, so an outage at one source — Linear rejecting the key,
    say — must not cost the whole pass. The alert quotes the error rather than
    wording it ourselves, because the sender is the only one who knows what went
    wrong, and a human reading the alerts page needs that sentence to act on it.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        message=f"Failed {step}: {error}",
    )


def check_new_tickets(run: models.CronRun) -> list[models.Ticket]:
    """Import every open Linear issue assigned to us as a ticket.

    Open means backlog, Todo and started alike — anything but triage, done or cancelled
    (``linear.IGNORED_STATE_TYPES``). Triage is an inbox nobody has accepted yet, so it
    is not our work until a person moves it on. The rest is taken because the tracker is meant to hold all of one person's live work, not
    just the next column of it. What is *done* with a ticket still depends on its
    column: only Todo is briefed (``briefs.tickets_needing_brief``), and the list page
    hides the backlog unless asked. Both read the state the import stores on the
    ticket, which is why an issue already tracked has that state refreshed here on
    every pass — a ticket moved from Backlog to Todo has to be briefed without anybody
    re-importing it. An issue in triage, finished, or assigned to someone else can still
    be brought in by hand through ``POST /tickets/import``.

    The cron runs every fifteen minutes over the same issues, so the rules for an issue
    already tracked, or raised by hand first, matter on every pass; they live in
    ``linear_import.Importer`` because the manual import keeps them too.
    """
    client = linear.LinearClient(settings.LINEAR_API_KEY)
    issues = client.assigned_open_issues(settings.LINEAR_ASSIGNEE_EMAIL)

    importer = linear_import.Importer()
    imported = []
    for issue in issues:
        outcome, ticket_id = importer.import_issue(issue)
        if outcome == linear_import.IMPORTED:
            imported.append(ticket_id)
    return list(models.Ticket.objects.filter(id__in=imported))


def check_new_prs(run: models.CronRun) -> list[models.PullRequest]:
    """Import the open pull requests the configured user has in the watched repos.

    A pull request belongs to GitHub, not to this app, so the row is a cache: every
    pass overwrites what GitHub currently says about it, keyed by the identity GitHub
    itself uses, ``(repo, number)``. Nothing a human put on the row is touched, since
    the values written here are exactly the ones ``gh`` printed.

    Only the user's own open PRs are asked for. This app watches one person's work, and
    a repo that busy would otherwise answer with everybody's.
    """
    client = github.GhClient()
    seen = []
    for repo in settings.GITHUB_REPOS:
        still_open = []
        for pull_request in client.open_prs(repo, settings.GITHUB_USER):
            still_open.append(pull_request.number)
            row, _created = models.PullRequest.objects.update_or_create(
                repo=repo,
                number=pull_request.number,
                defaults={
                    "url": pull_request.url,
                    "title": pull_request.title,
                    "body": pull_request.body,
                    "branch": pull_request.branch,
                    "head_sha": pull_request.head_sha,
                    "state": pull_request.state,
                    "author": pull_request.author,
                    "last_pushed_at": pull_request.last_pushed_at,
                },
            )
            # The conversation is read with the PR: what the reviewers asked for is
            # the reason this app watches pull requests at all.
            pull_requests.store_comments(client, row)
            seen.append(row)
        refresh_closed_prs(client, repo, still_open)
    pull_requests.link_to_tickets(seen)
    return seen


def refresh_closed_prs(client, repo: str, still_open: list[int]) -> list[models.PullRequest]:
    """Ask GitHub what became of the PRs that have left the open listing.

    A pull request does not vanish: a row we hold as ``open`` that the listing no longer
    answers with has been merged or closed, and the listing can never say so because it
    only returns what still matches it. So each one is asked about by name, and the state
    GitHub reports replaces the stale ``open`` — otherwise the row would claim the work is
    still in flight for as long as it exists.
    """
    gone = models.PullRequest.objects.filter(
        repo=repo, state=models.PullRequestState.OPEN
    ).exclude(number__in=still_open)
    refreshed = []
    for row in gone:
        row.state = client.pr(repo, row.number).state
        row.save(update_fields=["state"])
        refreshed.append(row)
    return refreshed


# What each step deals in, one row per step, for the line the header shows about a run.
STEP_NOUNS = {
    IMPORT_TICKETS: "ticket",
    WRITE_BRIEFS: "brief",
    IMPORT_PRS: "pull request",
    TRIAGE_PRS: "triage",
    EXPLAIN_DIFFS: "explanation",
    CHECK_REQUIREMENTS: "requirement",
    ASK_QUESTIONS: "answer",
}

# Each step of the pass, in the order it runs.
PASS_STEPS = {
    IMPORT_TICKETS: check_new_tickets,
    # Briefs run after the import, so a ticket born in this pass is briefed in it too.
    WRITE_BRIEFS: briefs.write_briefs,
    # PRs come last: they are read against the tickets this pass already knows about.
    IMPORT_PRS: check_new_prs,
    # Triage runs on what the import just read, so a comment written since the last
    # pass is answered in the pass that first saw it.
    TRIAGE_PRS: triage.triage_pull_requests,
}

# The explain-diffs run is one step: it runs every minute, and anything more than
# checking the marked PRs would be work the pass already does every fifteen.
EXPLAIN_DIFFS_STEPS = {
    EXPLAIN_DIFFS: diff_explanations.explain_diffs,
}

STEPS_BY_KIND = {
    models.CronRunKind.PASS: PASS_STEPS,
    models.CronRunKind.EXPLAIN_DIFFS: EXPLAIN_DIFFS_STEPS,
}

# The one step an on-demand run does, by the automation it was asked for. Each goes by
# the name of the clock-driven step it is a single ticket's worth of, so it is checked
# against the same settings and reads the same in an alert. The two ticket checks have
# no clock-driven step to borrow a name from — nothing but a person ever starts them —
# so they have steps of their own.
ON_DEMAND_STEPS = {
    models.Automation.TICKET_BRIEF: (WRITE_BRIEFS, briefs.brief_on_demand),
    models.Automation.PR_TRIAGE: (TRIAGE_PRS, triage.triage_on_demand),
    models.Automation.EXPLAIN_DIFF: (EXPLAIN_DIFFS, diff_explanations.explain_on_demand),
    models.TicketCheck.REQUIREMENTS: (CHECK_REQUIREMENTS, ticket_checks.check_requirements),
    models.TicketCheck.QUESTIONS: (ASK_QUESTIONS, ticket_checks.ask_questions),
}


# What to do when a step stands down before it starts, for the steps whose work would
# otherwise be asked for again at once. The explain-diffs trigger starts a run whenever a
# marked PR is due, so a step that never ran would leave it due and repeat the same
# skip alert every minute; deferring the due PRs makes it wait out their intervals.
STAND_DOWN = {
    EXPLAIN_DIFFS: diff_explanations.defer_due,
}


def steps_for(run: models.CronRun) -> dict:
    """The steps a run of this kind does, in order."""
    if run.kind == models.CronRunKind.ON_DEMAND:
        step, do_step = ON_DEMAND_STEPS[run.automation]
        return {step: do_step}
    return STEPS_BY_KIND[run.kind]


def stand_down(run: models.CronRun, step: str) -> None:
    """Settle the work of a step that could not start, where leaving it would repeat.

    Only the clock-driven kinds have such work. An on-demand run that stands down has
    left nothing due behind it — the person asks again once the config is fixed — and
    must not defer the PRs the minute cron is still owed.
    """
    if run.kind != models.CronRunKind.ON_DEMAND and step in STAND_DOWN:
        STAND_DOWN[step](run)


def counted(count: int, noun: str) -> str:
    """``count`` of ``noun``, worded the way a person would say it.

    The summary is read as a sentence, so "1 tickets" would read as a bug in this app
    rather than as a quiet pass.
    """
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def execute(run: models.CronRun) -> models.CronRun:
    """Do the run's work, then close it out.

    Which work is decided by the run's ``kind``: a pass does its four steps, an
    explain-diffs run its one, an on-demand run the one it was asked for. Everything
    below holds for all three.

    Each step is checked against its config first; an unconfigured step is skipped and
    the pass carries on, so one missing variable never costs the whole run. A checkout
    that is named but not there is the same kind of fault, and is settled once for the
    pass because the steps that need one all read the same setting. A step that
    raises is isolated the same way: the failure becomes an alert and the next step still
    gets its turn. The run itself is recorded either way, which is what makes a "nothing
    to do" cron distinguishable from one that never started.

    Each step that ran says how much it dealt with, and those counts become the run's
    ``summary`` — the one line the header shows for the last run, so it has to answer
    "what did that pass do?" without opening anything. A step that was skipped or that
    failed is left out of it: it dealt with nothing, and the alert it already wrote is
    where its reason belongs.
    """
    dealt_with = []
    steps = steps_for(run)
    unusable = unusable_repo_dirs() if any(step in REPO_DIR_STEPS for step in steps) else []
    if unusable:
        skip_unusable_repo_dirs(run, unusable)
    for step, do_step in steps.items():
        missing = missing_settings(step)
        if missing:
            skip_step(run, step, missing)
        if missing or (unusable and step in REPO_DIR_STEPS):
            stand_down(run, step)
            continue
        try:
            done = do_step(run)
        except Exception as error:  # any failure here belongs to this step, not the run
            fail_step(run, step, error)
        else:
            dealt_with.append(counted(len(done), STEP_NOUNS[step]))

    run.status = models.CronRunStatus.FINISHED
    run.summary = ", ".join(dealt_with)
    run.finished_at = timezone.now()
    run.save()
    return run
