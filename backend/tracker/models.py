from django.db import models


class SessionPurpose(models.TextChoices):
    MANUAL = "manual"
    TICKET_BRIEF = "ticket_brief"
    PR_TRIAGE = "pr_triage"
    DIFF_EXPLANATION = "diff_explanation"
    REQUIREMENTS_CHECK = "requirements_check"
    TICKET_QUESTIONS = "ticket_questions"
    PR_REBASE = "pr_rebase"
    BRIEF_SECTION = "brief_section"
    CUSTOM_PROMPT = "custom_prompt"
    COMMENT_FIX = "comment_fix"


class SessionStatus(models.TextChoices):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


class Session(models.Model):
    """A Claude Code session, either registering itself or started by this app.

    A session a human started can only describe itself, so everything about how it was
    launched is null and its ``purpose`` is ``manual``. A managed session is the other
    way round: the backend chose the model, the effort and the work, so those columns
    are filled in and ``status`` tracks the process this app is holding open.
    """

    session_id = models.CharField(max_length=255, primary_key=True)
    name = models.CharField(max_length=100, unique=True)
    directory = models.TextField()
    last_message = models.TextField(null=True, blank=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    # The ticket this session is working on, as the session last reported it.
    ticket = models.ForeignKey(
        "Ticket", null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions"
    )
    # Why this app started the session. ``manual`` means it started itself.
    purpose = models.CharField(
        max_length=20, choices=SessionPurpose.choices, default=SessionPurpose.MANUAL
    )
    # How it was launched and how it ended: null for a session we did not launch, since
    # a session that registers itself never tells us any of this.
    model = models.CharField(max_length=50, null=True, blank=True)
    effort = models.CharField(max_length=20, null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=SessionStatus.choices, null=True, blank=True
    )
    result_summary = models.TextField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    cron_run = models.ForeignKey(
        "CronRun", null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class Priority(models.TextChoices):
    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


class TagKind(models.TextChoices):
    PROJECT = "project"
    LABEL = "label"


class Tag(models.Model):
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=TagKind.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "name"], name="unique_tag_kind_name")
        ]


class Status(models.Model):
    name = models.CharField(max_length=100, unique=True)
    is_builtin = models.BooleanField(default=False)
    position = models.PositiveIntegerField(null=True, blank=True)


class Automation(models.TextChoices):
    """The jobs this app can run a session for on one ticket.

    Two of them can be put on a clock (``SCHEDULED_AUTOMATIONS``): triaging the review
    comments on the ticket's pull requests, and explaining their diffs. Each has a
    schedule per ticket (``AutomationSchedule``), off until a person turns it on, and
    the every-minute tick runs the ones that have fallen due. A brief has no schedule:
    it is written when a person asks, and only then.

    All three can be asked for by name on one ticket (an ``on_demand`` run), whatever
    its schedules say: asking was the request.
    """

    TICKET_BRIEF = "ticket_brief"
    PR_TRIAGE = "pr_triage"
    EXPLAIN_DIFF = "explain_diff"


SCHEDULED_AUTOMATIONS = (Automation.PR_TRIAGE, Automation.EXPLAIN_DIFF)
"""The automations a ticket can have on a clock."""


class TicketCheck(models.TextChoices):
    """What a session can be asked to work out about a ticket, on request only.

    ``requirements`` judges each of the ticket's requirements against the code as it
    stands; ``questions`` answers each of its questions. Neither is an ``Automation``:
    no clock ever runs them, so there is no schedule to set. They share the
    automations' on-demand machinery all the same — a button, an ``on_demand``
    ``CronRun`` naming the ticket and the check, a detached worker — because a session
    takes minutes whoever asked for it.
    """

    REQUIREMENTS = "requirements"
    QUESTIONS = "questions"


class BriefSection(models.TextChoices):
    """One tab of a ticket brief, written by a session of its own.

    A full brief is the most expensive thing this app asks for, and a person who only
    wants the next steps, or only the API calls, should not wait for — nor pay for —
    the other tabs. Each value is its own on-demand job: single flight per ticket and
    section, read back beside its own button, and stored as its own pair of files
    (``TicketBriefSection``) so writing one never replaces the full brief.

    The label is what the skill is asked for by name ("only give me the Bug report").
    """

    BACKGROUND = "brief_background", "Background"
    BUG_REPORT = "brief_bug_report", "Bug report"
    API_CALLS = "brief_api_calls", "API calls"
    NEXT_STEPS = "brief_next_steps", "Next steps"


class TicketPrompt(models.TextChoices):
    """A write-capable session a person starts in the ticket's own checkout.

    Neither is an ``Automation``: no clock runs them, and both may edit, commit and
    push, which is why both run only in ``Ticket.working_directory``.

    ``custom_prompt`` is started with whatever a person typed, and is not single
    flight: two prompts are two requests, so each press records a run of its own
    (``on_demand.start_prompt``). The words themselves are kept on the run
    (``CronRun.prompt``).

    ``fix_comments`` fixes the review comments a person picked on one of the ticket's
    pull requests (``services.comment_fixes``), one commit each, then pushes and
    replies on GitHub. It *is* single flight per ticket: it commits in the ticket's
    checkout on the PR's branch, and two sessions committing in one working tree at
    once would interleave their staging and push each other's half-made work. The
    ``one_running_on_demand_run_per_ticket_automation`` constraint holds it to that,
    since it leaves out only ``custom_prompt``. Which comments a run is about is kept
    on its ``CommentFix`` rows.
    """

    CUSTOM_PROMPT = "custom_prompt"
    FIX_COMMENTS = "fix_comments"


class Ticket(models.Model):
    title = models.CharField(max_length=500)
    # One level only: a ticket with a parent may not itself be a parent. The API
    # enforces that; the column cannot.
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children"
    )
    description = models.TextField(default="", blank=True)
    priority = models.CharField(
        max_length=10, choices=Priority.choices, default=Priority.NONE
    )
    linear_url = models.URLField(max_length=2000, null=True, blank=True)
    # Where the ticket came from, when it came from Linear: the issue's UUID, and the
    # human key ("CON-7") people actually say out loud. Both are null for a ticket
    # someone created here, and unique so one issue cannot be imported twice.
    linear_id = models.CharField(max_length=64, null=True, blank=True, unique=True)
    linear_identifier = models.CharField(max_length=50, null=True, blank=True, unique=True)
    # The column the issue sits in on Linear's board, as Linear last told us: the name a
    # person reads ("Todo") and the state type the cron decides by ("unstarted"), which
    # survives a team renaming its columns. A copy, not ours to edit — the import writes
    # it and every import refreshes it — and blank for a ticket that never came from Linear.
    linear_state_name = models.CharField(max_length=100, blank=True, default="")
    linear_state_type = models.CharField(max_length=50, blank=True, default="")
    status = models.ForeignKey(
        Status, null=True, blank=True, on_delete=models.PROTECT, related_name="tickets"
    )
    needs_human_eyes = models.BooleanField(default=False)
    # The checkout this ticket's sessions run in, when a person chose one at import.
    # Blank for every other ticket, which means the configured default
    # (``services.sessions.directory_for`` is the one place that reads it).
    working_directory = models.TextField(blank=True, default="")
    tags = models.ManyToManyField(Tag, related_name="tickets", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class AutomationSchedule(models.Model):
    """When one automation runs on one ticket by itself: a cron expression, and a switch.

    There is no row until a person first touches the schedule, and a ticket with no row
    is off (``services.automations.state`` fills in the default expression). ``cron`` is
    five fields read in ``CRON_TIME_ZONE``. ``next_run_at`` is the slot the tick is
    waiting for: it is what makes "what is due this minute?" one indexed query instead
    of every expression parsed every minute, and it is null exactly when the schedule
    is off.
    """

    ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="automation_schedules"
    )
    automation = models.CharField(max_length=20, choices=Automation.choices)
    enabled = models.BooleanField(default=False)
    cron = models.CharField(max_length=100)
    next_run_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "automation"], name="one_schedule_per_ticket_automation"
            )
        ]


class GlobalAutomationKind(models.TextChoices):
    """The jobs this app can put on a clock for all of one person's work, not one ticket.

    ``rebase_prs`` brings every open pull request ``GITHUB_USER`` has in
    ``GITHUB_REPOS`` up to date with the newest ``main``, one at a time, with a session
    resolving any conflicts. It is about every PR at once, so it has one schedule
    (``GlobalAutomationSchedule``) rather than one per ticket, and its runs are a kind of
    their own (``CronRunKind.REBASE_PRS``).

    Named ``...Kind`` rather than ``GlobalAutomation`` because the API's schema for one
    of these already has that name, and OpenAPI has only one namespace for both.
    """

    REBASE_PRS = "rebase_prs"


class GlobalAutomationSchedule(models.Model):
    """When one global automation runs by itself: a cron expression, and a switch.

    The same convention as ``AutomationSchedule``: there is no row until a person first
    touches the schedule, and no row reads as off with the default expression
    (``services.global_automations``). ``cron`` is five fields read in
    ``CRON_TIME_ZONE``; ``next_run_at`` is the slot the tick is waiting for, and null
    exactly when the schedule is off.
    """

    automation = models.CharField(
        max_length=20, choices=GlobalAutomationKind.choices, unique=True
    )
    enabled = models.BooleanField(default=False)
    cron = models.CharField(max_length=100)
    next_run_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class TimelineKind(models.TextChoices):
    COMMENT = "comment"
    STATUS_CHANGE = "status_change"
    FLAG_CHANGE = "flag_change"
    FIELD_CHANGE = "field_change"


class TimelineEntry(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="timeline")
    kind = models.CharField(max_length=20, choices=TimelineKind.choices)
    actor_session_id = models.CharField(max_length=255)
    body = models.TextField()
    from_status = models.CharField(max_length=100, null=True, blank=True)
    to_status = models.CharField(max_length=100, null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class RequirementKind(models.TextChoices):
    FUNCTIONAL = "functional"
    NON_FUNCTIONAL = "non_functional"


class Requirement(models.Model):
    """One thing a ticket's work has to do (functional) or be (non-functional).

    A requirement is a sentence a person or a session wrote down, so that "is this
    ticket done?" can be asked of the code one sentence at a time. The wording is never
    edited: a verdict is about the exact words it was given, so a requirement that
    needs rewording is removed and added again, and starts with no verdict.
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="requirements")
    kind = models.CharField(max_length=20, choices=RequirementKind.choices)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class RequirementVerdict(models.TextChoices):
    """What a session concluded about one requirement.

    ``unknown`` is a real answer, not a failure: a requirement such as "p95 stays
    under 200ms" cannot be judged by reading code, and a session that says so is more
    use than one that guesses.
    """

    SATISFIED = "satisfied"
    PARTIAL = "partial"
    NOT_SATISFIED = "not_satisfied"
    UNKNOWN = "unknown"


class RequirementCheck(models.Model):
    """One session's verdict on one requirement, and the code it was reached against.

    Rows are only ever added. The code moves on and a requirement that was not
    satisfied on Monday is satisfied by Thursday, so each check keeps the commit the
    checkout was on and when it was read; the newest is the requirement's standing.
    """

    requirement = models.ForeignKey(
        Requirement, on_delete=models.CASCADE, related_name="checks"
    )
    verdict = models.CharField(max_length=20, choices=RequirementVerdict.choices)
    # Why, in the session's words: the files and behaviour it judged by.
    evidence = models.TextField(blank=True, default="")
    # The run that reached the verdict, kept so a reader can resume its transcript;
    # null once that session row is gone.
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requirement_checks",
    )
    # ``HEAD`` of the checkout the session ran in, read before it started. Blank when
    # the directory was not a git checkout.
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    # When the session was started, which is when the commit was read.
    checked_at = models.DateTimeField()

    class Meta:
        # Newest first: the first row is the requirement's standing.
        ordering = ["-checked_at", "-id"]


class Question(models.Model):
    """Something somebody wants to know about a ticket, put to a session on request.

    Like a requirement, the wording is never edited: an answer is to the words that
    were asked.
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="questions")
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class QuestionAnswer(models.Model):
    """One asking of a question: what the session answered, and against which code.

    Rows are only ever added, for the reason ``RequirementCheck`` rows are: the same
    question has a different answer once the code has moved, so every asking keeps the
    session that was asked, the commit its checkout was on, and when.
    """

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="answers")
    answer = models.TextField()
    # The session that was asked, kept so a reader can resume its transcript; null once
    # that session row is gone.
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="question_answers",
    )
    # ``HEAD`` of the checkout the session ran in, read before it started. Blank when
    # the directory was not a git checkout.
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    # When the session was started, which is when the question was put to it.
    asked_at = models.DateTimeField()

    class Meta:
        # Newest first: the first row is the answer as it stands.
        ordering = ["-asked_at", "-id"]


class TaskState(models.TextChoices):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


# States in which a task no longer holds up the tasks that depend on it.
FINISHED_TASK_STATES = (TaskState.DONE, TaskState.CANCELLED)


class Task(models.Model):
    """One small piece of a ticket's work, e.g. "write the migration".

    Tasks on a ticket form a DAG through ``depends_on``. The API keeps it acyclic and
    within one ticket; the columns cannot.
    """

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=500)
    description = models.TextField(default="", blank=True)
    state = models.CharField(
        max_length=20, choices=TaskState.choices, default=TaskState.TODO
    )
    depends_on = models.ManyToManyField(
        "self",
        through="TaskDependency",
        through_fields=("task", "depends_on"),
        symmetrical=False,
        related_name="dependents",
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]


class TaskDependency(models.Model):
    """An edge ``task -> depends_on``: ``task`` cannot be finished before ``depends_on``."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="dependency_links")
    depends_on = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="dependent_links"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task", "depends_on"], name="unique_task_dependency"
            ),
            models.CheckConstraint(
                condition=~models.Q(task=models.F("depends_on")),
                name="task_cannot_depend_on_itself",
            ),
        ]


class TaskHistoryKind(models.TextChoices):
    STATE_CHANGE = "state_change"
    FIELD_CHANGE = "field_change"
    # Where the task came from, written only when something other than a person made
    # it: a task a cron session derived from its own output has no other place to say
    # which run — and so which transcript — produced it.
    CREATED = "created"


class TaskHistoryEntry(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="history")
    kind = models.CharField(max_length=20, choices=TaskHistoryKind.choices)
    actor_session_id = models.CharField(max_length=255)
    body = models.TextField()
    from_state = models.CharField(max_length=20, null=True, blank=True)
    to_state = models.CharField(max_length=20, null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class CronRunStatus(models.TextChoices):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


class CronRunTrigger(models.TextChoices):
    API = "api"
    COMMAND = "command"


class CronRunKind(models.TextChoices):
    """Which of the cron's jobs a run is.

    ``scheduled`` is the clock: a system cron line hits ``POST /crons/tick`` every
    minute, and a run is started when a ticket's schedule has fallen due or a commit
    range is waiting to be explained. ``import`` reads Linear and GitHub for new
    tickets and pull requests, and only ever happens because a person pressed the
    button. They are separate kinds so an import in flight never makes the clock miss
    its minute, nor the other way round.

    ``on_demand`` is one automation run on one ticket because a person pressed its
    button. The run names both (``CronRun.ticket``, ``CronRun.automation``) and does
    that one job for that one ticket, whatever the ticket's schedules say.

    ``rebase_prs`` rebases every open pull request of ``GITHUB_USER`` onto ``main``. The
    tick starts one when the global schedule falls due, and a person can start one by
    hand; either way it is single flight like the other non-ticket kinds.
    """

    IMPORT = "import"
    SCHEDULED = "scheduled"
    ON_DEMAND = "on_demand"
    REBASE_PRS = "rebase_prs"


class CronRun(models.Model):
    """One run of the cron: a tick's worth of due schedules, an import, or one job asked for.

    A row exists from the moment a run starts, so a run that dies mid-flight is still
    visible as ``running`` rather than vanishing. ``pid`` is the worker process, kept so
    a later slice can tell a stalled run from a live one; it is null when the run is not
    driven by a detached worker.
    """

    status = models.CharField(
        max_length=20, choices=CronRunStatus.choices, default=CronRunStatus.RUNNING
    )
    trigger = models.CharField(max_length=20, choices=CronRunTrigger.choices)
    kind = models.CharField(
        max_length=20, choices=CronRunKind.choices, default=CronRunKind.SCHEDULED
    )
    summary = models.TextField(default="", blank=True)
    error = models.TextField(default="", blank=True)
    pid = models.IntegerField(null=True, blank=True)
    # What an ``on_demand`` run was asked to do, and to which ticket; both null on the
    # other two kinds, which are not about any one ticket. The job is either one of
    # the cron's automations or a ``TicketCheck``; the column keeps the name it had
    # when automations were the only thing a person could ask for.
    ticket = models.ForeignKey(
        Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="cron_runs"
    )
    automation = models.CharField(
        max_length=20,
        choices=[
            *Automation.choices,
            *TicketCheck.choices,
            *BriefSection.choices,
            *TicketPrompt.choices,
        ],
        null=True,
        blank=True,
    )
    # The one requirement or question a ``TicketCheck`` run is about, when a person
    # asked about just that one; null when the run works through the whole list. Not a
    # foreign key: the row may be removed while its run is in flight, and the run's
    # history should outlive it.
    target_id = models.PositiveIntegerField(null=True, blank=True)
    # What a person typed, for a ``custom_prompt`` run; blank on every other run. Kept
    # verbatim on the run because it is the run's whole instruction, and the ticket
    # page lists past prompts beside the sessions they started.
    prompt = models.TextField(default="", blank=True)
    # The model a person chose for the run's session (a ``fix_comments`` run); null on
    # every run whose session's model is fixed by the code that starts it.
    model = models.CharField(max_length=50, null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # Newest first: the API and the UI both want the latest run at the top.
        ordering = ["-started_at", "-id"]
        constraints = [
            # One run of each kind at a time. Two triggers can fire at once — the next
            # minute's tick while the last one is still working, two presses of the
            # import button — and a second run would start the same sessions twice. A
            # check in the view cannot promise that under a race, so the database
            # refuses the second row: the partial index only covers rows that are still
            # running, which leaves any number of finished and failed runs in the
            # history. It is keyed on the kind because the kinds are different jobs: an
            # import in flight is no reason for the minute's tick not to run.
            # On-demand runs are left out: each is about one ticket, and a brief asked
            # for on one ticket is no reason to refuse a triage asked for on another.
            models.UniqueConstraint(
                fields=["kind"],
                condition=models.Q(status=CronRunStatus.RUNNING)
                & ~models.Q(kind=CronRunKind.ON_DEMAND),
                name="one_running_cron_run_per_kind",
            ),
            # Their single flight is per ticket and automation instead: pressing the
            # same button twice must not pay for the same session twice. A check asked
            # about one item is its own job, keyed by the item, so asking one question
            # neither waits for nor joins the run that asks them all. Two constraints
            # rather than one over all three columns because a unique index treats
            # every null as distinct, which would let whole-list runs stack up.
            # A custom prompt is left out: two prompts are two different requests,
            # so a second one must start, not join the first. A comment fix is held
            # to it: it commits in the ticket's one checkout.
            models.UniqueConstraint(
                fields=["ticket", "automation"],
                condition=models.Q(
                    status=CronRunStatus.RUNNING,
                    kind=CronRunKind.ON_DEMAND,
                    target_id__isnull=True,
                )
                & ~models.Q(automation=TicketPrompt.CUSTOM_PROMPT),
                name="one_running_on_demand_run_per_ticket_automation",
            ),
            models.UniqueConstraint(
                fields=["ticket", "automation", "target_id"],
                condition=models.Q(
                    status=CronRunStatus.RUNNING,
                    kind=CronRunKind.ON_DEMAND,
                    target_id__isnull=False,
                ),
                name="one_running_on_demand_run_per_ticket_check_target",
            ),
        ]


class AlertKind(models.TextChoices):
    NEW_TICKET = "new_ticket"
    PR_TRIAGED = "pr_triaged"
    PR_UNLINKED = "pr_unlinked"
    CRON_ERROR = "cron_error"
    # A pull request the nightly rebase could not bring up to date with main.
    PR_REBASE_FAILED = "pr_rebase_failed"


class Alert(models.Model):
    """Something that happened unattended and wants a human to look at it.

    The cron runs without anyone watching, so anything it decides on its own — a ticket
    it imported, a step it had to skip — leaves an alert behind. Every link is nullable
    because an alert is about the event, not about any one row: a ``cron_error`` names a
    run and no ticket, a ``new_ticket`` names a ticket and no run.
    """

    kind = models.CharField(max_length=20, choices=AlertKind.choices)
    message = models.TextField()
    ticket = models.ForeignKey(
        Ticket, null=True, blank=True, on_delete=models.CASCADE, related_name="alerts"
    )
    session = models.ForeignKey(
        Session, null=True, blank=True, on_delete=models.SET_NULL, related_name="alerts"
    )
    cron_run = models.ForeignKey(
        CronRun, null=True, blank=True, on_delete=models.CASCADE, related_name="alerts"
    )
    # Named by string because PullRequest is declared further down this module.
    pull_request = models.ForeignKey(
        "PullRequest", null=True, blank=True, on_delete=models.CASCADE, related_name="alerts"
    )
    # Null until a human has seen it ("mark all viewed"); a viewed alert stays listed,
    # it just stops counting toward the nav badge.
    viewed_at = models.DateTimeField(null=True, blank=True)
    # Null until a human hides it. A hidden alert leaves the main list for the "hidden"
    # log; nothing is ever deleted.
    hidden_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Newest first: the UI shows the most recent alerts at the top.
        ordering = ["-created_at", "-id"]


class TicketBrief(models.Model):
    """Where the brief for a ticket landed on disk, as the session that wrote it said.

    The brief is two files a Claude Code session wrote, not rows in this database, so
    all that is kept here is the pointer a human opens it by. One per ticket, because a
    later run describes the same ticket again and replaces what it said.
    """

    ticket = models.OneToOneField(Ticket, on_delete=models.CASCADE, related_name="brief")
    md_path = models.TextField()
    html_path = models.TextField()
    # The run that produced it, kept so a reader can resume the transcript behind a
    # brief; null once that session row is gone.
    session = models.ForeignKey(
        Session, null=True, blank=True, on_delete=models.SET_NULL, related_name="briefs"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class TicketBriefSection(models.Model):
    """Where one tab of a ticket's brief landed on disk, written by a session of its own.

    Kept apart from ``TicketBrief`` because the two are different documents: a section
    written today must not replace the full brief a person may still be reading, nor
    the other way round. One per ticket and section, because a later run of the same
    section describes it again and replaces what it said.
    """

    ticket = models.ForeignKey(
        Ticket, on_delete=models.CASCADE, related_name="brief_sections"
    )
    section = models.CharField(max_length=20, choices=BriefSection.choices)
    md_path = models.TextField()
    html_path = models.TextField()
    # The run that produced it, kept so a reader can resume the transcript behind it;
    # null once that session row is gone.
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="brief_sections",
    )
    # When it was last written: a rerun replaces the row in place, so this moves.
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "section"], name="one_brief_section_per_ticket"
            )
        ]


class PullRequestState(models.TextChoices):
    """What GitHub says has become of a pull request, as a row stores it.

    ``gh`` shouts the state and this app lower-cases it on the way in, so these are the
    stored values exactly. The vocabulary lives beside the column rather than in the
    services that ask about it, because "still in flight" was otherwise spelled out
    once by the importer and again by triage, and two spellings of one state can drift.

    ``state`` itself carries no ``choices``: GitHub owns this word, so a state this app
    has not heard of yet must still be storable rather than refused by a validator.
    """

    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class PullRequest(models.Model):
    """A pull request on GitHub, as this app last saw it.

    GitHub numbers pull requests per repository, so ``(repo, number)`` is the identity
    and the id GitHub itself would use; the row is a cache of a thing this app does not
    own and can never write to. Everything from GitHub is refreshed on every import, so
    nothing here is edited by hand, with one exception: ``ticket`` is the link between
    GitHub's world and this one, and a human may correct a guess the cron got wrong.
    """

    repo = models.CharField(max_length=255)
    number = models.IntegerField()
    url = models.TextField()
    title = models.TextField()
    body = models.TextField(blank=True, default="")
    branch = models.CharField(max_length=255, blank=True, default="")
    head_sha = models.CharField(max_length=64, blank=True, default="")
    # One of ``PullRequestState``: ``gh`` shouts it, this API does not.
    state = models.CharField(max_length=20)
    author = models.CharField(max_length=255, blank=True, default="")
    # The ticket this PR is work on. Null until something links them, because a PR can
    # exist before anyone has raised the ticket for it.
    ticket = models.ForeignKey(
        "Ticket", null=True, blank=True, on_delete=models.SET_NULL, related_name="pull_requests"
    )
    # The last session that triaged this PR's comments; null until one has.
    last_triage_session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triaged_pull_requests",
    )
    # When the branch was last pushed, as near as GitHub will say: the committer date
    # of the newest commit on it. Null until an import has read the commits.
    last_pushed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repo", "number"], name="unique_pull_request")
        ]
        # Newest PR first within a repo: that is the order a person scans them in.
        ordering = ["repo", "-number"]


class DiffExplanation(models.Model):
    """Where the explanation of a PR's diff landed on disk, and which commit it explains.

    Like a ticket brief, the explanation is a file a Claude Code session wrote, so the
    row is only the pointer a human opens it by. One per pull request, because a later
    run explains the same PR again and replaces what it said. ``head_sha`` is the commit
    the run was pointed at — read before it started, not after — which is what lets the
    cron tell an up-to-date explanation from one a later push has made stale.
    """

    pull_request = models.OneToOneField(
        PullRequest, on_delete=models.CASCADE, related_name="explanation"
    )
    html_path = models.TextField()
    head_sha = models.CharField(max_length=64)
    # The run that produced it, kept so a reader can resume the transcript behind it;
    # null once that session row is gone.
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="diff_explanations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class CommitRangeExplanationStatus(models.TextChoices):
    """Where one asked-for explanation of a commit range has got to.

    ``pending`` is a request nobody has picked up; the next minute's tick takes those.
    ``running`` has a session working on it. ``done`` has a file to read. ``failed`` is
    a run that died or never could start, and is what a retry resets to ``pending``.
    """

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class CommitRangeExplanation(models.Model):
    """An explanation of the change between two commits of a PR, asked for by a person.

    Where a ``DiffExplanation`` is the whole PR, kept current by the cron, this is one
    fixed slice of its history — "what did this commit do", or "what changed between
    these two" — which never goes stale, because the commits it names never change.
    That is what makes it worth computing once and never again: the unique constraint
    below is the guarantee, so two clicks, two tabs or a click racing a retry all land
    on the one row rather than paying for the same session twice.

    The row is created ``pending`` by the API and picked up by the next minute's tick,
    because a session takes minutes and a request cannot wait for it. As with every
    session-written artefact the explanation itself is a file under ``CRON_WORK_DIR``,
    and the row is the pointer to it.
    """

    pull_request = models.ForeignKey(
        PullRequest, on_delete=models.CASCADE, related_name="commit_explanations"
    )
    # Full commit ids, normalised from the PR's own commit list, so a short sha and a
    # long one for the same commit can never make two rows.
    base_sha = models.CharField(max_length=64)
    head_sha = models.CharField(max_length=64)
    status = models.CharField(
        max_length=20,
        choices=CommitRangeExplanationStatus.choices,
        default=CommitRangeExplanationStatus.PENDING,
    )
    # Null until a run has written the file.
    html_path = models.TextField(null=True, blank=True)
    # The run that produced it (or died trying), so a reader can resume the transcript;
    # null until one has started, and once that session row is gone.
    session = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="commit_explanations",
    )
    # Why the last attempt failed, in words a person can act on; empty otherwise.
    error = models.TextField(default="", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # Oldest first: the cron works through requests in the order they were made.
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["pull_request", "base_sha", "head_sha"],
                name="one_explanation_per_commit_range",
            )
        ]


class PRCommentKind(models.TextChoices):
    """Which of GitHub's three feeds a comment came off.

    The feeds number their items separately, so the kind is half of a comment's
    identity: the same id can name an inline comment and a review.
    """

    REVIEW_COMMENT = "review_comment"
    ISSUE_COMMENT = "issue_comment"
    REVIEW = "review"


class PRComment(models.Model):
    """One thing somebody said on a pull request, as GitHub told it to us.

    Like its pull request, the row is a cache of something this app can never write to,
    so it is keyed by what GitHub calls it — the kind of feed plus the id from that feed
    — inside the PR it was said on. That identity is what makes reading a PR idempotent:
    re-reading a feed recognises every comment it already holds instead of doubling the
    conversation every time a schedule fires.

    ``triaged_by``/``triaged_at`` are the only columns this app writes on its own: they
    record that a triage session has already judged this comment, so the next run
    leaves it alone.
    """

    pull_request = models.ForeignKey(
        PullRequest, on_delete=models.CASCADE, related_name="comments"
    )
    kind = models.CharField(max_length=20, choices=PRCommentKind.choices)
    # GitHub's own id for the comment, within its feed.
    github_id = models.BigIntegerField()
    # The inline comment this one answers, so a thread can be rebuilt; null on the two
    # flat feeds and on the first comment of a thread.
    in_reply_to_id = models.BigIntegerField(null=True, blank=True)
    author = models.CharField(max_length=255, blank=True, default="")
    # As GitHub classifies the author, rather than guessed from a ``[bot]`` suffix.
    is_bot = models.BooleanField(default=False)
    body = models.TextField(blank=True, default="")
    # Where on the diff it hangs; blank on anything that is not an inline comment, and
    # the line is lost once the diff it pointed at is outdated.
    path = models.TextField(blank=True, default="")
    line = models.IntegerField(null=True, blank=True)
    url = models.TextField(blank=True, default="")
    # The few lines of the diff an inline comment hangs off, as GitHub quotes them;
    # blank on the two flat feeds. Kept because a comment like "this can be nil" means
    # nothing without the code it is about, and the line may have moved since.
    diff_hunk = models.TextField(blank=True, default="")
    # The session that triaged it; null until one has.
    triaged_by = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triaged_comments",
    )
    triaged_at = models.DateTimeField(null=True, blank=True)
    # What the ``triaged_by`` session concluded about this comment: the triage skill's
    # item for it, verbatim (``triage.store_judgements``). Null for a comment nobody
    # judged, and for one judged before judgements were kept here, whose item is only
    # in that run's analysis file.
    triage = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["pull_request", "kind", "github_id"], name="unique_pr_comment"
            )
        ]
        # Oldest first: a conversation reads in the order it was written.
        ordering = ["id"]


class CommentFixStatus(models.TextChoices):
    """Where one comment stands in one fix run.

    ``running`` until the run's session reports. ``fixed`` has a commit pushed and,
    normally, a reply on GitHub naming it. ``skipped`` is the session deciding no
    change was warranted, which is an answer, not a failure: it left no commit and no
    reply. ``failed`` is everything else — the session died, the push was refused, the
    checkout was on the wrong branch — and ``note`` says which.
    """

    RUNNING = "running"
    FIXED = "fixed"
    SKIPPED = "skipped"
    FAILED = "failed"


class CommentFix(models.Model):
    """One review comment a fix run was asked to address, and what became of it.

    A ``fix_comments`` run is about several comments at once, and each comes out
    differently, so the outcome is kept per comment rather than on the run. Rows are
    only ever added: the newest fix on a comment is its standing, and an older one is
    the history of earlier attempts.
    """

    run = models.ForeignKey(CronRun, on_delete=models.CASCADE, related_name="comment_fixes")
    comment = models.ForeignKey(PRComment, on_delete=models.CASCADE, related_name="fixes")
    status = models.CharField(
        max_length=20, choices=CommentFixStatus.choices, default=CommentFixStatus.RUNNING
    )
    # The full id of the commit that fixed it; blank unless ``fixed``.
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    # The reply the session left on GitHub naming the commit; blank when it left none.
    reply_url = models.TextField(blank=True, default="")
    # What the session said about this comment, or why the fix failed.
    note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "comment"], name="one_fix_per_run_comment")
        ]
        # Newest first: the first row is the comment's standing.
        ordering = ["-created_at", "-id"]
