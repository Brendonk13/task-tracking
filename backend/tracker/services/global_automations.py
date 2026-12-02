"""Schedules for the automations that are about all of one person's work, not one ticket.

Today there is one: ``rebase_prs``, which brings every open pull request of
``GITHUB_USER`` up to date with ``main`` (``services.rebase_prs``). It has a single
schedule (``models.GlobalAutomationSchedule``), off until a person turns it on, and it
reuses everything the per-ticket schedules already settled (``services.automations``):
five-field expressions read in ``CRON_TIME_ZONE``, the slot kept in ``next_run_at``, and
the next slot always counted from now.

One rule is its own. A per-ticket schedule that missed its slot runs at the next tick,
because a triage late by an hour is still wanted. A nightly rebase is not: it is set for
the small hours so that it is done before anyone starts work, and one that fires at
nine in the morning because the laptop was asleep at three would force-push branches
under a person who is already working on them. So a slot more than
``MISSED_SLOT_GRACE`` old is not run — the schedule just moves to its next slot.
"""

from datetime import datetime, timedelta

from django.utils import timezone

from tracker import models
from tracker.services import automations

LABELS = {
    models.GlobalAutomationKind.REBASE_PRS: "Rebase open PRs onto main",
}
"""What each global automation is called where a person reads it."""

DESCRIPTIONS = {
    models.GlobalAutomationKind.REBASE_PRS: (
        "Rebases each of your open pull requests onto the newest main, one at a time, "
        "with a Claude session resolving any merge conflicts and force-pushing with "
        "a lease."
    ),
}
"""One sentence per global automation saying what a run does."""

DEFAULT_CRON = {
    models.GlobalAutomationKind.REBASE_PRS: "0 3 * * *",
}
"""Three in the morning, in ``CRON_TIME_ZONE``: done before anyone is at work."""

RUN_KINDS = {
    models.GlobalAutomationKind.REBASE_PRS: models.CronRunKind.REBASE_PRS,
}
"""The kind of ``CronRun`` that does each global automation's work."""

MISSED_SLOT_GRACE = timedelta(hours=2)
"""How late a tick may be and still fire the slot it missed.

The tick comes every minute, so a run that is late by more than a few minutes means
the machine was asleep or the web server down. Two hours covers a reboot or a slow
morning in the small hours; later than that, the slot is dropped (see the module
docstring).
"""


def schedule_row(automation: models.GlobalAutomationKind) -> models.GlobalAutomationSchedule:
    """The automation's row, or an unsaved one at its defaults when nobody set it yet."""
    return models.GlobalAutomationSchedule.objects.filter(
        automation=automation
    ).first() or models.GlobalAutomationSchedule(
        automation=automation, enabled=False, cron=DEFAULT_CRON[automation]
    )


def state(automation: models.GlobalAutomationKind, now: datetime | None = None) -> dict:
    """Everything the API says about one global automation.

    ``next_runs`` is empty while it is off, as on a ticket's schedules. ``last_run`` is
    the newest run of its kind, whoever started it, and ``running`` whether one is in
    flight now.
    """
    now = now or timezone.now()
    row = schedule_row(automation)
    runs = models.CronRun.objects.filter(kind=RUN_KINDS[automation])
    return {
        "automation": automation,
        "label": LABELS[automation],
        "description": DESCRIPTIONS[automation],
        "enabled": row.enabled,
        "cron": row.cron,
        "next_runs": automations.upcoming(row.cron, now) if row.enabled else [],
        # Newest first, per CronRun.Meta.ordering.
        "last_run": runs.first(),
        "running": runs.filter(status=models.CronRunStatus.RUNNING).exists(),
    }


def configure(
    automation: models.GlobalAutomationKind,
    *,
    enabled: bool | None = None,
    cron: str | None = None,
) -> models.GlobalAutomationSchedule:
    """Turn a global automation on or off, or change when it fires.

    ``cron`` is already validated. ``None`` leaves that half as it is. As with a
    ticket's schedule, whenever the schedule ends up on with something changed its next
    slot is worked out from now — turning it on asks for the next slot, not a run this
    minute — and turning it off clears the slot. Asking for what is already so writes
    nothing.
    """
    row = schedule_row(automation)
    changed = False
    if cron is not None and cron != row.cron:
        row.cron = cron
        changed = True
    if enabled is not None and enabled != row.enabled:
        row.enabled = enabled
        changed = True
    if not changed:
        return row
    row.next_run_at = (
        automations.upcoming(row.cron, timezone.now(), 1)[0] if row.enabled else None
    )
    row.save()
    return row


def advance(row: models.GlobalAutomationSchedule, now: datetime) -> None:
    """Make the schedule wait for its next slot after ``now``."""
    row.next_run_at = automations.upcoming(row.cron, now, 1)[0]
    row.save(update_fields=["next_run_at", "updated_at"])


def take_due(automation: models.GlobalAutomationKind, now: datetime) -> bool:
    """Whether the tick at ``now`` should start this automation's run.

    A schedule whose slot has come is given its turn here, either way: its next slot is
    counted from now, so a backlog of missed slots is at most one run. When the slot is
    older than ``MISSED_SLOT_GRACE`` the answer is no — the machine was asleep, and the
    work waits for the next slot rather than landing on somebody's working day.
    """
    row = models.GlobalAutomationSchedule.objects.filter(
        automation=automation, enabled=True, next_run_at__lte=now
    ).first()
    if row is None:
        return False
    late = now - row.next_run_at > MISSED_SLOT_GRACE
    advance(row, now)
    return not late


def advance_if_due(automation: models.GlobalAutomationKind) -> None:
    """Give a due schedule its turn without doing its work, for a run that stood down.

    The tick already moves the slot when it starts a run, so this matters only when it
    did not — a run started by hand, say, while the slot had come but the tick had not
    yet. A schedule waiting for a slot still to come is left alone: a run that could not
    start is no reason to skip tonight.
    """
    now = timezone.now()
    row = models.GlobalAutomationSchedule.objects.filter(
        automation=automation, enabled=True, next_run_at__lte=now
    ).first()
    if row is not None:
        advance(row, now)
