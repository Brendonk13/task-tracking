"""Turning a Linear issue into a ticket, whoever asked for it.

Two callers bring issues here: the header's import, which reads every open issue
assigned to one person, and a person who pastes a list of Linear URLs into
``POST /tickets/import``. Both mean the same
thing by "import", so the rules live once: an issue we already track is left alone, an
issue a human raised by hand is adopted, and anything else is born as a new ticket.
"""

from django.utils import timezone

from tracker import models
from tracker.integrations import linear
from tracker.services import actors, automations, linear_identifiers, pull_requests, tags

IMPORTED = "imported"
ADOPTED = "adopted"
EXISTS = "exists"
INVALID_URL = "invalid_url"
NOT_FOUND = "not_found"

# Linear grades urgency 1 (most urgent) to 4, with 0 meaning "nobody said".
PRIORITY_BY_LINEAR = {
    0: models.Priority.NONE,
    1: models.Priority.URGENT,
    2: models.Priority.HIGH,
    3: models.Priority.MEDIUM,
    4: models.Priority.LOW,
}


def announce_new_ticket(ticket: models.Ticket) -> models.Alert:
    """Tell a human a ticket was born while nobody was watching.

    The import is the only actor here, so the alerts page is where the news lands. The
    message names the issue the way Linear does — identifier then title — because that
    is what a person recognises it by, and the link carries the ticket itself.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.NEW_TICKET,
        ticket=ticket,
        message=f"Imported {ticket.linear_identifier}: {ticket.title}",
    )


class Importer:
    """Imports issues against one snapshot of the tickets we already have.

    The snapshot is taken once, so a sweep over fifty issues reads the ticket table
    once rather than fifty times. Each import updates it, so the same issue offered
    twice is imported once and reported as existing the second time.

    The snapshot keeps each known ticket's Linear state beside its id, so telling an
    issue that moved column from one that did not costs no query of its own.
    """

    def __init__(self):
        self._known: dict[str, tuple[int, str, str]] = {
            linear_id: (ticket_id, state_name, state_type)
            for linear_id, ticket_id, state_name, state_type in models.Ticket.objects.filter(
                linear_id__isnull=False
            ).values_list("linear_id", "id", "linear_state_name", "linear_state_type")
        }
        self._unlinked: dict[str, models.Ticket] = {}
        for ticket in models.Ticket.objects.filter(linear_id__isnull=True):
            identifier = ticket.linear_identifier or linear_identifiers.identifier_in_url(
                ticket.linear_url
            )
            if identifier:
                self._unlinked.setdefault(identifier.upper(), ticket)

    def import_issue(
        self, issue: linear.LinearIssue, *, working_directory: str = ""
    ) -> tuple[str, int]:
        """Bring ``issue`` in, and say how: ``imported``, ``adopted`` or ``exists``.

        ``working_directory`` is the checkout a ticket born here runs its sessions in.
        Like every other value it is born with, it is not a timeline entry, and it is
        for a new ticket only: one adopted or already here keeps the directory it has.

        An import is a birth, not an edit: the ticket arrives already holding these
        values, so no ``field_change`` timeline entry is written for them. There is
        nobody to attribute such a change to, and a reader wants the issue's history
        from Linear, not a replay of the import.

        An issue a human already raised a ticket for by hand — recognised by the
        identifier they pasted in as a Linear URL — is adopted instead of duplicated:
        it gains the issue's ``linear_id`` and ``linear_identifier``, and keeps
        everything the human wrote, which they may have worded that way on purpose.
        An issue that already has a ticket is left alone, with one exception: the
        column it sits in on Linear. That is Linear's fact rather than anything a human
        wrote here, and it is what the list page hides the backlog by, so an issue
        moved from Backlog to Todo has to be noticed on the next import. It is
        written only when it differs from what we hold — re-saving identical values
        would move ``updated_at`` and make every import look like a change — and, like the
        import itself, without a timeline entry: the history of the column is Linear's.
        """
        if issue.id in self._known:
            ticket_id, state_name, state_type = self._known[issue.id]
            if (state_name, state_type) != (issue.state_name, issue.state_type):
                models.Ticket.objects.filter(id=ticket_id).update(
                    linear_state_name=issue.state_name,
                    linear_state_type=issue.state_type,
                    # ``update`` skips ``auto_now``; the column moving is a real change.
                    updated_at=timezone.now(),
                )
                self._remember(issue, ticket_id)
            return EXISTS, ticket_id

        adopted = self._unlinked.pop(issue.identifier.upper(), None)
        if adopted is not None:
            adopted.linear_id = issue.id
            adopted.linear_identifier = issue.identifier
            adopted.linear_state_name = issue.state_name
            adopted.linear_state_type = issue.state_type
            adopted.save(
                update_fields=[
                    "linear_id",
                    "linear_identifier",
                    "linear_state_name",
                    "linear_state_type",
                ]
            )
            self._remember(issue, adopted.id)
            return ADOPTED, adopted.id

        ticket = models.Ticket.objects.create(
            title=issue.title,
            description=issue.description,
            priority=PRIORITY_BY_LINEAR[issue.priority],
            linear_url=issue.url,
            linear_id=issue.id,
            linear_identifier=issue.identifier,
            linear_state_name=issue.state_name,
            linear_state_type=issue.state_type,
            working_directory=working_directory,
        )
        tags.set_tags(ticket, issue.project, issue.labels)
        announce_new_ticket(ticket)
        self._remember(issue, ticket.id)
        return IMPORTED, ticket.id

    def _remember(self, issue: linear.LinearIssue, ticket_id: int) -> None:
        self._known[issue.id] = (ticket_id, issue.state_name, issue.state_type)


def import_pull_requests(
    gh_client, issue: linear.LinearIssue, ticket_id: int, actor: dict, *, cron_run=None
) -> list[models.PullRequest]:
    """Bring in the PRs Linear lists on ``issue`` and link them to its ticket.

    Both imports do this for every issue they read, whether its ticket was just born,
    adopted or already here: a PR is usually opened well after the ticket, so the
    re-import of a ticket already tracked is exactly when its PR turns up. Kept beside
    ``Importer`` rather than inside it because the ticket rules do not depend on
    GitHub, and an issue with no PR on it costs no query and no ``gh`` call.

    ``actor`` (an ``Actor`` view) is who the ticket's timeline says linked each PR.
    """
    if not issue.pull_request_urls:
        return []
    return pull_requests.import_from_linear(
        gh_client,
        models.Ticket.objects.get(id=ticket_id),
        issue.pull_request_urls,
        actor["session_id"],
        actor["name"],
        cron_run=cron_run,
    )


def import_urls(
    client: linear.LinearClient,
    urls: list[str],
    *,
    switches: dict[models.Automation, bool] | None = None,
    actor: dict | None = None,
    working_directory: str = "",
    gh_client=None,
) -> list[dict]:
    """Import the issues a person pasted as Linear URLs, one result per distinct URL.

    Each URL is answered on its own, so one typo does not cost the rest of the list.
    The header import's rule — open issues assigned to one person — does not apply: a person who
    names an issue wants it, whatever state it is in and whoever it is assigned to. A URL pasted twice is one request, so it is answered once.
    A Linear outage is not any one URL's fault, so ``LinearError`` is left to the
    caller rather than written against whichever URL happened to be asked first.

    ``switches`` say which schedules a ticket this call creates is born with turned
    on, each at its default expression, set by ``actor`` (an ``Actor`` view). They are
    for new tickets only: one that was adopted or already existed has schedules
    somebody may have set on purpose, and an import form must not quietly change them.

    ``working_directory`` is the checkout those new tickets run their sessions in,
    already checked by the caller; blank leaves them on the configured default.

    With ``gh_client``, the PRs Linear lists on each issue are brought in and linked
    to its ticket, whatever the outcome, in ``actor``'s name — or the person at the
    keyboard's when the call named nobody. A PR ``gh`` cannot describe is an alert, not
    a failed URL: the ticket is still imported.
    """
    importer = Importer()
    results = []
    for url in dict.fromkeys(url.strip() for url in urls):
        identifier = linear_identifiers.identifier_in_url(url)
        if identifier is None:
            results.append(
                _result(url, INVALID_URL, message="Not a Linear issue URL.")
            )
            continue
        issue = client.issue(identifier)
        if issue is None:
            results.append(
                _result(url, NOT_FOUND, message=f"Linear has no issue {identifier}.")
            )
            continue
        outcome, ticket_id = importer.import_issue(
            issue, working_directory=working_directory
        )
        if gh_client is not None:
            import_pull_requests(
                gh_client, issue, ticket_id, actor or actors.RESERVED_ACTORS[actors.HUMAN]
            )
        if outcome == IMPORTED and switches:
            # Through ``configure`` rather than straight onto the row, so a schedule
            # that is on from birth says who turned it on on the ticket's own timeline.
            automations.configure(
                models.Ticket.objects.get(id=ticket_id),
                {automation: {"enabled": on} for automation, on in switches.items()},
                actor["session_id"],
                actor["name"],
            )
        results.append(_result(url, outcome, ticket_id=ticket_id))
    return results


def _result(url: str, outcome: str, *, ticket_id=None, message=None) -> dict:
    return {"url": url, "outcome": outcome, "ticket_id": ticket_id, "message": message}
