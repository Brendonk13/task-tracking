"""Per-ticket switches for what the cron does on its own (``models.Automation``).

Every automation is on for every ticket until a person switches it off for one. The
cron's steps do not read the columns themselves: each asks here, as a filter on the
rows it is about to work through, so "this ticket opted out" is spelled once and a new
automation is a new enum member, a new column and one more filter.

An automation works on either a ticket (a brief) or a pull request (triage, an
explanation). A pull request has no switches of its own — it borrows its ticket's —
and one that is not linked to any ticket has nobody to have switched anything off, so
it is treated as on.
"""

from django.db.models import Q

from tracker import models
from tracker.services import tickets as ticket_service

LABELS = {
    models.Automation.TICKET_BRIEF: "ticket briefs",
    models.Automation.PR_TRIAGE: "PR comment triage",
    models.Automation.EXPLAIN_DIFF: "diff explanations",
}
"""What each automation is called in a sentence, for the timeline."""


def column(automation: models.Automation) -> str:
    """The ``Ticket`` column holding this automation's switch."""
    return f"auto_{models.Automation(automation).value}"


def state(ticket: models.Ticket) -> dict[str, bool]:
    """Every automation's switch on this ticket, keyed the way the API names them."""
    return {
        automation.value: getattr(ticket, column(automation))
        for automation in models.Automation
    }


def tickets_on(automation: models.Automation) -> Q:
    """Filter for tickets that have this automation on."""
    return Q(**{column(automation): True})


def pull_requests_off(automation: models.Automation) -> Q:
    """Filter for pull requests whose ticket has this automation off.

    Meant for ``exclude``: a pull request with no ticket has no switch that is off, so
    excluding these keeps it, which a ``filter`` on "is on" would not.
    """
    return Q(**{f"ticket__{column(automation)}": False})


def switch(
    ticket: models.Ticket,
    wanted: dict[models.Automation, bool],
    actor_session_id: str,
    actor_name: str,
) -> list[models.TimelineEntry]:
    """Turn automations on or off for a ticket, and say who did it on the timeline.

    One entry per switch that actually moved. Asking for what is already so is a no-op
    like every other ticket write: nothing is saved and nothing is recorded, so a
    caller can send the whole set every time without filling the timeline.
    """
    entries = []
    for automation, value in wanted.items():
        if getattr(ticket, column(automation)) == value:
            continue
        setattr(ticket, column(automation), value)
        entries.append(
            ticket_service.record(
                ticket,
                models.TimelineKind.FIELD_CHANGE,
                actor_session_id,
                f"{actor_name} turned {'on' if value else 'off'} {LABELS[automation]}",
            )
        )
    if entries:
        ticket.save()
    return entries
