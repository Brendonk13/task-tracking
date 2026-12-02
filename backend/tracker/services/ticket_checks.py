"""A ticket's requirements and questions, and the sessions that are asked about them.

A ticket carries two lists a person or a session writes down: what the work has to
satisfy (requirements, functional and non-functional) and what somebody wants to know
(questions). Neither says anything on its own. The ticket page has a button per list
that starts one read-only Claude Code session in the ticket's checkout: the
requirements check says, for each requirement, whether the code satisfies it; the
questions run answers each question.

Both are ``models.TicketCheck`` jobs, run through the on-demand machinery the cron's
automations use (``services.on_demand``, ``crons.ON_DEMAND_STEPS``). What the session
concludes is stored as rows that are only ever added — a verdict or an answer is about
the code at one commit, so each keeps the session that reached it, the commit the
checkout was on and when.

Nothing a session says is trusted to be complete: it is handed ids and must hand them
back, an id it invents is dropped, and one it leaves out is reported beside the button
rather than passed over in silence.
"""

from django.conf import settings

from tracker import models
from tracker.integrations import processes
from tracker.integrations.claude_runner import (
    LINEAR_READ_TOOLS,
    LINEAR_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import briefs, sessions
from tracker.services import tickets as ticket_service

CHECK_MODEL = "opus"
CHECK_EFFORT = "high"

CHECK_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git diff:*)",
    "Bash(git status:*)",
    "Bash(git blame:*)",
    "Bash(git rev-parse:*)",
    "Bash(git merge-base:*)",
    "Bash(git rev-list:*)",
    "Bash(git ls-files:*)",
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(ls:*)",
    "Bash(rg:*)",
    "Bash(grep:*)",
    *LINEAR_READ_TOOLS,
)
"""Everything a check may touch: reading the checkout, its history, and the ticket.

A check writes nothing at all — its whole output is the structured answer — so unlike
a brief there is no ``Write`` or ``Edit`` here and no permission mode that would
accept one.
"""

CHECK_DISALLOWED_TOOLS = (
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh api:*)",
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git stash:*)",
    "Bash(git rebase:*)",
    "Bash(git reset:*)",
    *LINEAR_WRITE_TOOLS,
)
"""Every way a check could change something, named so the list can be audited.

It is the triage deny list with the file writes added and ``gh api`` shut outright: a
check reads a pull request with ``gh pr view`` and ``gh pr diff`` and needs nothing
else from GitHub. The verdicts are recorded against the commit the checkout was on
when the run began, so anything that moves ``HEAD`` or the working tree is denied along
with the writes: a session that switched branch would be judging code other than the
code it is on record as having judged.
"""

CHECK_SYSTEM_PROMPT = (
    "Automated run from task-tracking. READ-ONLY: never create, edit or delete a file, "
    "never change git state (no checkout, switch, stash, reset, commit or push), and "
    "never create, update or comment on anything in Linear, GitHub or Slack. Work from "
    "the code as it is in this checkout. Run one plain command per Bash call: no "
    "command substitution ($(...) or backticks), no pipes, no && or ; chains. Such "
    "commands cannot be checked against the allow list and are always denied; to use "
    "one command's output in another, run the first and copy its output literally."
)
"""The same rule as the deny list, in words the model itself reads.

The shell rule is there because a run has no one to answer a permission prompt: a
command whose parts cannot be checked before it runs (``$(git merge-base HEAD main)``)
is denied outright, and a session that did not know why would keep retrying it.
"""

REQUIREMENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "verdict": {
                        "type": "string",
                        "enum": list(models.RequirementVerdict.values),
                    },
                    "evidence": {"type": "string"},
                },
                "required": ["id", "verdict", "evidence"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["results", "summary"],
}
"""One verdict per requirement, keyed by the id the prompt gave it."""

QUESTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "answer": {"type": "string"},
                },
                "required": ["id", "answer"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["answers", "summary"],
}
"""One answer per question, keyed by the id the prompt gave it."""

KIND_LABELS = {
    models.RequirementKind.FUNCTIONAL: "functional",
    models.RequirementKind.NON_FUNCTIONAL: "non-functional",
}
"""What each kind of requirement is called in a sentence."""


# ---- the two lists ----


def add_requirement(
    ticket: models.Ticket,
    kind: models.RequirementKind,
    text: str,
    actor_session_id: str,
    actor_name: str,
) -> models.Requirement:
    """Write a requirement down on the ticket, and say who did on the timeline."""
    requirement = models.Requirement.objects.create(ticket=ticket, kind=kind, text=text)
    ticket_service.record(
        ticket,
        models.TimelineKind.FIELD_CHANGE,
        actor_session_id,
        f"{actor_name} added a {KIND_LABELS[kind]} requirement: {text}",
    )
    ticket.save()
    return requirement


def remove_requirement(
    requirement: models.Requirement, actor_session_id: str, actor_name: str
) -> None:
    """Take a requirement, and every verdict on it, off the ticket.

    The timeline entry quotes the wording, because once the row is gone the entry is
    the only record of what was dropped.
    """
    ticket = requirement.ticket
    ticket_service.record(
        ticket,
        models.TimelineKind.FIELD_CHANGE,
        actor_session_id,
        f"{actor_name} removed a {KIND_LABELS[requirement.kind]} requirement: "
        f"{requirement.text}",
    )
    requirement.delete()
    ticket.save()


def add_question(
    ticket: models.Ticket, text: str, actor_session_id: str, actor_name: str
) -> models.Question:
    """Write a question down on the ticket, and say who did on the timeline."""
    question = models.Question.objects.create(ticket=ticket, text=text)
    ticket_service.record(
        ticket,
        models.TimelineKind.FIELD_CHANGE,
        actor_session_id,
        f"{actor_name} added a question: {text}",
    )
    ticket.save()
    return question


def remove_question(
    question: models.Question, actor_session_id: str, actor_name: str
) -> None:
    """Take a question, and every answer to it, off the ticket."""
    ticket = question.ticket
    ticket_service.record(
        ticket,
        models.TimelineKind.FIELD_CHANGE,
        actor_session_id,
        f"{actor_name} removed a question: {question.text}",
    )
    question.delete()
    ticket.save()


# ---- what a session is told ----


def ticket_name(ticket: models.Ticket) -> str:
    """What a person calls the ticket: its Linear key, or its number here."""
    return ticket.linear_identifier or f"ticket {ticket.id}"


def head_commit(directory: str) -> str:
    """The commit ``directory`` has checked out, or ``""`` when it is not a checkout.

    Read before the session is started, not after: it is what the session's verdicts
    are recorded against, and a commit made while the session was reading would
    otherwise be credited with a judgement of the code before it.
    """
    try:
        completed = processes.run(
            ["git", "rev-parse", "HEAD"],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except OSError:
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or "").strip()


def ticket_context(ticket: models.Ticket, directory: str, commit: str) -> str:
    """What the session is told about the ticket before it is given its list.

    The description and the pull requests are context for where to look, and the
    prompts say so: a session that took a PR's description as proof would be checking
    the claim rather than the code.
    """
    lines = [f"Ticket: {ticket_name(ticket)} — {ticket.title}"]
    if ticket.linear_url:
        lines.append(f"Linear issue: {ticket.linear_url}")
    for pull_request in ticket.pull_requests.all():
        branch = f", branch {pull_request.branch}" if pull_request.branch else ""
        lines.append(
            f"Pull request: {pull_request.url} ({pull_request.state}{branch})"
        )
    at = f" at commit {commit}" if commit else ""
    lines.append(f"Checkout: {directory}{at}")
    if ticket.description.strip():
        lines.append(f"Description:\n{ticket.description.strip()}")
    return "\n".join(lines)


def numbered(rows) -> str:
    """Each row as ``[id] text``: the id is how the answer is matched back to it."""
    return "\n".join(f"[{row.id}] {row.text}" for row in rows)


def requirements_prompt(
    ticket: models.Ticket,
    requirements: list[models.Requirement],
    directory: str,
    commit: str,
) -> str:
    """Ask for a verdict on every requirement, judged against the checkout itself."""
    sections = []
    for kind, heading in (
        (models.RequirementKind.FUNCTIONAL, "Functional requirements"),
        (models.RequirementKind.NON_FUNCTIONAL, "Non-functional requirements"),
    ):
        of_kind = [row for row in requirements if row.kind == kind]
        if of_kind:
            sections.append(f"{heading}:\n{numbered(of_kind)}")
    return "\n\n".join(
        [
            "Check whether the work on this ticket satisfies each of its requirements.",
            ticket_context(ticket, directory, commit),
            "Judge every requirement against the code as it stands in this checkout, "
            "uncommitted changes included. Read the code: the ticket and the pull "
            "requests tell you where to look, not what is true.",
            "Answer with one result per requirement, carrying the id in square "
            "brackets before it, and one verdict:\n"
            "- satisfied: the code does all of it.\n"
            "- partial: the code does some of it. Say what is missing.\n"
            "- not_satisfied: the code does none of it, or contradicts it.\n"
            "- unknown: reading this checkout cannot decide it (it needs a "
            "measurement, a running system or a person). Say what would decide it.\n"
            "Give the evidence for each verdict in a few sentences, naming the files "
            "and lines (path:line) you judged by.",
            *sections,
        ]
    )


def questions_prompt(
    ticket: models.Ticket,
    questions: list[models.Question],
    directory: str,
    commit: str,
) -> str:
    """Ask for an answer to every question, checked against this branch's changes.

    Unlike the requirements check, the ticket is not restated: the session gets the
    Linear link and reads the issue itself if it needs to. ``directory`` and
    ``commit`` are unused, and kept so both prompts are built the same way.
    """
    if ticket.linear_url:
        about = f"Linear ticket: {ticket.linear_url}"
    else:
        about = f"Ticket: {ticket_name(ticket)} — {ticket.title}"
    return "\n\n".join(
        [
            about,
            "Answer each of the questions below. Verify every answer against the "
            "current changes on this branch: what it changes compared to its base "
            "branch (`git diff main...HEAD`, using the right base if it is not main) "
            "and any uncommitted changes (`git diff HEAD`). Name the files and lines "
            "(path:line) an answer rests on. When the code cannot answer a question, "
            "say so and say who or what could. Do not guess.",
            "Do not change anything: no file edits, no git changes, and no writes to "
            "Linear, GitHub or anywhere else.",
            "Answer with one answer per question, carrying the id in square brackets "
            "before it.",
            f"Questions:\n{numbered(questions)}",
        ]
    )


# ---- running one ----


def start_session(
    run: models.CronRun,
    ticket: models.Ticket,
    purpose: models.SessionPurpose,
    build_prompt,
    schema: dict,
) -> tuple[models.Session, ClaudeResult, str]:
    """Run one read-only session about the ticket; return it, its result and the commit.

    The session runs where the ticket's work is: the checkout chosen for the ticket,
    else the default one (``sessions.directory_for``). The commit is read and the
    session row written before the process starts, as for every managed run.
    ``build_prompt`` is given the directory and the commit, so the prompt names the
    code the verdicts will be recorded against.
    """
    directory = sessions.directory_for(ticket, briefs.repo_directory())
    commit = head_commit(directory)
    session = sessions.create_managed_session(
        purpose=purpose,
        directory=directory,
        model=CHECK_MODEL,
        effort=CHECK_EFFORT,
        ticket=ticket,
        cron_run=run,
    )
    result = ClaudeRunner(settings.CLAUDE_BIN).run(
        ClaudeRequest(
            prompt=build_prompt(directory, commit),
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            json_schema=schema,
            allowed_tools=CHECK_ALLOWED_TOOLS,
            disallowed_tools=CHECK_DISALLOWED_TOOLS,
            append_system_prompt=CHECK_SYSTEM_PROMPT,
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )
    return session, result, commit


def by_id(structured, key: str) -> dict[int, dict]:
    """The items the session handed back under ``key``, keyed by the id each names.

    Lenient on purpose: the schema is a request, not a guarantee, and an unattended
    run must not raise over an answer that is the wrong shape. Anything that is not an
    object with a whole-number id is dropped, and the first item for an id wins.
    """
    items = structured.get(key) if isinstance(structured, dict) else None
    found: dict[int, dict] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            item_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        found.setdefault(item_id, item)
    return found


def record_left_out(
    session: models.Session,
    ticket: models.Ticket,
    *,
    what: str,
    gap: str,
    left: int,
    of: int,
) -> models.Alert:
    """Say that a run which did finish passed over some of what it was asked.

    The run ends ``finished`` either way, so without this a requirement the session
    skipped would simply keep its old verdict and look freshly checked. The alert is
    read back beside the button (``on_demand.problems``).
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        ticket=ticket,
        session=session,
        cron_run=session.cron_run,
        message=f"{what} for {ticket_name(ticket)}: {left} of {of} {gap}.",
    )


def close(
    session: models.Session,
    ticket: models.Ticket,
    result: ClaudeResult,
    *,
    what: str,
    gap: str,
    recorded: int,
    asked: int,
) -> None:
    """Close the session out and report whatever it did not answer."""
    structured = result.structured if isinstance(result.structured, dict) else {}
    summary = structured.get("summary")
    sessions.finish_session(
        session,
        last_message=result.result_text,
        summary=summary if isinstance(summary, str) else "",
    )
    if recorded < asked:
        record_left_out(
            session, ticket, what=what, gap=gap, left=asked - recorded, of=asked
        )


def of_run(rows, run: models.CronRun):
    """The rows a run is about: the one it was asked about, or the whole list.

    A run about one item whose row has since been removed gets an empty list, and so
    does nothing, as a run of an emptied list does.
    """
    if run.target_id is not None:
        return rows.filter(id=run.target_id)
    return rows.all()


def check_requirements(run: models.CronRun) -> list[models.RequirementCheck]:
    """Have one session judge the run's requirements; record each verdict.

    The run's requirements are every one on its ticket, or the one it was asked about.

    A run that died records nothing but its failure. One that finished records a check
    for every requirement it gave a known verdict on, all against the commit and the
    moment the session started at.
    """
    ticket = run.ticket
    requirements = list(of_run(ticket.requirements, run)) if ticket is not None else []
    if not requirements:
        return []
    what = "Requirements check"
    session, result, commit = start_session(
        run,
        ticket,
        models.SessionPurpose.REQUIREMENTS_CHECK,
        lambda directory, commit: requirements_prompt(
            ticket, requirements, directory, commit
        ),
        REQUIREMENTS_SCHEMA,
    )
    if not result.ok:
        sessions.record_failure(
            session,
            result,
            ticket=ticket,
            message=(
                f"{what} for {ticket_name(ticket)} failed: "
                f"{sessions.failure_reason(result)}"
            ),
        )
        return []
    results = by_id(result.structured, "results")
    checks = []
    for requirement in requirements:
        item = results.get(requirement.id, {})
        verdict = item.get("verdict")
        if verdict not in models.RequirementVerdict.values:
            continue
        evidence = item.get("evidence")
        checks.append(
            models.RequirementCheck.objects.create(
                requirement=requirement,
                verdict=verdict,
                evidence=evidence.strip() if isinstance(evidence, str) else "",
                session=session,
                commit_sha=commit,
                checked_at=session.created_at,
            )
        )
    close(
        session,
        ticket,
        result,
        what=what,
        gap="requirements got no verdict",
        recorded=len(checks),
        asked=len(requirements),
    )
    return checks


def ask_questions(run: models.CronRun) -> list[models.QuestionAnswer]:
    """Have one session answer the run's questions; record each answer.

    The run's questions are every one on its ticket, or the one it was asked about.

    Every question is asked every time. An answer is about the code at one commit, so
    the earlier ones are kept beside the new one rather than replaced by it.
    """
    ticket = run.ticket
    questions = list(of_run(ticket.questions, run)) if ticket is not None else []
    if not questions:
        return []
    what = "Questions"
    session, result, commit = start_session(
        run,
        ticket,
        models.SessionPurpose.TICKET_QUESTIONS,
        lambda directory, commit: questions_prompt(ticket, questions, directory, commit),
        QUESTIONS_SCHEMA,
    )
    if not result.ok:
        sessions.record_failure(
            session,
            result,
            ticket=ticket,
            message=(
                f"{what} for {ticket_name(ticket)} failed: "
                f"{sessions.failure_reason(result)}"
            ),
        )
        return []
    given = by_id(result.structured, "answers")
    answers = []
    for question in questions:
        answer = given.get(question.id, {}).get("answer")
        if not isinstance(answer, str) or not answer.strip():
            continue
        answers.append(
            models.QuestionAnswer.objects.create(
                question=question,
                answer=answer.strip(),
                session=session,
                commit_sha=commit,
                asked_at=session.created_at,
            )
        )
    close(
        session,
        ticket,
        result,
        what=what,
        gap="questions got no answer",
        recorded=len(answers),
        asked=len(questions),
    )
    return answers
