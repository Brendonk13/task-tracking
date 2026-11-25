from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from ninja import Schema
from pydantic import Field, field_validator, model_validator

from tracker.models import (
    FINISHED_TASK_STATES,
    AlertKind,
    CommitRangeExplanationStatus,
    CronRunKind,
    CronRunStatus,
    CronRunTrigger,
    Priority,
    SessionPurpose,
    SessionStatus,
    TaskHistoryKind,
    TaskState,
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
    ``linear_url`` may be cleared with an explicit ``null``."""

    title: str | None = None
    description: str | None = None
    priority: Priority | None = None
    linear_url: str | None = None
    project: str | None = None
    labels: list[str] | None = None
    parent_id: int | None = None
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


class TicketAutomations(Schema):
    """Which of the cron's automations are on for a ticket: one field per ``Automation``.

    All ``true`` until a person switches one off. Off means the cron passes this ticket
    over for that job; nothing is dropped, so switching it back on picks the work up.
    """

    # Writing a brief for the ticket while it sits in Linear's Todo.
    ticket_brief: bool
    # Triaging the review comments on the ticket's pull requests.
    pr_triage: bool
    # Re-explaining the diff of the ticket's pull requests on their interval.
    explain_diff: bool


class TicketAutomationsIn(Schema):
    """The switches to move, per key; one left out is left as it is.

    A switch is on or off, so ``null`` is refused rather than read as either.
    """

    ticket_brief: bool | None = None
    pr_triage: bool | None = None
    explain_diff: bool | None = None
    actor_session_id: str

    @model_validator(mode="after")
    def reject_null(self):
        # As in ``TicketPatch``: keys sent explicitly are read from model_fields_set.
        nulled = [k for k in self.model_fields_set if getattr(self, k) is None]
        if nulled:
            raise ValueError(f"{', '.join(sorted(nulled))}: null is not allowed")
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
    # What the cron may do to this ticket on its own; all on unless switched off.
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
    def resolve_automations(obj) -> dict[str, bool]:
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


class TicketDetail(TicketListItem):
    description: str
    parent: TicketRef | None
    children: list[TicketListItem]
    tasks: list[Task]
    timeline: list[TimelineEntry]
    brief: TicketBrief | None
    pull_requests: list[TicketPullRequest]

    @staticmethod
    def resolve_pull_requests(obj):
        # Ordered by PullRequest.Meta.ordering; uses the prefetch cache when present.
        return obj.pull_requests.all()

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
    # ``pass`` for the fifteen-minute sweep, ``explain_diffs`` for the minute check of
    # marked PRs; single flight holds per kind.
    kind: CronRunKind
    summary: str
    error: str
    pid: int | None
    started_at: datetime
    created_at: datetime
    finished_at: datetime | None


class CronsSummary(Schema):
    """What the header needs to show a run in flight and what the last one did."""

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
    dismissed_at: datetime | None
    created_at: datetime


class AlertsSummary(Schema):
    """What the nav badge shows: how many alerts are still waiting on a human."""

    undismissed_count: int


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
    # The ticket this PR is work on; null until the cron or a human links them.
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
    # How often, in minutes, the explain-diffs cron looks at this PR; null means off.
    explain_diff_interval_minutes: int | None = None
    # The latest explanation of this PR's diff; null until one has been written.
    explanation: DiffExplanationRef | None = None

    @staticmethod
    def resolve_explanation(obj):
        # Reverse one-to-one: Django raises (an AttributeError subclass) when the PR has
        # no explanation, which is the common case, so it is read as "none".
        return getattr(obj, "explanation", None)


class ExplainDiffIn(Schema):
    """How often a person wants a PR's diff explained, or ``null`` to stop.

    A whole number of minutes, at least one: the cron that acts on it runs once a
    minute, so anything finer could never be honoured, and zero would mean "always"
    rather than "off" — which is what ``null`` is for.
    """

    interval_minutes: Annotated[int, Field(ge=1)] | None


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
    urls: list[str]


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
