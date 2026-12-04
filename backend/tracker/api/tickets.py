from enum import Enum
from pathlib import Path
from typing import List

from django.conf import settings
from django.db import transaction
from django.db.models import Case, IntegerField, Prefetch, Value, When
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Query, Router
from ninja.errors import HttpError
from ninja.responses import Status

from tracker import models, schemas
from tracker.integrations import github, linear
from tracker.services import (
    actors,
    automations,
    changes,
    comment_fixes,
    comment_triage,
    diff_explanations,
    linear_import,
    on_demand,
    tags,
    ticket_checks,
)
from tracker.services import tasks as task_service
from tracker.services import tickets as ticket_service

router = Router(tags=["tickets"])

PRIORITY_RANK = {
    models.Priority.URGENT: 4,
    models.Priority.HIGH: 3,
    models.Priority.MEDIUM: 2,
    models.Priority.LOW: 1,
    models.Priority.NONE: 0,
}


class SortField(str, Enum):
    created_at = "created_at"
    updated_at = "updated_at"
    priority = "priority"


class SortOrder(str, Enum):
    asc = "asc"
    desc = "desc"


def _tickets():
    """Base queryset for every ticket response: no per-row status/tag/schedule queries."""
    return models.Ticket.objects.select_related("status").prefetch_related(
        "tags", "automation_schedules"
    )


def _detail(ticket_id: int) -> models.Ticket:
    """Load one ticket as ``TicketDetail`` needs it: tags, parent, children, timeline, actors.

    The last on-demand run of each automation and the newest diff explanation are not
    relations of the ticket row, so they are looked up here and attached, the way the
    timeline's actors are. So are the brief sections, keyed by section (the reverse
    relation itself keeps its name for the queryset), and the newest custom prompts.
    """
    ticket = get_object_or_404(
        _tickets().select_related("parent", "brief").prefetch_related(
            Prefetch("timeline", queryset=models.TimelineEntry.objects.order_by("created_at", "id")),
            Prefetch("children", queryset=_tickets().order_by("created_at", "id")),
            Prefetch("tasks", queryset=task_service.queryset().order_by("created_at", "id")),
            "pull_requests",
            "brief_sections",
            # Each row's history comes with its session, which the page names and
            # offers to resume.
            Prefetch(
                "requirements__checks",
                queryset=models.RequirementCheck.objects.select_related("session"),
            ),
            Prefetch(
                "questions__answers",
                queryset=models.QuestionAnswer.objects.select_related("session"),
            ),
        ),
        id=ticket_id,
    )
    actors.attach_actors(ticket.timeline.all())
    ticket.automation_runs = on_demand.latest_runs(ticket)
    ticket.check_runs = on_demand.latest_check_runs(ticket)
    ticket.brief_section_runs = on_demand.latest_section_runs(ticket)
    written = {row.section: row for row in ticket.brief_sections.all()}
    ticket.brief_sections_by_name = {
        section.value: written.get(section.value) for section in models.BriefSection
    }
    ticket.prompt_runs = on_demand.prompt_runs(ticket)
    target_runs = on_demand.latest_target_runs(ticket)
    for requirement in ticket.requirements.all():
        requirement.last_run = target_runs.get(
            (models.TicketCheck.REQUIREMENTS.value, requirement.id)
        )
    for question in ticket.questions.all():
        question.last_run = target_runs.get(
            (models.TicketCheck.QUESTIONS.value, question.id)
        )
    ticket.latest_explanation = diff_explanations.latest_for_ticket(ticket)
    return ticket


def _validated_parent_id(parent_id: int | None, ticket_id: int | None = None) -> int | None:
    """Check a requested parent, or return ``None`` when the parent is being cleared.

    The hierarchy is one level deep: a parent may not itself be a sub-ticket, and a
    ticket that already has sub-tickets may not become one.
    """
    if parent_id is None:
        return None
    if parent_id == ticket_id:
        raise HttpError(400, "a ticket cannot be its own parent")
    parent = models.Ticket.objects.filter(id=parent_id).only("id", "parent_id").first()
    if parent is None:
        raise HttpError(400, "unknown parent")
    if parent.parent_id is not None:
        raise HttpError(400, "a sub-ticket cannot have sub-tickets")
    if ticket_id is not None and models.Ticket.objects.filter(parent_id=ticket_id).exists():
        raise HttpError(400, "a ticket with sub-tickets cannot become one")
    return parent_id


def _ticket_and_actor(ticket_id: int, actor_session_id: str) -> tuple[models.Ticket, dict]:
    """Load the ticket and validate the actor, in A3 order: 404 before 400."""
    ticket = get_object_or_404(_tickets(), id=ticket_id)
    return ticket, actors.require_actor(actor_session_id)


def _automation_switches(
    payload: schemas.TicketAutomationSwitches | None,
) -> dict[models.Automation, bool]:
    """The switches an import named, keyed by automation; the ones left out are absent."""
    if payload is None:
        return {}
    return {
        models.Automation(key): value
        for key, value in payload.dict(exclude_unset=True).items()
    }


def _schedule_changes(payload: schemas.TicketAutomationsIn) -> dict[models.Automation, dict]:
    """What a request asked to change about each schedule; anything left out is absent."""
    return {
        models.Automation(key): change
        for key, change in payload.dict(
            exclude_unset=True, exclude={"actor_session_id"}
        ).items()
    }


def _working_directory(raw: str | None) -> str:
    """The checkout a request named, checked; blank when it named none.

    A session started in a directory that is not there fails before it has read a
    line, so a path that is not a directory on this machine is refused here, where the
    person who typed it can still fix it. Relative paths are refused too: the server's
    own working directory is not something the person typing can see.
    """
    if raw is None or not raw.strip():
        return ""
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise HttpError(400, f"{raw.strip()} is not a directory on this machine.")
    return str(path)


@router.post("", response={201: schemas.TicketDetail})
def create_ticket(request, payload: schemas.TicketCreate):
    actors.require_actor(payload.actor_session_id)
    _validated_parent_id(payload.parent_id)
    ticket = models.Ticket.objects.create(
        **payload.dict(exclude={"actor_session_id", "project", "labels"})
    )
    tags.set_tags(ticket, payload.project, payload.labels)
    return Status(201, _detail(ticket.id))


@router.post("/import", response=List[schemas.TicketImportResult])
def import_tickets(request, payload: schemas.TicketImportIn):
    """Import the Linear issues these URLs point at, whatever state they are in.

    The header's import only reads open issues assigned to one person, so this is how a
    finished issue — or one assigned to someone else — becomes a ticket. Each URL gets its own answer, in the
    order given: ``imported``, ``adopted`` (a hand-raised ticket gained its Linear
    link), ``exists``, ``invalid_url`` or ``not_found``. A URL given twice is answered
    once. When Linear itself cannot be reached no URL is to blame, so the whole call
    answers 502, and the transaction takes back what earlier URLs had imported: a
    caller who sees an error can send the same list again.

    ``automations`` switches schedules on for a ticket this call creates, each at its
    default expression, in the same transaction. Each one switched on is a timeline
    entry by the named actor. A ticket that was ``adopted`` or already ``exists``
    keeps the schedules it has.

    ``working_directory`` is the checkout a ticket this call creates runs its sessions
    in (see ``services.sessions.directory_for``). It must be a directory on this
    machine, or the call answers 400 before Linear is asked. Like the switches, it is
    for new tickets only.
    """
    switches = _automation_switches(payload.automations)
    # Named or not, the actor is checked: the PRs Linear lists on an issue are linked in
    # their name even when no schedule is switched on (no name is the person's own).
    actor = (
        actors.require_actor(payload.actor_session_id)
        if payload.actor_session_id is not None
        else None
    )
    working_directory = _working_directory(payload.working_directory)
    if not settings.LINEAR_API_KEY:
        raise HttpError(400, "LINEAR_API_KEY is not set, so Linear cannot be asked.")
    client = linear.LinearClient(settings.LINEAR_API_KEY)
    try:
        with transaction.atomic():
            return linear_import.import_urls(
                client,
                payload.urls,
                switches=switches,
                actor=actor,
                working_directory=working_directory,
                gh_client=github.GhClient(),
            )
    except linear.LinearError as error:
        raise HttpError(502, f"Linear could not be asked: {error}")


@router.get("/summary", response=schemas.TicketsSummary)
def tickets_summary(request):
    return {
        "needs_human_eyes_count": models.Ticket.objects.filter(
            needs_human_eyes=True
        ).count()
    }


@router.patch("/{int:ticket_id}", response=schemas.TicketDetail)
def patch_ticket(request, ticket_id: int, payload: schemas.TicketPatch):
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    if "parent_id" in payload.model_fields_set:
        _validated_parent_id(payload.parent_id, ticket_id)
    if "working_directory" in payload.model_fields_set:
        # Checked like an import's: a session in a missing directory fails at once.
        payload.working_directory = _working_directory(payload.working_directory)

    current = {
        "title": ticket.title,
        "description": ticket.description,
        "priority": ticket.priority,
        "linear_url": ticket.linear_url,
        "project": tags.project_of(ticket),
        "labels": tags.labels_of(ticket),
        "parent_id": ticket.parent_id,
        "working_directory": ticket.working_directory,
    }
    changed_fields = []
    for field, new in payload.dict(exclude_unset=True, exclude={"actor_session_id"}).items():
        if field == "labels":
            new = tags.normalize_labels(new)
        old = current[field]
        if old == new:
            continue
        changed_fields.append(field)
        current[field] = new
        if field not in ("project", "labels"):
            setattr(ticket, field, new)
        ticket_service.record(
            ticket,
            models.TimelineKind.FIELD_CHANGE,
            payload.actor_session_id,
            changes.field_change_body(actor["name"], field, old, new),
        )

    if changed_fields:
        if "project" in changed_fields or "labels" in changed_fields:
            tags.set_tags(ticket, current["project"], current["labels"])
        ticket.save()
    return _detail(ticket.id)


@router.get("", response=List[schemas.TicketListItem])
def list_tickets(
    request,
    sort: SortField = SortField.created_at,
    order: SortOrder = SortOrder.desc,
    needs_human_eyes: bool | None = None,
    status: List[str] = Query([]),
    parent: int | None = None,
    backlog: bool | None = None,
):
    """List tickets, filtered by any of the query parameters given.

    ``backlog`` is about the column the ticket's Linear issue sits in: ``false`` hides
    the tickets whose issue is in Linear's backlog, ``true`` shows only those, and
    leaving it out shows everything. An import takes the backlog too, but a backlog
    ticket is not work anybody should pick up yet, so the list page asks for ``false``
    by default. A ticket that never came from Linear has no
    column, so it is never backlog.
    """
    queryset = _tickets()
    if backlog is True:
        queryset = queryset.filter(linear_state_type=linear.BACKLOG_STATE_TYPE)
    elif backlog is False:
        queryset = queryset.exclude(linear_state_type=linear.BACKLOG_STATE_TYPE)
    if needs_human_eyes is not None:
        queryset = queryset.filter(needs_human_eyes=needs_human_eyes)
    if parent is not None:
        queryset = queryset.filter(parent_id=parent)  # unknown id matches nothing
    if status:
        queryset = queryset.filter(status__name__in=status)  # OR across values
    sort_key = sort.value
    if sort is SortField.priority:
        sort_key = "priority_rank"
        queryset = queryset.annotate(
            priority_rank=Case(
                *(When(priority=p, then=Value(rank)) for p, rank in PRIORITY_RANK.items()),
                output_field=IntegerField(),
            )
        )
    prefix = "-" if order is SortOrder.desc else ""
    keys = dict.fromkeys([sort_key, "created_at", "id"])  # A9 tie-breaks, deduped
    return queryset.order_by(*(f"{prefix}{key}" for key in keys))


@router.post("/{int:ticket_id}/status", response=schemas.TicketDetail)
def set_status(request, ticket_id: int, payload: schemas.StatusChangeIn):
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    ticket_service.change_status(
        ticket, payload.status, payload.actor_session_id, actor["name"], payload.reason
    )
    return _detail(ticket.id)


@router.post("/{int:ticket_id}/comments", response=schemas.TicketDetail)
def add_comment(request, ticket_id: int, payload: schemas.CommentIn):
    ticket, _actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    ticket_service.record(
        ticket, models.TimelineKind.COMMENT, payload.actor_session_id, payload.body
    )
    ticket.save()  # A8: comments count as activity
    return _detail(ticket.id)


@router.post("/{int:ticket_id}/needs-human-eyes", response=schemas.TicketDetail)
def set_needs_human_eyes(request, ticket_id: int, payload: schemas.NeedsHumanEyesIn):
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    ticket_service.set_needs_human_eyes(
        ticket, payload.value, payload.actor_session_id, actor["name"], payload.reason
    )
    return _detail(ticket.id)


@router.patch("/{int:ticket_id}/automations", response=schemas.TicketDetail)
def set_automations(request, ticket_id: int, payload: schemas.TicketAutomationsIn):
    """Set when each automation runs on this ticket by itself, one key per automation.

    Each key takes an ``enabled`` and/or a ``cron``; whatever is left out is left as it
    is. Every schedule is off until it is turned on here. The answer's ``automations``
    carries the next three times each schedule will fire, worked out from now: turning
    one on, or changing its expression, makes it wait for its next slot rather than
    run this minute.

    A ``cron`` that cannot be scheduled answers 422 with the reason. It is a ticket
    write like any other — it names its actor, and each thing that moved is a timeline
    entry — so "why was this never triaged?" has an answer on the ticket itself.
    """
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    automations.configure(
        ticket, _schedule_changes(payload), payload.actor_session_id, actor["name"]
    )
    return _detail(ticket.id)


@router.post(
    "/{int:ticket_id}/automations/{automation}/run",
    response={200: schemas.TicketDetail, 202: schemas.TicketDetail},
)
def run_automation(request, ticket_id: int, automation: models.Automation):
    """Run one automation on this ticket now, instead of waiting for its schedule.

    202 when this call started the run, 200 when one was already going for this ticket
    and automation and the call joined it; either way the answer is the ticket, whose
    ``automation_runs`` shows the run in flight. The work is done by a detached worker
    (``services.on_demand``), so a caller follows it by re-reading the ticket.

    The ticket's schedule for the automation is not consulted — it is for what the
    clock does unasked. What is run, per automation:

    * ``ticket_brief``: a fresh brief, replacing the one the ticket has. This is the
      only way a brief is written; it has no schedule.
    * ``pr_triage``: a triage of each open pull request with a comment no triage has
      judged and nobody answered, after re-reading its comments from GitHub.
    * ``explain_diff``: a fresh explanation of each open pull request, whether or not
      its head has moved since the last one.

    400, with the reason as ``detail``, when there is nothing the run could work on: a
    brief for a ticket with no Linear issue, a triage or an explanation for a ticket
    with no open pull request.

    Like a commit range asked for by hand, this is a request to the tracker rather than
    a fact about the work, so no actor is named and no timeline entry is written; what
    the run decides is written by its own session, as when the clock starts it.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = on_demand.refusal(ticket, automation)
    if reason is not None:
        raise HttpError(400, reason)
    _run, started = on_demand.start_or_join(ticket, automation)
    return Status(202 if started else 200, _detail(ticket.id))


@router.post(
    "/{int:ticket_id}/brief-sections/{section}/run",
    response={200: schemas.TicketDetail, 202: schemas.TicketDetail},
)
def run_brief_section(request, ticket_id: int, section: models.BriefSection):
    """Write one tab of this ticket's brief now, in a session of its own.

    ``section`` is ``brief_background``, ``brief_bug_report``, ``brief_api_calls`` or
    ``brief_next_steps``. The session is the full brief's (same tools, same checkout),
    told to write only that tab, into files named for it, so the full brief and the
    other sections are left as they are. The page is then served by
    ``GET /tickets/{id}/brief-sections/{section}``.

    It runs as ``run_automation`` does: 202 when this call started it, 200 when one was
    already going for this ticket and section and the call joined it, and the answer
    is the ticket, whose ``brief_section_runs`` shows the run. 400, with the reason as
    ``detail``, for a ticket with no Linear issue.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = on_demand.refusal(ticket, section)
    if reason is not None:
        raise HttpError(400, reason)
    _run, started = on_demand.start_or_join(ticket, section)
    return Status(202 if started else 200, _detail(ticket.id))


@router.get("/{int:ticket_id}/brief-sections/{section}", include_in_schema=False)
def get_brief_section(request, ticket_id: int, section: models.BriefSection):
    """Serve the HTML a session wrote for one section of this ticket's brief.

    A page, not JSON, so it is kept out of the OpenAPI document as the full brief is
    (``get_brief``); and like it, a row whose file has gone answers 404.
    """
    row = get_object_or_404(
        models.TicketBriefSection, ticket_id=ticket_id, section=section
    )
    try:
        html = Path(row.html_path).read_bytes()
    except OSError:
        raise HttpError(404, "no such brief section for this ticket")
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@router.post("/{int:ticket_id}/prompts", response={202: schemas.TicketDetail})
def start_prompt(request, ticket_id: int, payload: schemas.TicketPromptIn):
    """Start a Claude Code session on this ticket with the prompt a person typed.

    The prompt is handed over verbatim, in the ticket's working directory, and the
    session may act on it: edit and commit there, push, use ``gh`` and Linear. Slack,
    Notion, Datadog and LaunchDarkly are read-only to it (``services.custom_prompts``).

    Every call starts a new run — two prompts are two requests, so nothing is joined —
    and answers 202 with the ticket, whose ``prompt_runs`` lists it first. 400, with
    the reason as ``detail``, for a blank prompt or a ticket whose working directory is
    not set or not a directory: a custom prompt never runs in the shared checkout.

    Like the other buttons, this is a request to the tracker: no actor is named and no
    timeline entry is written.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = on_demand.prompt_refusal(ticket, payload.prompt)
    if reason is not None:
        raise HttpError(400, reason)
    on_demand.start_prompt(ticket, payload.prompt)
    return Status(202, _detail(ticket.id))


@router.get("/{int:ticket_id}/comment-triage", response=schemas.TicketCommentTriage)
def get_comment_triage(request, ticket_id: int):
    """Every review comment on this ticket's pull requests, with its triage and its fix.

    One card per conversation: an inline thread is its first comment with the rest as
    ``replies``, and a comment on the PR or a review note is a card of its own.
    Conversations the user (``GITHUB_USER``) started are left out. Each card carries
    the code it is about (``diff_hunk``), what the triage session concluded about it,
    and the newest attempt to fix it. Read from what is stored: nothing here asks
    GitHub or starts a session.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    return comment_triage.ticket_comment_triage(ticket)


@router.post("/{int:ticket_id}/comment-triage/refresh", response=schemas.TicketCommentTriage)
def refresh_comment_triage(request, ticket_id: int):
    """Re-read this ticket's open pull requests from GitHub, then answer with the tab.

    New comments, and the code of comments stored before it was kept, show up without
    waiting for the next triage. Nothing is judged and no session starts. 502, with
    what ``gh`` said as ``detail``, when a PR could not be read; whatever the other PRs
    gave is kept either way.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    problems = comment_triage.refresh_from_github(ticket, github.GhClient())
    if problems:
        raise HttpError(502, " ".join(problems))
    return comment_triage.ticket_comment_triage(ticket)


@router.post("/{int:ticket_id}/comment-fixes", response={202: schemas.TicketCommentTriage})
def start_comment_fixes(request, ticket_id: int, payload: schemas.CommentFixIn):
    """Start a session that fixes these review comments, then pushes and replies.

    The comments (``TriageComment.id``) must be on one open pull request of this ticket
    and not the user's own. The session runs on ``model`` in the ticket's working
    directory, which must be on that PR's branch; it makes one commit per comment,
    pushes, and replies on each fixed comment with the commit's SHA. A comment it
    judges needs no change is skipped, with no commit and no reply.

    202 with the tab, whose cards show the new fixes ``running``. 400, with the reason
    as ``detail``, when the fix cannot start (see ``comment_fixes.fix_refusal``). 409
    when a fix session is already running on this ticket: two sessions cannot commit
    in one checkout at once.

    Like the other buttons, this is a request to the tracker: no actor is named and no
    timeline entry is written.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = comment_fixes.fix_refusal(ticket, payload.comment_ids, payload.model)
    if reason is not None:
        raise HttpError(400, reason)
    comments = comment_fixes.selected_comments(ticket, payload.comment_ids)
    try:
        comment_fixes.start_fix(ticket, comments, payload.model)
    except comment_fixes.FixAlreadyRunning as error:
        raise HttpError(409, str(error))
    return Status(202, comment_triage.ticket_comment_triage(ticket))


@router.post("/{int:ticket_id}/requirements", response={201: schemas.TicketDetail})
def add_requirement(request, ticket_id: int, payload: schemas.RequirementIn):
    """Write down one thing this ticket's work has to satisfy.

    ``kind`` is ``functional`` (what it must do) or ``non_functional`` (what it must
    be: fast, safe, observable). A ticket write like any other: it names its actor and
    leaves a timeline entry. The wording cannot be edited afterwards, because the
    verdicts are about the words they were given; remove it and add it again.
    """
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    ticket_checks.add_requirement(
        ticket, payload.kind, payload.text, payload.actor_session_id, actor["name"]
    )
    return Status(201, _detail(ticket.id))


@router.delete(
    "/{int:ticket_id}/requirements/{int:requirement_id}", response=schemas.TicketDetail
)
def remove_requirement(
    request, ticket_id: int, requirement_id: int, actor_session_id: str
):
    """Take a requirement off the ticket, with every verdict on it.

    ``actor_session_id`` is a query parameter here, since a DELETE carries no body.
    The timeline entry quotes the wording that was removed.
    """
    requirement = get_object_or_404(
        models.Requirement.objects.select_related("ticket"),
        id=requirement_id,
        ticket_id=ticket_id,
    )
    actor = actors.require_actor(actor_session_id)
    ticket_checks.remove_requirement(requirement, actor_session_id, actor["name"])
    return _detail(ticket_id)


@router.post("/{int:ticket_id}/questions", response={201: schemas.TicketDetail})
def add_question(request, ticket_id: int, payload: schemas.QuestionIn):
    """Write down something somebody wants to know about this ticket.

    Nothing is asked yet: ``POST /tickets/{id}/checks/questions/run`` puts every
    question on the ticket to a session. Like a requirement, a question names its
    actor, leaves a timeline entry, and is removed and re-added rather than edited.
    """
    ticket, actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    ticket_checks.add_question(
        ticket, payload.text, payload.actor_session_id, actor["name"]
    )
    return Status(201, _detail(ticket.id))


@router.delete(
    "/{int:ticket_id}/questions/{int:question_id}", response=schemas.TicketDetail
)
def remove_question(request, ticket_id: int, question_id: int, actor_session_id: str):
    """Take a question off the ticket, with every answer it was given."""
    question = get_object_or_404(
        models.Question.objects.select_related("ticket"),
        id=question_id,
        ticket_id=ticket_id,
    )
    actor = actors.require_actor(actor_session_id)
    ticket_checks.remove_question(question, actor_session_id, actor["name"])
    return _detail(ticket_id)


@router.post(
    "/{int:ticket_id}/checks/{check}/run",
    response={200: schemas.TicketDetail, 202: schemas.TicketDetail},
)
def run_check(request, ticket_id: int, check: models.TicketCheck):
    """Start a Claude Code session that works through one of this ticket's lists.

    * ``requirements``: says, for each requirement, whether the code satisfies it
      (``satisfied``, ``partial``, ``not_satisfied`` or ``unknown``) and why.
    * ``questions``: answers each question.

    One read-only session does the whole list, in the ticket's working directory (or
    the default checkout when it has none). Each verdict and answer is added to its
    row's history with the session, the commit that checkout was on and when, so an
    earlier one is never overwritten.

    It runs as an automation run does (``run_automation``): 202 when this call started
    it, 200 when one was already going and the call joined it, and the answer is the
    ticket, whose ``check_runs`` shows the run in flight. 400, with the reason as
    ``detail``, when the list is empty.
    """
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = on_demand.refusal(ticket, check)
    if reason is not None:
        raise HttpError(400, reason)
    _run, started = on_demand.start_or_join(ticket, check)
    return Status(202 if started else 200, _detail(ticket.id))


def _run_one(ticket_id: int, check: models.TicketCheck, target_id: int):
    ticket = get_object_or_404(models.Ticket, id=ticket_id)
    reason = on_demand.target_refusal(ticket, check, target_id)
    if reason is not None:
        raise HttpError(404, reason)
    _run, started = on_demand.start_or_join(ticket, check, target_id)
    return Status(202 if started else 200, _detail(ticket.id))


@router.post(
    "/{int:ticket_id}/requirements/{int:requirement_id}/check",
    response={200: schemas.TicketDetail, 202: schemas.TicketDetail},
)
def check_requirement(request, ticket_id: int, requirement_id: int):
    """Check this one requirement now, in a session of its own.

    ``run_check`` for ``requirements``, narrowed to one row: the verdict joins that
    requirement's history the same way, with the session, commit and time. The run
    is single flight per requirement, apart from the whole-list run, and is shown as
    the requirement's ``last_run``. 202 when this call started it, 200 when it joined
    one going; 404 when the ticket has no such requirement.
    """
    return _run_one(ticket_id, models.TicketCheck.REQUIREMENTS, requirement_id)


@router.post(
    "/{int:ticket_id}/questions/{int:question_id}/ask",
    response={200: schemas.TicketDetail, 202: schemas.TicketDetail},
)
def ask_question(request, ticket_id: int, question_id: int):
    """Ask this one question now, in a session of its own.

    ``run_check`` for ``questions``, narrowed to one row; see ``check_requirement``.
    The run is shown as the question's ``last_run``.
    """
    return _run_one(ticket_id, models.TicketCheck.QUESTIONS, question_id)


@router.get("/{int:ticket_id}", response=schemas.TicketDetail)
def get_ticket(request, ticket_id: int):
    return _detail(ticket_id)


@router.get("/{int:ticket_id}/explanation", include_in_schema=False)
def get_latest_explanation(request, ticket_id: int):
    """Serve the newest diff explanation among this ticket's pull requests.

    The same page ``GET /pull-requests/{id}/explanation`` serves for the PR it belongs
    to, reached from the ticket so a person does not have to know which PR was
    explained last. Like the brief it is a page rather than JSON, so it is kept out of
    the OpenAPI document, and a row whose file has gone answers 404 rather than raising.
    """
    ticket = get_object_or_404(models.Ticket.objects.only("id"), id=ticket_id)
    explanation = diff_explanations.latest_for_ticket(ticket)
    if explanation is None:
        raise HttpError(404, "no explanation for this ticket")
    try:
        html = Path(explanation.html_path).read_bytes()
    except OSError:
        raise HttpError(404, "no explanation for this ticket")
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@router.get("/{int:ticket_id}/brief", include_in_schema=False)
def get_brief(request, ticket_id: int):
    """Serve the HTML brief a session wrote for this ticket.

    This is the only endpoint that answers with a file rather than JSON: the brief is
    a page a human opens in a browser, so it is kept out of the OpenAPI document and
    out of the generated frontend client, which describe the JSON contract alone.

    Because the document lives outside the database, the row can outlive the file it
    points at: ``BRIEFS_DIR`` is an ordinary directory that a human, a machine move or
    a wiped tmp dir can empty. A brief row with no HTML behind it is a missing
    document, the same as never having been briefed, so it answers 404 rather than
    raising and paging somebody over a deleted file.
    """
    brief = get_object_or_404(models.TicketBrief, ticket_id=ticket_id)
    try:
        html = Path(brief.html_path).read_bytes()
    except OSError:
        raise HttpError(404, "no brief for this ticket")
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@router.get("/{int:ticket_id}/tasks", response=List[schemas.Task])
def list_tasks(request, ticket_id: int):
    """A ticket's tasks, oldest first; the same rows as ``TicketDetail.tasks``."""
    ticket = get_object_or_404(models.Ticket.objects.only("id"), id=ticket_id)
    return task_service.queryset().filter(ticket=ticket).order_by("created_at", "id")


@router.post("/{int:ticket_id}/tasks", response={201: schemas.TaskDetail})
def create_task(request, ticket_id: int, payload: schemas.TaskCreate):
    ticket, _actor = _ticket_and_actor(ticket_id, payload.actor_session_id)
    depends_on = task_service.validated_depends_on(ticket.id, payload.depends_on)
    task = task_service.create(
        ticket,
        title=payload.title,
        description=payload.description,
        depends_on=depends_on,
    )
    return Status(201, task_service.detail(task.id))
