"""The cron: one run of the work this app does unattended, recorded as a ``CronRun``.

A run is one of four kinds (``CronRunKind``). A ``scheduled`` run is the clock: a
system cron line hits ``POST /crons/tick`` every minute, and when a ticket's schedule
has fallen due — or a commit range is waiting to be explained — a run does that work.
An ``import`` run reads Linear and GitHub for new tickets and pull requests, and only
happens when a person asks for one. An ``on_demand`` run is one automation done for one
ticket because a person asked (``services.on_demand``). A ``rebase_prs`` run rebases
every open PR onto main (``services.rebase_prs``), when its global schedule falls due
or a person asks. All are the same machinery — a row, a detached worker, steps checked
against their config and isolated from each other — and differ only in which steps
they run.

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
    actors,
    automations,
    brief_sections,
    briefs,
    comment_fixes,
    custom_prompts,
    diff_explanations,
    global_automations,
    linear_import,
    pull_requests,
    rebase_prs,
    ticket_checks,
    triage,
)


def start_run(
    trigger: models.CronRunTrigger | str,
    pid: int | None = None,
    kind: models.CronRunKind | str = models.CronRunKind.SCHEDULED,
    *,
    ticket: models.Ticket | None = None,
    automation: models.Automation | str | None = None,
    target_id: int | None = None,
    prompt: str = "",
    model: str | None = None,
) -> models.CronRun:
    """Record a run as ``running`` before any work happens, so a crash is still visible.

    ``ticket`` and ``automation`` are what an ``on_demand`` run was asked for; the
    other kinds leave both out. ``target_id`` narrows a ``TicketCheck`` run to one
    requirement or question, ``prompt`` is what a person typed for a custom prompt,
    and ``model`` is the one a person chose for a comment fix.
    """
    return models.CronRun.objects.create(
        trigger=trigger,
        pid=pid,
        kind=kind,
        ticket=ticket,
        automation=automation,
        target_id=target_id,
        prompt=prompt,
        model=model,
    )


def running_run(kind: models.CronRunKind | str) -> models.CronRun | None:
    """The run of ``kind`` currently in flight, if any.

    ``one_running_cron_run_per_kind`` means there is at most one per kind, so callers
    can treat this as the run rather than as the newest of several. A run of the other
    kind is not in the way: an import and the minute's tick are different jobs.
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


# What each step needs from the environment (§2). A step whose settings are not all
# filled in cannot run, so it is skipped rather than half-done.
IMPORT_TICKETS = "import tickets from Linear"
WRITE_BRIEFS = "write ticket briefs"
IMPORT_PRS = "import pull requests from GitHub"
TRIAGE_PRS = "triage pull request comments"
EXPLAIN_DIFFS = "explain pull request diffs"
CHECK_REQUIREMENTS = "check requirements"
ASK_QUESTIONS = "ask questions"
REBASE_PRS = "rebase pull requests"
RUN_PROMPT = "run a custom prompt"
FIX_COMMENTS = "fix review comments"

STEP_SETTINGS = {
    IMPORT_TICKETS: ("LINEAR_API_KEY", "LINEAR_ASSIGNEE_EMAIL"),
    WRITE_BRIEFS: ("CLAUDE_BIN", "BRIEFS_DIR", "REPO_DIRS"),
    IMPORT_PRS: ("GITHUB_USER", "GITHUB_REPOS"),
    TRIAGE_PRS: ("GITHUB_USER", "REPO_DIRS", "CLAUDE_BIN", "CRON_WORK_DIR"),
    EXPLAIN_DIFFS: ("CLAUDE_BIN", "REPO_DIRS", "CRON_WORK_DIR"),
    CHECK_REQUIREMENTS: ("CLAUDE_BIN", "REPO_DIRS"),
    ASK_QUESTIONS: ("CLAUDE_BIN", "REPO_DIRS"),
    REBASE_PRS: ("GITHUB_USER", "GITHUB_REPOS", "REPO_DIRS", "CLAUDE_BIN", "CRON_WORK_DIR"),
    # Runs only in the ticket's own checkout, never in a configured one, so it needs no
    # REPO_DIRS: a ticket without a working directory is refused before a run exists.
    RUN_PROMPT: ("CLAUDE_BIN",),
    # The ticket's own checkout too, for the same reason. GITHUB_USER because the run
    # replies on GitHub as that user, and the tab tells their own comments apart by it.
    FIX_COMMENTS: ("CLAUDE_BIN", "GITHUB_USER"),
}

REPO_DIRS_SETTING = "REPO_DIRS"

# The steps that run a session inside a checkout. An entry naming a directory that is
# not there stops these and only these; an import never touches a repo.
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


def repo_dir_steps(steps: dict) -> list[str]:
    """The checkout-bound steps among ``steps``, in the order the run does them.

    Only the run's own steps count: a scheduled run that stands down has not skipped a
    brief, and an alert saying it had would send a human looking for work nobody
    asked for.
    """
    return [step for step in steps if step in REPO_DIR_STEPS]


def skip_unusable_repo_dirs(
    run: models.CronRun, steps: dict, unusable: list[str]
) -> models.Alert:
    """Record, once for the run, that every checkout-bound step is standing down.

    Like any other bad config this must not raise and must never fall back to a guessed
    checkout, so the alert names the variable a human has to fix and the paths it points
    at nowhere. The steps share the one setting and would otherwise write the same
    sentence once each, so the alert is written for the run rather than per step, and
    names only the steps this run was going to do.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        message=(
            f"Skipped {', '.join(repo_dir_steps(steps))}: {REPO_DIRS_SETTING} names "
            f"{', '.join(unusable)}, which is not a directory."
        ),
    )


def fail_step(run: models.CronRun, step: str, error: Exception) -> models.Alert:
    """Record that a step raised, so the rest of the run can carry on.

    The cron runs unattended, so an outage at one source — Linear rejecting the key,
    say — must not cost the whole run. The alert quotes the error rather than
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
    is not our work until a person moves it on. The rest is taken because the tracker
    is meant to hold all of one person's live work, not just the next column of it. The
    list page hides the backlog unless asked, and reads the state the import stores on
    the ticket, which is why an issue already tracked has that state refreshed here on
    every import. An issue in triage, finished, or assigned to someone else can still
    be brought in by name through ``POST /tickets/import``.

    Every import reads the same issues again, so the rules for an issue already
    tracked, or raised by hand first, matter every time; they live in
    ``linear_import.Importer`` because the import by URL keeps them too.

    The PRs Linear lists on each issue come in with it, whatever became of the ticket
    — imported, adopted or already here — so importing again picks up a PR opened
    since. That asks ``gh`` about each PR by name, which needs nothing the PR step's
    settings guard, so it is not held back when ``GITHUB_USER`` or ``GITHUB_REPOS`` are
    blank. The links are the import's own doing, so they are the ``cron`` actor's.
    """
    client = linear.LinearClient(settings.LINEAR_API_KEY)
    issues = client.assigned_open_issues(settings.LINEAR_ASSIGNEE_EMAIL)

    importer = linear_import.Importer()
    gh_client = github.GhClient()
    imported = []
    for issue in issues:
        outcome, ticket_id = importer.import_issue(issue)
        linear_import.import_pull_requests(
            gh_client, issue, ticket_id, actors.RESERVED_ACTORS[actors.CRON], cron_run=run
        )
        if outcome == linear_import.IMPORTED:
            imported.append(ticket_id)
    return list(models.Ticket.objects.filter(id__in=imported))


def check_new_prs(run: models.CronRun) -> list[models.PullRequest]:
    """Import the open pull requests the configured user has in the watched repos.

    A pull request belongs to GitHub, not to this app, so the row is a cache that every
    import overwrites with what GitHub currently says (``pull_requests.upsert``).

    Only the user's own open PRs are asked for. This app watches one person's work, and
    a repo that busy would otherwise answer with everybody's.
    """
    client = github.GhClient()
    seen = []
    for repo in settings.GITHUB_REPOS:
        still_open = []
        for pull_request in client.open_prs(repo, settings.GITHUB_USER):
            still_open.append(pull_request.number)
            row = pull_requests.upsert(repo, pull_request)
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
    REBASE_PRS: "pull request",
    RUN_PROMPT: "session",
    FIX_COMMENTS: "session",
}

# What an import does, in the order it runs.
IMPORT_STEPS = {
    IMPORT_TICKETS: check_new_tickets,
    # PRs come last: they are read against the tickets this import already knows about.
    IMPORT_PRS: check_new_prs,
}

# What the minute's tick can owe, in the order it runs: the step, and how it tells
# whether it has anything to do right now. A step with nothing due is left out of the
# run altogether, so an hourly explanation falling due does not get triage's settings
# checked — and its missing ones alerted — on a run that had no triage to do.
#
# Explanations go first because that step begins with the commit ranges people asked
# for: somebody pressed a button and is watching, and the run's one session allowance
# must not be spent on standing schedules before their request is reached.
SCHEDULED_STEPS = {
    EXPLAIN_DIFFS: (diff_explanations.explain_scheduled, diff_explanations.work_due),
    TRIAGE_PRS: (triage.triage_scheduled, triage.work_due),
}

# The one step an on-demand run does, by the automation it was asked for. Each goes by
# the name of the scheduled step it is a single ticket's worth of, so it is checked
# against the same settings and reads the same in an alert. A brief and the two ticket
# checks have no scheduled step to borrow a name from — nothing but a person ever
# starts them — so they have steps of their own.
ON_DEMAND_STEPS = {
    models.Automation.TICKET_BRIEF: (WRITE_BRIEFS, briefs.brief_on_demand),
    models.Automation.PR_TRIAGE: (TRIAGE_PRS, triage.triage_on_demand),
    models.Automation.EXPLAIN_DIFF: (EXPLAIN_DIFFS, diff_explanations.explain_on_demand),
    models.TicketCheck.REQUIREMENTS: (CHECK_REQUIREMENTS, ticket_checks.check_requirements),
    models.TicketCheck.QUESTIONS: (ASK_QUESTIONS, ticket_checks.ask_questions),
    # One tab of a brief is a brief's worth of work and settings, so each section goes
    # by the brief's step: the same settings, the same checkout, the same alert wording.
    # The one function reads which section from the run.
    **{
        section: (WRITE_BRIEFS, brief_sections.section_on_demand)
        for section in models.BriefSection
    },
    models.TicketPrompt.CUSTOM_PROMPT: (RUN_PROMPT, custom_prompts.prompt_on_demand),
    models.TicketPrompt.FIX_COMMENTS: (FIX_COMMENTS, comment_fixes.fix_on_demand),
}


# What a ``rebase_prs`` run does: the one global automation, over every open PR of
# ``GITHUB_USER``. It reports its own summary ("2 rebased, 1 up to date, ...").
REBASE_STEPS = {
    REBASE_PRS: rebase_prs.rebase_open_prs,
}


# What to do when a scheduled step stands down before it starts. The tick starts a run
# whenever something is due, so a step that never ran would leave its work due and
# repeat the same skip alert every minute; standing down gives the due schedules their
# turn, so they wait for their next slot.
STAND_DOWN = {
    TRIAGE_PRS: triage.stand_down,
    EXPLAIN_DIFFS: diff_explanations.stand_down,
}


def work_due(now) -> bool:
    """Whether a scheduled run would have anything to do right now.

    This is what the tick asks before it records a run: a row per minute that says
    "nothing was due" would bury the runs that did something.
    """
    return any(is_due(now) for _do_step, is_due in SCHEDULED_STEPS.values())


def steps_for(run: models.CronRun) -> dict:
    """The steps this run does, in order.

    A scheduled run's steps are the ones with work due when it is asked, so this is
    read once per run (``execute``) and not again after the work has been done.
    """
    if run.kind == models.CronRunKind.ON_DEMAND:
        step, do_step = ON_DEMAND_STEPS[run.automation]
        return {step: do_step}
    if run.kind == models.CronRunKind.IMPORT:
        return IMPORT_STEPS
    if run.kind == models.CronRunKind.REBASE_PRS:
        return REBASE_STEPS
    now = timezone.now()
    return {
        step: do_step
        for step, (do_step, is_due) in SCHEDULED_STEPS.items()
        if is_due(now)
    }


def stand_down(run: models.CronRun, step: str) -> None:
    """Settle the work of a step that could not start, where leaving it would repeat.

    Only a scheduled run has such work. An on-demand run that stands down has left
    nothing due behind it — the person asks again once the config is fixed — and must
    not use up the turn of schedules the tick is still owed.

    A ``rebase_prs`` run that stands down gives the global schedule its turn if its
    slot has come (``global_automations.advance_if_due``); the tick has normally done so
    already when it started the run.
    """
    if run.kind == models.CronRunKind.SCHEDULED and step in STAND_DOWN:
        STAND_DOWN[step](run)
    if run.kind == models.CronRunKind.REBASE_PRS:
        global_automations.advance_if_due(models.GlobalAutomationKind.REBASE_PRS)


def counted(count: int, noun: str) -> str:
    """``count`` of ``noun``, worded the way a person would say it.

    The summary is read as a sentence, so "1 tickets" would read as a bug in this app
    rather than as a quiet run.
    """
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def execute(run: models.CronRun) -> models.CronRun:
    """Do the run's work, then close it out.

    Which work is decided by the run's ``kind``: a scheduled run does the steps that
    have something due, an import its two, an on-demand run the one it was asked for.
    Everything below holds for all three.

    Each step is checked against its config first; an unconfigured step is skipped and
    the run carries on, so one missing variable never costs the whole run. A checkout
    that is named but not there is the same kind of fault, and is settled once for the
    run because the steps that need one all read the same setting. A step that
    raises is isolated the same way: the failure becomes an alert and the next step still
    gets its turn. In a scheduled run, a step that was skipped or that raised is also
    stood down, so its due schedules wait for their next slot: the tick comes every
    minute, and what is wrong now is very likely still wrong then. The run itself is recorded either way, which is what makes a "nothing
    to do" cron distinguishable from one that never started.

    Each step that ran says how much it dealt with, and those counts become the run's
    ``summary`` — the one line the header shows for the last run, so it has to answer
    "what did that run do?" without opening anything. A step that was skipped or that
    failed is left out of it: it dealt with nothing, and the alert it already wrote is
    where its reason belongs.
    """
    dealt_with = []
    steps = steps_for(run)
    unusable = unusable_repo_dirs() if any(step in REPO_DIR_STEPS for step in steps) else []
    if unusable:
        skip_unusable_repo_dirs(run, steps, unusable)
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
            # What the step had not reached is still due, and the next minute's tick
            # would walk into the same failure and write the same alert. Standing the
            # step down makes it wait for its next slot instead.
            stand_down(run, step)
        else:
            # A step that reports more than one count words its own line.
            summary = getattr(done, "summary", None)
            dealt_with.append(
                summary if summary is not None else counted(len(done), STEP_NOUNS[step])
            )

    run.status = models.CronRunStatus.FINISHED
    run.summary = ", ".join(dealt_with)
    run.finished_at = timezone.now()
    run.save()
    return run
