"""Per-ticket schedules for what the cron does on its own (``models.AutomationSchedule``).

Two automations can be put on a clock: triaging the review comments on a ticket's pull
requests, and explaining their diffs. Each has a schedule per ticket — a cron
expression and a switch — and every schedule is off until a person turns it on. A
system cron line hits ``POST /crons/tick`` once a minute, and the tick runs the
schedules that have fallen due.

A schedule keeps the slot it is waiting for (``next_run_at``) rather than being parsed
every minute. The slot is worked out from *now* whenever it is set — when the schedule
is turned on, when its expression changes, and when it fires — so a tick that was
missed (the machine asleep, a long run in flight) is made up for once, not once per
slot that went by.

An automation works on pull requests, and a pull request borrows its ticket's
schedule. One that is not linked to any ticket has no schedule, so the clock never
touches it; a person can still ask for it by name.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from cronsim import CronSim, CronSimError
from django.conf import settings
from django.utils import timezone

from tracker import models
from tracker.services import tickets as ticket_service

LABELS = {
    models.Automation.PR_TRIAGE: "PR comment triage",
    models.Automation.EXPLAIN_DIFF: "diff explanations",
}
"""What each scheduled automation is called in a sentence, for the timeline."""

DEFAULT_CRON = {
    models.Automation.PR_TRIAGE: "*/10 * * * *",
    models.Automation.EXPLAIN_DIFF: "0 * * * *",
}
"""The expression a schedule starts with: triage every ten minutes, explain every hour.

Both are cheap to fire when nothing changed — a triage starts no session unless a
comment is waiting, an explanation none unless the branch moved — so the defaults are
set by how soon a person wants to hear, not by what a session costs.
"""

CRON_FIELDS = 5
"""Minute, hour, day of month, month, day of week. The tick comes once a minute, so
the six-field form with seconds could never be honoured."""

UPCOMING_RUNS = 3
"""How many slots ahead a schedule is asked for when it is shown to a person."""


class InvalidCron(ValueError):
    """A cron expression that cannot be scheduled, with the reason in its message."""


def time_zone() -> ZoneInfo:
    """The zone schedules are read in (``CRON_TIME_ZONE``)."""
    return ZoneInfo(settings.CRON_TIME_ZONE)


def validated_cron(expression: str) -> str:
    """``expression`` with its spacing tidied, or ``InvalidCron`` saying what is wrong.

    Refused here rather than at the first tick, because an expression that cannot be
    parsed would otherwise be found by an unattended run, minutes after the person who
    typed it has gone.
    """
    tidy = " ".join(expression.split())
    if len(tidy.split(" ")) != CRON_FIELDS:
        raise InvalidCron(
            f"a schedule has {CRON_FIELDS} fields (minute hour day-of-month month "
            f"day-of-week), e.g. {DEFAULT_CRON[models.Automation.PR_TRIAGE]}"
        )
    try:
        CronSim(tidy, timezone.now().astimezone(time_zone()))
    except CronSimError as error:
        raise InvalidCron(str(error).lower()) from error
    return tidy


def upcoming(expression: str, after: datetime, count: int = UPCOMING_RUNS) -> list[datetime]:
    """The next ``count`` slots of ``expression`` strictly after ``after``.

    The expression is walked in the schedule zone, so "0 9 * * *" stays nine in the
    morning across a daylight-saving change. The slots are handed back as UTC instants,
    like every other time this app stores or sends.
    """
    slots = CronSim(expression, after.astimezone(time_zone()))
    return [next(slots).astimezone(UTC) for _ in range(count)]


def schedules(ticket: models.Ticket) -> dict[str, models.AutomationSchedule]:
    """The ticket's schedule rows, keyed by automation. Uses the prefetch when present."""
    return {schedule.automation: schedule for schedule in ticket.automation_schedules.all()}


def state(ticket: models.Ticket, now: datetime | None = None) -> dict[str, dict]:
    """Every scheduled automation on this ticket, keyed the way the API names them.

    A ticket nobody has set a schedule on reads as off with the default expression,
    which is what turning it on would then use. ``next_runs`` is when the schedule will
    fire next, soonest first, and is empty while it is off: an off schedule has no next
    run to show.
    """
    now = now or timezone.now()
    rows = schedules(ticket)
    described = {}
    for automation in models.SCHEDULED_AUTOMATIONS:
        row = rows.get(automation.value)
        enabled = row.enabled if row else False
        cron = row.cron if row else DEFAULT_CRON[automation]
        described[automation.value] = {
            "enabled": enabled,
            "cron": cron,
            "next_runs": upcoming(cron, now) if enabled else [],
        }
    return described


def configure(
    ticket: models.Ticket,
    wanted: dict[models.Automation, dict],
    actor_session_id: str,
    actor_name: str,
) -> list[models.TimelineEntry]:
    """Turn schedules on or off, or change when they fire, and say who did it.

    ``wanted`` names, per automation, an ``enabled`` and/or a ``cron`` (already
    validated); a key left out is left as it is. One timeline entry per thing that
    actually moved. Asking for what is already so is a no-op like every other ticket
    write, so a caller can send the whole set every time without filling the timeline.

    Whenever a schedule ends up on with something changed, its next slot is worked out
    again from now: turning one on is a request for its *next* slot, not for a run this
    minute, and a new expression makes the slot the old one was waiting for meaningless.
    """
    now = timezone.now()
    rows = schedules(ticket)
    entries = []
    for automation, change in wanted.items():
        row = rows.get(automation.value) or models.AutomationSchedule(
            ticket=ticket, automation=automation, cron=DEFAULT_CRON[automation]
        )
        label = LABELS[automation]
        said = []
        cron = change.get("cron")
        if cron is not None and cron != row.cron:
            said.append(f"changed the schedule of {label} from {row.cron} to {cron}")
            row.cron = cron
        enabled = change.get("enabled")
        if enabled is not None and enabled != row.enabled:
            said.append(
                f"turned on {label} ({row.cron})" if enabled else f"turned off {label}"
            )
            row.enabled = enabled
        if not said:
            continue
        row.next_run_at = upcoming(row.cron, now, 1)[0] if row.enabled else None
        row.save()
        entries += [
            ticket_service.record(
                ticket,
                models.TimelineKind.FIELD_CHANGE,
                actor_session_id,
                f"{actor_name} {sentence}",
            )
            for sentence in said
        ]
    if entries:
        ticket.save()  # a schedule change counts as activity on the ticket
    return entries


def due(automation: models.Automation, now: datetime) -> list[models.AutomationSchedule]:
    """The schedules of ``automation`` whose slot has come, longest overdue first.

    Longest overdue first so that when a run's session allowance is spent, what is left
    over is what fell due most recently, and the next minute's run starts with what
    this one could not reach.
    """
    return list(
        models.AutomationSchedule.objects.filter(
            automation=automation, enabled=True, next_run_at__lte=now
        )
        .select_related("ticket")
        .order_by("next_run_at", "id")
    )


def running_on_demand(ticket: models.Ticket, automation: models.Automation) -> bool:
    """Whether a person is running this automation on this ticket by hand right now.

    The clock and a button can reach the same ticket in the same minute, and two
    sessions over the same pull request would do the same paid work twice. The button
    was pressed by somebody who is waiting, so the clock is the one that gives way.
    """
    return models.CronRun.objects.filter(
        kind=models.CronRunKind.ON_DEMAND,
        status=models.CronRunStatus.RUNNING,
        ticket=ticket,
        automation=automation,
    ).exists()


def advance(schedule: models.AutomationSchedule, now: datetime | None = None) -> None:
    """Mark a due schedule as having had its turn: it now waits for its next slot.

    Called when the ticket was looked at, whatever came of it — a session started,
    nothing had changed, or the work could not be done and said so in an alert. A
    schedule that was *not* reached, because the run's allowance was spent first, is
    left due, so the next minute's tick takes it.

    The next slot is counted from now rather than from the slot that just fired, which
    is what makes a backlog of missed slots one run instead of many.
    """
    now = now or timezone.now()
    schedule.next_run_at = upcoming(schedule.cron, now, 1)[0]
    schedule.save(update_fields=["next_run_at", "updated_at"])


def advance_due(automation: models.Automation) -> None:
    """Give every due schedule of ``automation`` its turn without doing its work.

    For a run whose step stood down before it began — a setting missing, a checkout
    gone. Left due, the same schedules would start the same empty run, and write the
    same alert, every minute until the config is fixed.
    """
    now = timezone.now()
    for schedule in due(automation, now):
        advance(schedule, now)
