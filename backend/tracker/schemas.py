from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Literal

from ninja import Schema
from pydantic import Field, field_validator, model_validator

from tracker.models import (
    FINISHED_TASK_STATES,
    AlertKind,
    Automation,
    BriefSection,
    CommitRangeExplanationStatus,
    CronRunKind,
    CronRunStatus,
    CronRunTrigger,
    GlobalAutomationKind,
    Priority,
    RequirementKind,
    RequirementVerdict,
    SessionPurpose,
    SessionStatus,
    TaskHistoryKind,
    TaskState,
    TicketCheck,
    TicketPrompt,
    TimelineKind,
)
from tracker.services import actors, automations, tags


class SessionIn(Schema):
    directory: str
    last_message: str | None = None
    last_message_at: datetime | None = None
    ticket_id: int | None = None

    @field_validator("last_message_at")
    @classmethod
    def naive_is_utc(cls, value: datetime | None) -> datetime | None:
        # A10: naive timestamps are treated as UTC.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class Session(Schema):
    """A11/A10, plus how a managed session was launched: null for a manual one."""

    session_id: str
    name: str
    directory: str
    last_message: str | None
    last_message_at: datetime | None
    ticket_id: int | None
    purpose: SessionPurpose
    model: str | None
    effort: str | None
    status: SessionStatus | None
    result_summary: str | None
    finished_at: datetime | None
    created_at: datetime


def _blank_to_none(value: str | None) -> str | None:
    """``""`` (after stripping) means "no value" for optional string fields."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def _stripped_non_empty(value: str) -> str:
    """Required free-text fields: strip, then reject whitespace-only with 422."""
    value = value.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


class TicketCreate(Schema):
    title: str
    description: str = ""
    priority: Priority = Priority.NONE
    linear_url: str | None = None
    project: str | None = None
    labels: list[str] = []
    parent_id: int | None = None
    actor_session_id: str

    @field_validator("title")
    @classmethod
    def title_non_empty(cls, value: str) -> str:
        return _stripped_non_empty(value)

    @field_validator("project", "linear_url")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("labels")
    @classmethod
    def normalize_labels(cls, value: list[str]) -> list[str]:
        return tags.normalize_labels(value)


PATCH_NON_NULLABLE = ("title", "description", "priority", "labels")


class TicketPatch(Schema):
    """A4: per-key replace; omitted keys are untouched. Only ``project`` and
    ``linear_url`` may be cleared with an explicit ``null``. ``working_directory`` is
    cleared with a blank (or ``null``): the sessions then run in the default checkout."""

    title: str | None = None
    description: str | None = None
    priority: Priority | None = None
    linear_url: str | None = None
    project: str | None = None
    labels: list[str] | None = None
    parent_id: int | None = None
    # The checkout the ticket's sessions run in; blank means the backend's default one.
    working_directory: str | None = None
    actor_session_id: str

    @field_validator("title")
    @classmethod
    def title_non_empty(cls, value: str | None) -> str | None:
        return value if value is None else _stripped_non_empty(value)

    @field_validator("project", "linear_url")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("labels")
    @classmethod
    def normalize_labels(cls, value: list[str] | None) -> list[str] | None:
        return value if value is None else tags.normalize_labels(value)

    @model_validator(mode="after")
    def reject_null_on_non_nullable(self):
        # ninja wraps the request body in a DjangoGetter before "before"-mode
        # validators run, so we check explicitly-sent keys via model_fields_set.
        nulled = [
            k for k in PATCH_NON_NULLABLE
            if k in self.model_fields_set and getattr(self, k) is None
        ]
        if nulled:
            raise ValueError(f"{', '.join(nulled)}: null is not allowed")
        return self


class StatusChangeIn(Schema):
    status: str = Field(max_length=100)  # matches Status.name
    reason: str
    actor_session_id: str

    @field_validator("status", "reason")
    @classmethod
    def strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("status", "reason")
    @classmethod
    def non_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be empty")
        return value


class CommentIn(Schema):
    body: str
    actor_session_id: str

    @field_validator("body")
    @classmethod
    def non_empty(cls, value: str) -> str:
        return _stripped_non_empty(value)


class NeedsHumanEyesIn(Schema):
    value: bool
    reason: str | None = None
    actor_session_id: str

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class Actor(Schema):
    session_id: str
    name: str
    directory: str | None


class TimelineEntry(Schema):
    id: int
    kind: TimelineKind
    actor: Actor
    body: str
    created_at: datetime
    from_status: str | None
    to_status: str | None
    reason: str | None

    @staticmethod
    def resolve_actor(obj) -> dict:
        pre_resolved = getattr(obj, "actor", None)
        return pre_resolved or actors.actor_view(obj.actor_session_id)


class TicketAutomationSchedule(Schema):
    """When one automation runs on a ticket by itself.

    ``cron`` is five fields (minute hour day-of-month month day-of-week) read in
    ``CRON_TIME_ZONE``. It is always there, on or off: a schedule nobody has touched
    carries the default it would start with. ``next_runs`` is the next three times it
    will fire, soonest first, and is empty while ``enabled`` is false.
    """

    enabled: bool
    cron: str
    next_runs: list[datetime]


class TicketAutomations(Schema):
    """The schedule of each automation a ticket can have on a clock.

    Every one is off until a person turns it on. A brief is not here: it has no
    schedule, and is written only when somebody asks for it.
    """

    # Triaging new review comments on the ticket's pull requests.
    pr_triage: TicketAutomationSchedule
    # Explaining the diff of the ticket's pull requests again when a branch has moved.
    explain_diff: TicketAutomationSchedule


def _reject_nulls(model: Schema) -> None:
    """Refuse a key sent as ``null``: left out means "leave it", and null means nothing.

    As in ``TicketPatch``, keys sent explicitly are read from ``model_fields_set``.
    """
    nulled = [k for k in model.model_fields_set if getattr(model, k) is None]
    if nulled:
        raise ValueError(f"{', '.join(sorted(nulled))}: null is not allowed")


class TicketAutomationScheduleIn(Schema):
    """What to change about one schedule; a key left out is left as it is.

    ``cron`` is checked here, so an expression that could never fire is refused with
    the reason while the person who typed it is still looking at the field.
    """

    enabled: bool | None = None
    cron: str | None = None

    @field_validator("cron")
    @classmethod
    def cron_can_be_scheduled(cls, value: str | None) -> str | None:
        return value if value is None else automations.validated_cron(value)

    @model_validator(mode="after")
    def reject_null(self):
        _reject_nulls(self)
        return self


class TicketAutomationsIn(Schema):
    """The schedules to change, per automation; one left out is left as it is."""

    pr_triage: TicketAutomationScheduleIn | None = None
    explain_diff: TicketAutomationScheduleIn | None = None
    actor_session_id: str

    @model_validator(mode="after")
    def reject_null(self):
        _reject_nulls(self)
        return self


class TicketAutomationSwitches(Schema):
    """Which schedules a ticket is born with switched on, at their default expression.

    A switch is on or off, so ``null`` is refused rather than read as either; one left
    out is off, like every schedule nobody has touched.
    """

    pr_triage: bool | None = None
    explain_diff: bool | None = None

    @model_validator(mode="after")
    def reject_null(self):
        _reject_nulls(self)
        return self


class TicketRef(Schema):
    """Just enough of a ticket to render a link to it."""

    id: int
    title: str


class TicketListItem(Schema):
    id: int
    title: str
    priority: Priority
    status: str | None
    needs_human_eyes: bool
    linear_url: str | None
    linear_identifier: str | None
    # The Linear column, as the import last saw it ("Todo" / "unstarted"); both are
    # blank for a ticket raised here. Read-only: Linear is where the column is moved.
    linear_state_name: str
    linear_state_type: str
    # When each scheduled automation runs on this ticket by itself; all off until a
    # person turns one on.
    automations: TicketAutomations
    project: str | None
    labels: list[str]
    parent_id: int | None
    created_at: datetime
    updated_at: datetime

    @staticmethod
    def resolve_status(obj) -> str | None:
        return obj.status.name if obj.status else None

    @staticmethod
    def resolve_automations(obj) -> dict[str, dict]:
        return automations.state(obj)

    @staticmethod
    def resolve_project(obj) -> str | None:
        return tags.project_of(obj)

    @staticmethod
    def resolve_labels(obj) -> list[str]:
        return tags.labels_of(obj)


class TaskCreate(Schema):
    title: str
    description: str = ""
    depends_on: list[int] = []
    actor_session_id: str

    @field_validator("title")
    @classmethod
    def title_non_empty(cls, value: str) -> str:
        return _stripped_non_empty(value)

    @field_validator("depends_on")
    @classmethod
    def dedupe_depends_on(cls, value: list[int]) -> list[int]:
        return sorted(set(value))


TASK_PATCH_FIELDS = ("title", "description", "depends_on")


class TaskPatch(Schema):
    """Per-key replace, like ``TicketPatch``. No task field is nullable, so an explicit
    ``null`` on any of them is rejected."""

    title: str | None = None
    description: str | None = None
    depends_on: list[int] | None = None
    actor_session_id: str

    @field_validator("title")
    @classmethod
    def title_non_empty(cls, value: str | None) -> str | None:
        return value if value is None else _stripped_non_empty(value)

    @field_validator("depends_on")
    @classmethod
    def dedupe_depends_on(cls, value: list[int] | None) -> list[int] | None:
        return value if value is None else sorted(set(value))

    @model_validator(mode="after")
    def reject_null(self):
        nulled = [
            k for k in TASK_PATCH_FIELDS
            if k in self.model_fields_set and getattr(self, k) is None
        ]
        if nulled:
            raise ValueError(f"{', '.join(nulled)}: null is not allowed")
        return self


class TaskStateIn(Schema):
    state: TaskState
    reason: str | None = None
    actor_session_id: str

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class TaskHistoryEntry(Schema):
    id: int
    kind: TaskHistoryKind
    actor: Actor
    body: str
    created_at: datetime
    from_state: TaskState | None
    to_state: TaskState | None
    reason: str | None

    @staticmethod
    def resolve_actor(obj) -> dict:
        pre_resolved = getattr(obj, "actor", None)
        return pre_resolved or actors.actor_view(obj.actor_session_id)


class Task(Schema):
    id: int
    ticket_id: int
    title: str
    description: str
    state: TaskState
    depends_on: list[int]
    blocked_by: list[int]
    created_at: datetime
    updated_at: datetime

    @staticmethod
    def resolve_depends_on(obj) -> list[int]:
        # Uses the prefetch cache set up by the tasks router.
        return sorted(dep.id for dep in obj.depends_on.all())

    @staticmethod
    def resolve_blocked_by(obj) -> list[int]:
        """The subset of ``depends_on`` that is not yet done or cancelled."""
        return sorted(
            dep.id for dep in obj.depends_on.all() if dep.state not in FINISHED_TASK_STATES
        )


class TaskDetail(Task):
    history: list[TaskHistoryEntry]

    @staticmethod
    def resolve_history(obj):
        # Ordered by TaskHistoryEntry.Meta.ordering; uses the prefetch cache when present.
        return obj.history.all()


class TicketBrief(Schema):
    """Where a ticket's brief was written; the bytes come from the brief endpoint."""

    md_path: str
    html_path: str


class TicketPullRequest(Schema):
    """A PR on the ticket it is work on: enough to name it and to open it on GitHub."""

    id: int
    number: int
    url: str
    state: str


class AutomationRun(Schema):
    """One run of an automation a person asked for on a ticket, and how it went.

    ``running`` until its worker closes it. ``finished`` means the run completed, not
    that it produced anything: ``summary`` says what it dealt with ("1 brief", or "0
    triages" when no reviewer was waiting) and ``problems`` holds what went wrong on
    the way, in the words of the alerts it left. ``failed`` is a run whose worker
    died; ``error`` says so.

    ``sessions`` are the Claude Code sessions the run started, oldest first, each with
    the directory it ran in: enough for the page to print the command that opens its
    transcript (``cd <directory> && claude --resume <session_id>``). It is empty for
    the moment between the button being pressed and the worker starting its session,
    and stays empty for a run that stood down before starting one.
    """

    id: int
    status: CronRunStatus
    summary: str
    error: str
    problems: list[str]
    sessions: list[Actor]
    started_at: datetime
    finished_at: datetime | None

    @staticmethod
    def resolve_sessions(obj):
        return obj.sessions.order_by("created_at", "session_id")


class TicketAutomationRuns(Schema):
    """The newest on-demand run of each ``Automation`` on a ticket; null if never run."""

    ticket_brief: AutomationRun | None
    pr_triage: AutomationRun | None
    explain_diff: AutomationRun | None


class TicketCheckRuns(Schema):
    """The newest on-demand run of each ``TicketCheck`` on a ticket; null if never run."""

    requirements: AutomationRun | None
    questions: AutomationRun | None


class TicketBriefSectionRuns(Schema):
    """The newest on-demand run of each ``BriefSection`` on a ticket; null if never run."""

    brief_background: AutomationRun | None
    brief_bug_report: AutomationRun | None
    brief_api_calls: AutomationRun | None
    brief_next_steps: AutomationRun | None


class TicketBriefSectionRef(Schema):
    """That a section of the brief was written, and when; the page comes from
    ``GET /tickets/{id}/brief-sections/{section}``."""

    created_at: datetime


class TicketBriefSections(Schema):
    """Which sections of the brief have been written on their own; null for one that
    has not."""

    brief_background: TicketBriefSectionRef | None
    brief_bug_report: TicketBriefSectionRef | None
    brief_api_calls: TicketBriefSectionRef | None
    brief_next_steps: TicketBriefSectionRef | None


class TicketPromptIn(Schema):
    """What to ask a session in the ticket's own checkout, verbatim.

    Not validated here: a blank prompt is refused by the endpoint with 400 and a
    sentence, like every other on-demand run that could not start.
    """

    prompt: str


class PromptSession(Actor):
    """A session a custom prompt started, with what it said last: the run's answer."""

    last_message: str | None


class PromptRun(AutomationRun):
    """A custom prompt a person ran on a ticket: what they typed, and how it went.

    ``AutomationRun`` with the prompt, and each session's ``last_message``: a custom
    prompt asks for nothing structured back, so the session's last words are the
    answer.
    """

    prompt: str
    sessions: list[PromptSession]

    @staticmethod
    def resolve_sessions(obj):
        # Ordered oldest first by the prefetch ``on_demand.prompt_runs`` sets up.
        return obj.sessions.all()


class RequirementIn(Schema):
    kind: RequirementKind
    text: str
    actor_session_id: str

    @field_validator("text")
    @classmethod
    def non_empty(cls, value: str) -> str:
        return _stripped_non_empty(value)


class RequirementCheck(Schema):
    """One session's verdict on a requirement, and the code it was reached against.

    ``commit_sha`` is ``HEAD`` of the checkout the session ran in, read when it was
    started at ``checked_at``; blank when that directory was not a git checkout.
    ``session`` carries the directory, which is what makes the transcript resumable
    (``cd <directory> && claude --resume <session_id>``); null once the row is gone.
    """

    id: int
    verdict: RequirementVerdict
    evidence: str
    commit_sha: str
    checked_at: datetime
    session: Actor | None


class Requirement(Schema):
    """A requirement and every verdict a session has reached on it, newest first.

    The first of ``checks`` is where the requirement stands; an empty list means
    nobody has checked it yet.
    """

    id: int
    kind: RequirementKind
    text: str
    created_at: datetime
    checks: list[RequirementCheck]
    # The newest run asked about this requirement alone; null if there never was one.
    last_run: AutomationRun | None

    @staticmethod
    def resolve_last_run(obj):
        # Attached by the router; absent on a row loaded any other way.
        return getattr(obj, "last_run", None)

    @staticmethod
    def resolve_checks(obj):
        # Ordered by RequirementCheck.Meta.ordering; uses the prefetch cache when present.
        return obj.checks.all()


class QuestionIn(Schema):
    text: str
    actor_session_id: str

    @field_validator("text")
    @classmethod
    def non_empty(cls, value: str) -> str:
        return _stripped_non_empty(value)


class QuestionAnswer(Schema):
    """One asking of a question: the answer, who was asked, and against which code.

    ``asked_at`` is when the session was started and ``commit_sha`` the commit its
    checkout was on at that moment (blank when it was not a git checkout). ``session``
    is null once that session row is gone.
    """

    id: int
    answer: str
    commit_sha: str
    asked_at: datetime
    session: Actor | None


class Question(Schema):
    """A question and every answer a session has given it, newest first."""

    id: int
    text: str
    created_at: datetime
    answers: list[QuestionAnswer]
    # The newest run that asked this question alone; null if there never was one.
    last_run: AutomationRun | None

    @staticmethod
    def resolve_last_run(obj):
        # Attached by the router; absent on a row loaded any other way.
        return getattr(obj, "last_run", None)

    @staticmethod
    def resolve_answers(obj):
        # Ordered by QuestionAnswer.Meta.ordering; uses the prefetch cache when present.
        return obj.answers.all()


class TicketDiffExplanation(Schema):
    """The newest diff explanation among a ticket's pull requests.

    The HTML comes from ``GET /tickets/{id}/explanation``. ``head_sha`` is the commit
    it explains and ``explained_at`` when the run that wrote it finished; the pull
    request is named so the page can say which one, and link the commit on GitHub.
    """

    pull_request_id: int
    pull_request_number: int
    pull_request_url: str
    head_sha: str
    explained_at: datetime

    @staticmethod
    def resolve_pull_request_number(obj) -> int:
        return obj.pull_request.number

    @staticmethod
    def resolve_pull_request_url(obj) -> str:
        return obj.pull_request.url

    @staticmethod
    def resolve_explained_at(obj) -> datetime:
        # A run replaces its PR's explanation in place, so the last write is the run.
        return obj.updated_at


class TicketDetail(TicketListItem):
    description: str
    # The checkout this ticket's sessions run in, chosen at import; blank means the
    # configured default.
    working_directory: str
    parent: TicketRef | None
    children: list[TicketListItem]
    tasks: list[Task]
    timeline: list[TimelineEntry]
    brief: TicketBrief | None
    pull_requests: list[TicketPullRequest]
    # How the last on-demand run of each automation went (``POST
    # /tickets/{id}/automations/{automation}/run``). The tickets router attaches both
    # of these, so they are read as plain attributes.
    automation_runs: TicketAutomationRuns
    # The newest explanation of any of this ticket's pull requests; null until one of
    # them has been explained.
    latest_explanation: TicketDiffExplanation | None
    # What the work has to satisfy, functional and non-functional together in the
    # order they were written down, each with the verdicts sessions have reached.
    requirements: list[Requirement]
    # What somebody wants to know about the ticket, each with the answers it has had.
    questions: list[Question]
    # How the last run of each check went (``POST /tickets/{id}/checks/{check}/run``):
    # the same shape as ``automation_runs``, and attached by the router the same way.
    check_runs: TicketCheckRuns
    # How the last run of each brief section went (``POST
    # /tickets/{id}/brief-sections/{section}/run``), and which sections have a page.
    # Attached by the router, as ``automation_runs`` is.
    brief_section_runs: TicketBriefSectionRuns
    brief_sections: TicketBriefSections
    # The newest custom prompts run on this ticket (``POST /tickets/{id}/prompts``),
    # newest first; attached by the router.
    prompt_runs: list[PromptRun]

    @staticmethod
    def resolve_requirements(obj):
        # Oldest first; uses the prefetch cache set up by the tickets router.
        return obj.requirements.all()

    @staticmethod
    def resolve_questions(obj):
        # Oldest first; uses the prefetch cache set up by the tickets router.
        return obj.questions.all()

    @staticmethod
    def resolve_pull_requests(obj):
        # Ordered by PullRequest.Meta.ordering; uses the prefetch cache when present.
        return obj.pull_requests.all()

    @staticmethod
    def resolve_brief_sections(obj):
        # Keyed by section by the router; ``obj.brief_sections`` is the reverse relation.
        return obj.brief_sections_by_name

    @staticmethod
    def resolve_brief(obj):
        # Reverse one-to-one: Django raises (an AttributeError subclass) when the
        # ticket has no brief, which is the common case, so it is read as "none".
        return getattr(obj, "brief", None)

    @staticmethod
    def resolve_children(obj):
        # Oldest first; uses the prefetch cache set up by the tickets router.
        return obj.children.all()

    @staticmethod
    def resolve_tasks(obj):
        # Oldest first; uses the prefetch cache set up by the tickets router.
        return obj.tasks.all()

    @staticmethod
    def resolve_timeline(obj):
        # Ordered by TimelineEntry.Meta.ordering; uses the prefetch cache when present.
        return obj.timeline.all()


class StatusItem(Schema):
    name: str
    is_builtin: bool


class TicketsSummary(Schema):
    needs_human_eyes_count: int


class CronRun(Schema):
    id: int
    status: CronRunStatus
    trigger: CronRunTrigger
    # ``scheduled`` for a minute's worth of due schedules, ``import`` for a read of
    # Linear and GitHub a person asked for; single flight holds per kind. ``on_demand``
    # is one automation or ticket check a person ran on one ticket, named by the two
    # fields below; they are null otherwise.
    kind: CronRunKind
    ticket_id: int | None
    automation: Automation | TicketCheck | BriefSection | TicketPrompt | None
    summary: str
    error: str
    pid: int | None
    started_at: datetime
    created_at: datetime
    finished_at: datetime | None


class GlobalAutomation(Schema):
    """One automation that is about all of one person's work, and its one schedule.

    ``cron`` is five fields read in ``CRON_TIME_ZONE``, always present; one nobody has
    set carries its default. ``next_runs`` is the next three slots, soonest first, and
    empty while ``enabled`` is false. ``last_run`` is the newest run of this automation
    (whether the clock or a person started it) and ``running`` whether one is in flight.
    """

    automation: GlobalAutomationKind
    label: str
    description: str
    enabled: bool
    cron: str
    next_runs: list[datetime]
    last_run: CronRun | None
    running: bool


class GlobalAutomationIn(TicketAutomationScheduleIn):
    """What to change about a global automation's schedule; a key left out is kept.

    ``null`` is refused, and a ``cron`` that could never fire answers 422 with the
    reason, exactly as on a ticket's schedule.
    """


class CronsSummary(Schema):
    """What the header needs to show an import in flight and what the last one did."""

    running: bool
    last_run: CronRun | None


class PullRequestRef(Schema):
    """Just enough of a pull request to render a link to it."""

    id: int
    number: int


class Alert(Schema):
    id: int
    kind: AlertKind
    message: str
    # Nested rather than a bare id: the alerts page renders a link, and a title is the
    # only thing a person can recognise a ticket by.
    ticket: TicketRef | None
    # The whole actor, not its id: an alert about a dead session is only actionable if
    # the page can name it and offer to resume it where it was running.
    session: Actor | None
    # Null unless the alert is about a PR; the alerts page links straight to it, and the
    # number is the only thing a person reads a pull request by.
    pull_request: PullRequestRef | None
    cron_run_id: int | None
    viewed_at: datetime | None
    hidden_at: datetime | None
    created_at: datetime


class AlertsSummary(Schema):
    """What the nav badge shows: how many visible alerts nobody has looked at yet."""

    unviewed_count: int


class ViewAllAlerts(Schema):
    """How many unviewed alerts a "mark all viewed" marked."""

    viewed_count: int


class DiffExplanationRef(Schema):
    """Enough of a PR's explanation to link to it and to tell whether it is stale.

    The HTML itself comes from the explanation endpoint. ``head_sha`` is the commit the
    explanation describes, so a reader comparing it with the PR's own ``head_sha`` can
    see that a push has landed since it was written.
    """

    head_sha: str
    updated_at: datetime
    # The session that wrote it, as the whole actor so the row can offer to resume the
    # transcript; null once that session row is gone.
    session: Actor | None


class PullRequestItem(Schema):
    """A pull request as this app last saw it on GitHub.

    ``state`` is lower-cased on the way in, so it reads like every other state in this
    API rather than like ``gh``'s shouting.
    """

    id: int
    repo: str
    number: int
    url: str
    title: str
    branch: str
    head_sha: str
    state: str
    author: str
    # The ticket this PR is work on; null until an import or a human links them.
    ticket_id: int | None
    # How much has been said on the PR across GitHub's three comment feeds; annotated
    # by the router so a listing stays one query.
    comment_count: int = 0
    # The session that last triaged this PR's comments, as the whole actor rather than
    # an id: the PR row names it and offers to resume its transcript (A1). Null until
    # one has triaged it.
    last_triage_session: Actor | None = None
    # When the branch was last pushed, approximated by the newest committer date on it
    # because GitHub no longer reports a push time. Null until an import has read it.
    last_pushed_at: datetime | None = None
    # The latest explanation of this PR's diff; null until one has been written.
    explanation: DiffExplanationRef | None = None

    @staticmethod
    def resolve_explanation(obj):
        # Reverse one-to-one: Django raises (an AttributeError subclass) when the PR has
        # no explanation, which is the common case, so it is read as "none".
        return getattr(obj, "explanation", None)


SHA_PATTERN = r"^[0-9a-fA-F]{7,64}$"
"""A commit id as a person would paste it: at least git's seven-character short form."""


class CommitRangeExplanation(Schema):
    """One asked-for explanation of the change from ``base_sha`` to ``head_sha``.

    Both shas are full commit ids, whatever the request that made the row said. The
    HTML comes from ``GET /pull-requests/{id}/commit-explanations/{explanation_id}``
    once ``status`` is ``done``; ``error`` says why when it is ``failed``.
    """

    id: int
    base_sha: str
    head_sha: str
    status: CommitRangeExplanationStatus
    error: str
    # The session that wrote it or died trying; null until one started, and once that
    # session row is gone.
    session: Actor | None
    created_at: datetime
    updated_at: datetime


class PullRequestCommitItem(Schema):
    """One commit of a PR, with what its own diff is measured against.

    ``base_sha`` is the commit before this one on the PR — the PR's fork point for the
    oldest — so ``base_sha..sha`` is exactly this commit's change, and ``compare_url``
    is that same range on GitHub. ``explanation`` is the stored explanation of exactly
    that range, if one was ever asked for; a wider range that happens to end here is
    not this commit's explanation, and is listed with the PR's explanations instead.
    """

    sha: str
    short_sha: str
    headline: str
    committed_at: datetime | None
    author: str
    base_sha: str
    compare_url: str
    explanation: CommitRangeExplanation | None = None


class PullRequestCommitsPage(Schema):
    """A page of a PR's commits, newest first, read live from GitHub.

    ``total`` is every commit on the PR and ``next_offset`` is where the next page
    starts, or null when this page was the last. ``base_sha`` is the commit the PR grew
    from, so a range can be asked for from before its first commit.
    """

    items: list[PullRequestCommitItem]
    total: int
    offset: int
    next_offset: int | None
    base_sha: str


class CommitRangeExplanationIn(Schema):
    """The range a person wants explained: everything after ``base_sha`` up to ``head_sha``.

    Short or full shas; the endpoint resolves both against the PR's own commits, so
    what is stored is always the full id.
    """

    base_sha: Annotated[str, Field(pattern=SHA_PATTERN)]
    head_sha: Annotated[str, Field(pattern=SHA_PATTERN)]


class PullRequestPatch(Schema):
    """A person saying which ticket a PR is work on, when the matcher could not (C3.7)."""

    ticket_id: int
    actor_session_id: str


class TicketImportIn(Schema):
    """The Linear URLs to import and, optionally, the schedules a new ticket starts with.

    ``automations`` switches a new ticket's schedules on as it is created, each at its
    default expression, so a person importing a ticket they are about to work on does
    not have to open it to start its triage. A key left out stays off, as for any new
    ticket. Naming a switch is a ticket write like the PATCH that sets a schedule
    later, so it names its actor.

    ``working_directory`` is the checkout a new ticket's sessions run in: an absolute
    path (``~`` is expanded) to a directory on this machine. Left out or blank, the
    ticket runs where every other ticket does.
    """

    urls: list[str]
    automations: TicketAutomationSwitches | None = None
    actor_session_id: str | None = None
    working_directory: str | None = None

    @model_validator(mode="after")
    def switches_name_their_actor(self):
        named = self.automations is not None and self.automations.model_fields_set
        if named and self.actor_session_id is None:
            raise ValueError("actor_session_id is required with automations")
        return self


class Worktree(Schema):
    """One numbered git worktree a ticket's sessions can run in."""

    name: str
    path: str
    # The branch checked out there now; null when HEAD is detached or it is no checkout.
    branch: str | None


class Worktrees(Schema):
    """What the import form offers for a working directory, and where it starts."""

    default_directory: str
    worktrees: list[Worktree]


class TicketImportOutcome(str, Enum):
    imported = "imported"
    adopted = "adopted"
    exists = "exists"
    invalid_url = "invalid_url"
    not_found = "not_found"


class TicketImportResult(Schema):
    url: str
    outcome: TicketImportOutcome
    ticket_id: int | None = None
    message: str | None = None


class CommentFixIn(Schema):
    """The review comments to fix, by ``TriageComment.id``, and the model to fix them with.

    Not validated here beyond the types: an empty list, an unknown model or a comment
    that cannot be fixed now is refused by the endpoint with 400 and a sentence, like
    every other on-demand run that could not start.
    """

    comment_ids: list[int]
    model: str


class CommentTriageJudgement(Schema):
    """What a ``/github-pr-comment-triage`` session concluded about one comment.

    Read off the skill's item for the comment, with every field filled: a string the
    skill left out is empty, and ``confidence`` (0-100) is null when it gave none.
    ``session_id``/``session_name`` name the triage session that judged it, so the
    page can offer to resume it; null once that session row is gone.
    """

    verdict: str
    verdict_reason: str
    needs_code_change: bool
    plan: list[str]
    confidence: int | None
    confidence_reason: str
    background: str
    suggested_comment: str
    evidence: list[str]
    session_id: str | None
    session_name: str | None
    triaged_at: datetime | None


class CommentFixSession(Schema):
    """The session a fix run started: enough to print ``claude --resume`` in its directory."""

    session_id: str
    name: str
    directory: str


class CommentFixOut(Schema):
    """The newest attempt to fix one comment, and how it went.

    ``running`` while its session works. ``fixed`` has ``commit_sha`` and normally
    ``reply_url``, the reply naming that commit on GitHub. ``skipped`` means the
    session judged no change was warranted, and ``note`` says why. ``failed`` says why
    in ``note`` and ``problems``; a fix whose run ended without settling it reads
    ``failed`` too. ``model`` is the one a person chose for the run.
    """

    id: int
    run_id: int
    status: Literal["running", "fixed", "skipped", "failed"]
    model: str | None
    commit_sha: str
    reply_url: str
    note: str
    session: CommentFixSession | None
    problems: list[str]
    created_at: datetime
    updated_at: datetime


class TriageCommentReply(Schema):
    """A later comment in a review thread; ``is_mine`` when ``GITHUB_USER`` wrote it."""

    id: int
    author: str
    body: str
    url: str
    is_mine: bool


class TriageComment(Schema):
    """One conversation on a pull request that somebody other than the user started.

    ``id`` is this app's row id — what ``CommentFixIn.comment_ids`` takes — and
    ``github_id`` GitHub's. ``kind`` is ``review_comment`` (inline, on ``path``:``line``,
    with ``diff_hunk`` the code it is about), ``issue_comment`` or ``review``. Only an
    inline thread has ``replies``. ``answered`` when the thread ends with the user, or a
    fix has replied on GitHub.
    """

    id: int
    github_id: int
    kind: str
    author: str
    is_bot: bool
    body: str
    path: str
    line: int | None
    url: str
    diff_hunk: str
    answered: bool
    replies: list[TriageCommentReply]
    triage: CommentTriageJudgement | None
    fix: CommentFixOut | None


class TriagePullRequest(Schema):
    """One of the ticket's pull requests, with its conversations oldest first."""

    id: int
    repo: str
    number: int
    url: str
    title: str
    branch: str
    state: str
    comments: list[TriageComment]


class TicketCommentTriage(Schema):
    """Every review comment on a ticket's pull requests, with its triage and its fix.

    ``models`` are the models a fix may run on, ``default_model`` the one to offer
    first. A fix runs in ``working_directory`` and only while it is on the PR's branch;
    it is null when the ticket has none, which means nothing can be fixed from here.
    ``fix_running`` while a fix run is in flight on the ticket, when a second is
    refused. Pull requests come open first.
    """

    github_user: str
    models: list[str]
    default_model: str
    working_directory: str | None
    fix_running: bool
    pull_requests: list[TriagePullRequest]
