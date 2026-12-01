from django.db import models


class SessionPurpose(models.TextChoices):
    MANUAL = "manual"
    TICKET_BRIEF = "ticket_brief"
    PR_TRIAGE = "pr_triage"
    DIFF_EXPLANATION = "diff_explanation"
    REQUIREMENTS_CHECK = "requirements_check"
    TICKET_QUESTIONS = "ticket_questions"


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
    """What the cron does to a ticket unasked, each of which one ticket can switch off.

    The cron treats every ticket alike, and that is wrong for some of them: a ticket
    somebody else is really driving does not want its review comments triaged, and one
    that is understood already does not want a paid brief. So each automation has a
    switch per ticket (``Ticket.auto_<value>``), on unless a person turns it off.

    Only standing work is listed here — what happens because a clock ticked. Something
    a person asks for by name (a commit range explained, a Linear URL imported) is not
    an automation and has no switch: asking was the request.
    """

    TICKET_BRIEF = "ticket_brief"
    PR_TRIAGE = "pr_triage"
    EXPLAIN_DIFF = "explain_diff"


class TicketCheck(models.TextChoices):
    """What a session can be asked to work out about a ticket, on request only.

    ``requirements`` judges each of the ticket's requirements against the code as it
    stands; ``questions`` answers each of its questions. Neither is an ``Automation``:
    no clock ever runs them, so there is no switch to turn off. They share the
    automations' on-demand machinery all the same — a button, an ``on_demand``
    ``CronRun`` naming the ticket and the check, a detached worker — because a session
    takes minutes whoever asked for it.
    """

    REQUIREMENTS = "requirements"
    QUESTIONS = "questions"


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
    # it and every pass refreshes it — and blank for a ticket that never came from Linear.
    linear_state_name = models.CharField(max_length=100, blank=True, default="")
    linear_state_type = models.CharField(max_length=50, blank=True, default="")
    status = models.ForeignKey(
        Status, null=True, blank=True, on_delete=models.PROTECT, related_name="tickets"
    )
    needs_human_eyes = models.BooleanField(default=False)
    # One switch per ``Automation``, named ``auto_<value>`` (``services.automations``
    # reads them by that name). On by default: off is something a person chose for
    # this ticket, and the cron then passes the ticket over for that one job.
    auto_ticket_brief = models.BooleanField(default=True)
    auto_pr_triage = models.BooleanField(default=True)
    auto_explain_diff = models.BooleanField(default=True)
    # The checkout this ticket's sessions run in, when a person chose one at import.
    # Blank for every other ticket, which means the configured default
    # (``services.sessions.directory_for`` is the one place that reads it).
    working_directory = models.TextField(blank=True, default="")
    tags = models.ManyToManyField(Tag, related_name="tickets", blank=True)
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

    ``pass`` is the fifteen-minute pass over Linear and GitHub. ``explain_diffs`` is the
    minute-by-minute check of the pull requests someone asked to have explained. They
    are separate kinds rather than one pass because they run on different clocks: a
    minute cron that had to wait out a pass would miss its minute, and a pass that had
    to wait for an explanation would skip a quarter hour.

    ``on_demand`` is neither clock: one automation run on one ticket because a person
    pressed its button. The run names both (``CronRun.ticket``, ``CronRun.automation``)
    and does that one job for that one ticket, whatever the ticket's switches say.
    """

    PASS = "pass"
    EXPLAIN_DIFFS = "explain_diffs"
    ON_DEMAND = "on_demand"


class CronRun(models.Model):
    """One pass of the cron over its configured work.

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
        max_length=20, choices=CronRunKind.choices, default=CronRunKind.PASS
    )
    summary = models.TextField(default="", blank=True)
    error = models.TextField(default="", blank=True)
    pid = models.IntegerField(null=True, blank=True)
    # What an ``on_demand`` run was asked to do, and to which ticket; both null on the
    # two clock-driven kinds, which work through every ticket. The job is either one of
    # the cron's automations or a ``TicketCheck``; the column keeps the name it had
    # when automations were the only thing a person could ask for.
    ticket = models.ForeignKey(
        Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="cron_runs"
    )
    automation = models.CharField(
        max_length=20,
        choices=[*Automation.choices, *TicketCheck.choices],
        null=True,
        blank=True,
    )
    started_at = models.DateTimeField(auto_now_add=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # Newest first: the API and the UI both want the latest run at the top.
        ordering = ["-started_at", "-id"]
        constraints = [
            # One run of each kind at a time. Two triggers can fire at once — a system
            # cron line and the frontend button — and a second pass would import the
            # same tickets and spawn the same sessions twice. A check in the view cannot
            # promise that under a race, so the database refuses the second row: the
            # partial index only covers rows that are still running, which leaves any
            # number of finished and failed runs in the history. It is keyed on the kind
            # because the kinds are different jobs on different clocks: a pass in
            # flight is no reason for the minute's explain-diffs check not to run.
            # On-demand runs are left out: each is about one ticket, and a brief asked
            # for on one ticket is no reason to refuse a triage asked for on another.
            models.UniqueConstraint(
                fields=["kind"],
                condition=models.Q(status=CronRunStatus.RUNNING)
                & ~models.Q(kind=CronRunKind.ON_DEMAND),
                name="one_running_cron_run_per_kind",
            ),
            # Their single flight is per ticket and automation instead: pressing the
            # same button twice must not pay for the same session twice.
            models.UniqueConstraint(
                fields=["ticket", "automation"],
                condition=models.Q(
                    status=CronRunStatus.RUNNING, kind=CronRunKind.ON_DEMAND
                ),
                name="one_running_on_demand_run_per_ticket_automation",
            ),
        ]


class AlertKind(models.TextChoices):
    NEW_TICKET = "new_ticket"
    PR_TRIAGED = "pr_triaged"
    PR_UNLINKED = "pr_unlinked"
    CRON_ERROR = "cron_error"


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
    """A pull request on GitHub, as the last cron pass saw it.

    GitHub numbers pull requests per repository, so ``(repo, number)`` is the identity
    and the id GitHub itself would use; the row is a cache of a thing this app does not
    own and can never write to. Everything from GitHub is refreshed on every pass, so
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
    # The second hand-set column: how often, in minutes, a person wants this PR's diff
    # explained again. Null means nobody asked, so the explain-diffs cron leaves it be.
    explain_diff_interval_minutes = models.PositiveIntegerField(null=True, blank=True)
    # When the explain-diffs cron last asked GitHub about this PR; null until it has,
    # which is also what makes a PR that was just switched on due at once.
    explain_diff_checked_at = models.DateTimeField(null=True, blank=True)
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

    ``pending`` is a request nobody has picked up; the explain-diffs cron takes those.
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

    The row is created ``pending`` by the API and picked up by the explain-diffs cron,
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
    — inside the PR it was said on. That identity is what makes a cron pass idempotent:
    re-reading a feed recognises every comment it already holds instead of doubling the
    conversation every fifteen minutes.

    ``triaged_by``/``triaged_at`` are the only columns this app writes on its own: they
    record that a triage session has already answered this comment, so the next pass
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
    # The session that triaged it; null until one has.
    triaged_by = models.ForeignKey(
        Session,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triaged_comments",
    )
    triaged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["pull_request", "kind", "github_id"], name="unique_pr_comment"
            )
        ]
        # Oldest first: a conversation reads in the order it was written.
        ordering = ["id"]
