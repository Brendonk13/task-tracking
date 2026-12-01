"""Automations on demand: one of the cron's jobs, run on one ticket because a person asked.

The cron decides for itself when a ticket is briefed, a pull request triaged or a diff
explained, and a person waiting on one of those has until now had to wait for the
clock, or for the conditions the clock looks for. The ticket page therefore has a
button per automation. Pressing one records an ``on_demand`` ``CronRun`` naming the
ticket and the automation, and hands it to the same detached worker every run uses
(``crons.spawn_worker``), because a session takes minutes and a request cannot wait.

What the run does lives with each automation (``briefs.brief_on_demand`` and its two
siblings); this module is the asking: whether it can be done at all, starting it once,
and reading back how the last one went.

A ticket's switches are not consulted. They say what the cron may do unasked
(``models.Automation``), and a button a person pressed is asked.

The same goes for the two jobs no clock ever does (``models.TicketCheck``): checking a
ticket's requirements and asking its questions. They are started, joined and read back
here exactly as an automation is; ``Job`` is either.
"""

from django.db import IntegrityError, transaction

from tracker import models
from tracker.services import crons

Job = models.Automation | models.TicketCheck
"""What an on-demand run can be asked to do: an automation, or a ticket check."""


def refusal(ticket: models.Ticket, automation: Job) -> str | None:
    """Why this automation cannot be run on this ticket at all, or ``None`` when it can.

    Checked before a run is recorded, so the button answers with the reason at once
    instead of starting a worker that finds nothing to do and can only say so in an
    alert. Only what no run could get past is refused here; anything that depends on
    what GitHub says now is left to the run.
    """
    if automation == models.TicketCheck.REQUIREMENTS:
        if not ticket.requirements.exists():
            return "This ticket has no requirements to check."
        return None
    if automation == models.TicketCheck.QUESTIONS:
        if not ticket.questions.exists():
            return "This ticket has no questions to ask."
        return None
    if automation == models.Automation.TICKET_BRIEF:
        if not ticket.linear_identifier:
            return "This ticket has no Linear issue to write a brief about."
        return None
    has_open_pull_request = ticket.pull_requests.filter(
        state=models.PullRequestState.OPEN
    ).exists()
    if has_open_pull_request:
        return None
    if automation == models.Automation.PR_TRIAGE:
        return "This ticket has no open pull request to triage."
    return "This ticket has no open pull request to explain."


def running_run(ticket: models.Ticket, automation: Job) -> models.CronRun | None:
    """The on-demand run of this automation on this ticket that is in flight, if any.

    ``one_running_on_demand_run_per_ticket_automation`` means there is at most one.
    """
    return models.CronRun.objects.filter(
        kind=models.CronRunKind.ON_DEMAND,
        status=models.CronRunStatus.RUNNING,
        ticket=ticket,
        automation=automation,
    ).first()


def start_or_join(ticket: models.Ticket, automation: Job) -> tuple[models.CronRun, bool]:
    """Start this automation on this ticket in a detached worker, or join the one going.

    The second value says whether this call started the run. It is the promise both
    cron triggers keep (``api.crons.start_or_join``), scoped to one ticket and one
    automation: pressing the button twice follows the first run rather than paying for
    a second session, and two presses racing are settled by the constraint, the loser
    joining the winner.

    Runs whose worker died are reaped first, or one abandoned run would leave its
    button reading "running" — and refusing every later press — for ever.
    """
    crons.reap_stale()
    running = running_run(ticket, automation)
    if running is not None:
        return running, False
    try:
        with transaction.atomic():
            run = start(ticket, automation)
    except IntegrityError:
        joined = running_run(ticket, automation)
        if joined is not None:
            return joined, False
        run = start(ticket, automation)
    crons.spawn_worker(run)
    return run, True


def start(ticket: models.Ticket, automation: Job) -> models.CronRun:
    """Record the run a person just asked for."""
    return crons.start_run(
        models.CronRunTrigger.API,
        kind=models.CronRunKind.ON_DEMAND,
        ticket=ticket,
        automation=automation,
    )


def problems(run: models.CronRun) -> list[str]:
    """What went wrong during a run, in the words of the alerts it left, oldest first.

    A run ends ``finished`` even when its one step was skipped for want of a setting or
    its session died, because the run itself did complete; the alert is where the
    reason went. Read back here, the ticket page can say it beside the button that
    was pressed instead of sending the person to the alerts page to look for it.
    """
    return list(
        run.alerts.filter(kind=models.AlertKind.CRON_ERROR)
        .order_by("created_at", "id")
        .values_list("message", flat=True)
    )


def latest_runs(ticket: models.Ticket) -> dict[str, models.CronRun | None]:
    """The newest on-demand run of each automation on this ticket, keyed as the API names them.

    ``None`` for an automation nobody has run by hand here. Each run carries its
    ``problems`` so the response needs no second lookup.
    """
    return _latest_runs(ticket, models.Automation)


def latest_check_runs(ticket: models.Ticket) -> dict[str, models.CronRun | None]:
    """``latest_runs``, for the two ``TicketCheck`` jobs instead of the automations."""
    return _latest_runs(ticket, models.TicketCheck)


def _latest_runs(ticket: models.Ticket, jobs) -> dict[str, models.CronRun | None]:
    runs = models.CronRun.objects.filter(
        kind=models.CronRunKind.ON_DEMAND, ticket=ticket
    )
    latest: dict[str, models.CronRun | None] = {}
    for job in jobs:
        # Newest first, per CronRun.Meta.ordering.
        run = runs.filter(automation=job).first()
        if run is not None:
            run.problems = problems(run)
        latest[job.value] = run
    return latest
