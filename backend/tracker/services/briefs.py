"""Ticket briefs: a headless ``/ticket-brief`` session for a ticket a person asked about.

A ticket that arrives from Linear is a wall of text nobody has read yet. A brief hands
it to a Claude Code session so the background work is done before a human starts on
it. No clock writes one: a brief is paid work about one ticket, so it is written when
a person presses the ticket's button (an ``on_demand`` run), and only then. The session
runs in the repository the brief is written about, because the skill reads that code.
"""

from pathlib import Path

from django.conf import settings

from tracker import models
from tracker.integrations.claude_runner import (
    LINEAR_READ_TOOLS,
    LINEAR_WRITE_TOOLS,
    MCP_READ_TOOLS,
    MCP_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import sessions

BRIEF_MODEL = "opus"
BRIEF_EFFORT = "high"
BRIEF_PERMISSION_MODE = "acceptEdits"

BRIEF_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "Write",
    "Edit",
    "WebFetch",
    "Bash(python3:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git diff:*)",
    "Bash(ls:*)",
    "Bash(rg:*)",
    "Bash(grep:*)",
    "Bash(fd:*)",
    *LINEAR_READ_TOOLS,
    *MCP_READ_TOOLS,
)
"""Everything a brief run is allowed to touch.

Reading the ticket and the code it names is the whole job, so the list is the reading
tools plus Linear's query side; ``Write``/``Edit`` are here because the brief itself is
two files, and the deny list and the system prompt are what keep them pointed at the
briefs directory. Linear's tools are named for every server Linear's MCP goes by
(``claude_runner.LINEAR_MCP_SERVERS``): a run allowed only the name this machine does
not have is denied the ticket it was started to read.

Every other MCP server is opened whole (``claude_runner.MCP_READ_TOOLS``), because a
ticket's background is wherever the people who wrote it left it — a Slack thread, a
Notion page, a Datadog monitor, a LaunchDarkly flag — and the tools that change those
are taken back out by the deny list below. ``fd`` is here because the user's own
instructions tell every session to search with it.
"""

BRIEF_DISALLOWED_TOOLS = (
    *LINEAR_WRITE_TOOLS,
    *MCP_WRITE_TOOLS,
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git checkout:*)",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh api -X:*)",
)
"""Every way a brief run could change something outside itself.

``--permission-prompts none`` denies silently, so nothing here would ever surface as a
question to a human — an omission would simply be allowed. The list is therefore named
rather than inlined, so that a reader can audit it against §6 at a glance.
"""

BRIEF_SYSTEM_PROMPT = (
    "Automated run from task-tracking. READ-ONLY on Linear, GitHub, Slack, Notion, "
    "Datadog and LaunchDarkly: never create, update, comment on, or archive anything. "
    "Write only under {briefs_dir}. Never write inside the repository. "
    "Nobody can approve a command, so keep every Bash call to one plain command: "
    "no shell variables, no command substitution, no chains of ; or &&. "
    "A command that needs approval is denied, not asked about."
)
"""The same rule as the deny list, in words the model itself reads."""

BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "md_path": {"type": "string"},
        "html_path": {"type": "string"},
        "next_step": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["md_path", "html_path", "next_step", "summary"],
}
"""What the run has to hand back.

The brief itself is two files on disk, so the only thing the cron needs from the
process is where they landed — plus enough of the verdict to show on the ticket
without opening the HTML.
"""


def brief_prompt(ticket: models.Ticket) -> str:
    """Ask the skill for the brief, by the identifier a person would name it with."""
    return (
        f"/ticket-brief {ticket.linear_identifier}\n"
        f"Write the brief into {settings.BRIEFS_DIR} (default naming)."
    )


def brief_system_prompt() -> str:
    """The read-only rule, naming the one directory this run may write to."""
    return BRIEF_SYSTEM_PROMPT.format(briefs_dir=settings.BRIEFS_DIR)


def repo_directory() -> str:
    """Where a brief session runs unless its ticket was pointed at a checkout of its own."""
    return next(iter(settings.REPO_DIRS.values()))


def newest_brief_on_disk(
    ticket: models.Ticket, *, since: float | None = None
) -> tuple[str, str] | None:
    """The newest ``(md, html)`` pair in ``BRIEFS_DIR`` about ``ticket``, if any.

    The skill names a brief ``<date>-<identifier>.html`` with the ``.md`` beside it, so
    the directory listing is a source for the paths that needs no session to vouch for
    it. An ``.html`` without its ``.md`` is half a brief and does not count. The newest
    match wins, because a later run about the same ticket describes it better. ``since``
    is a timestamp to ignore anything older than, for a caller that must not claim an
    earlier run's work as its own.
    """
    briefs_dir = Path(settings.BRIEFS_DIR)
    if not briefs_dir.is_dir():
        return None
    candidates = []
    for html in briefs_dir.glob(f"*-{ticket.linear_identifier}.html"):
        md = html.with_suffix(".md")
        if not md.is_file():
            continue
        mtime = html.stat().st_mtime
        if since is not None and mtime < since:
            continue
        candidates.append((mtime, str(md), str(html)))
    if not candidates:
        return None
    _mtime, md, html = max(candidates)
    return md, html


def brief_files_on_disk(
    ticket: models.Ticket, session: models.Session
) -> tuple[str, str] | None:
    """Find the brief this run left behind when it never said where it put it.

    The artefact is the point of the run, and losing it because the model went quiet
    would be the tracker's fault rather than the session's, so the naming convention is
    the fallback. Only files written since the session row was created count, so a
    brief left by an earlier run about the same ticket is never claimed as this run's.
    """
    return newest_brief_on_disk(ticket, since=session.created_at.timestamp())


def store_brief(
    ticket: models.Ticket, session: models.Session, structured
) -> models.TicketBrief | None:
    """Record where the run says it wrote the brief, so the ticket page can open it.

    The paths are taken from the structured output first, because the skill is the only
    thing that knows what it actually wrote; a run that stays silent is fallen back on
    the naming convention instead. A ticket keeps one brief, so a later run about the
    same ticket replaces the paths instead of leaving a reader to choose between two.
    """
    structured = structured if isinstance(structured, dict) else {}
    md_path = structured.get("md_path")
    html_path = structured.get("html_path")
    if not md_path or not html_path:
        found = brief_files_on_disk(ticket, session)
        if found is None:
            return None
        md_path, html_path = found
    brief, _created = models.TicketBrief.objects.update_or_create(
        ticket=ticket,
        defaults={"md_path": md_path, "html_path": html_path, "session": session},
    )
    return brief


def record_failure(
    ticket: models.Ticket, session: models.Session, result: ClaudeResult
) -> models.Alert:
    """Close out a dead brief run and tell a human about it.

    Nothing is stored about the brief: a run that died may have written half a file, and
    half a brief on the ticket page is worse than none. Closing the session and raising
    the alert is what every dead managed run does, so ``sessions.record_failure`` does
    it; what is this step's own is the wording — a human reading the alerts page has to
    see which ticket's brief was lost — and the ticket the alert is filterable by.
    """
    return sessions.record_failure(
        session,
        result,
        ticket=ticket,
        message=(
            f"Brief for {ticket.linear_identifier} failed: "
            f"{sessions.failure_reason(result)}"
        ),
    )


def record_brief(
    ticket: models.Ticket, session: models.Session, result: ClaudeResult
) -> models.TicketBrief | None:
    """Write down what one finished run produced: its brief, and its own closing state.

    A run that did not end cleanly produced nothing to write down, so it is recorded as
    a failure instead — and only as a failure, never as both.
    """
    if not result.ok:
        record_failure(ticket, session, result)
        return None
    structured = result.structured if isinstance(result.structured, dict) else {}
    brief = store_brief(ticket, session, structured)
    sessions.finish_session(
        session,
        last_message=result.result_text,
        summary=structured.get("summary", ""),
    )
    return brief


def brief_ticket(
    run: models.CronRun, runner: ClaudeRunner, ticket: models.Ticket
) -> models.Session:
    """Run one brief session for one ticket, and record what it produced.

    The session row is written before the process is started, so the process is never
    the only record that it exists, and it is closed out as soon as that process is
    done — a session left reading ``running`` after its process died would be a lie to
    whoever is watching the sessions page.
    """
    directory = sessions.directory_for(ticket, repo_directory())
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.TICKET_BRIEF,
        directory=directory,
        model=BRIEF_MODEL,
        effort=BRIEF_EFFORT,
        ticket=ticket,
        cron_run=run,
    )
    result = runner.run(
        ClaudeRequest(
            prompt=brief_prompt(ticket),
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            permission_mode=BRIEF_PERMISSION_MODE,
            add_dirs=(settings.BRIEFS_DIR,),
            json_schema=BRIEF_SCHEMA,
            allowed_tools=BRIEF_ALLOWED_TOOLS,
            disallowed_tools=BRIEF_DISALLOWED_TOOLS,
            append_system_prompt=brief_system_prompt(),
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )
    record_brief(ticket, session, result)
    return session


def brief_on_demand(run: models.CronRun) -> list[models.Session]:
    """Write a fresh brief for the one ticket a person asked about.

    Nothing about the ticket is weighed first, because asking was the request: not the
    Linear column it sits in, nor whether it was briefed before. A brief it already has
    is replaced, and one lying on disk from an earlier run is not taken in its place —
    a person who wanted the old one would not have asked. Only a ticket Linear never
    knew cannot be briefed, since the skill is handed the issue's identifier; the
    endpoint refuses that before a run is recorded.
    """
    ticket = run.ticket
    if ticket is None or not ticket.linear_identifier:
        return []
    return [brief_ticket(run, ClaudeRunner(settings.CLAUDE_BIN), ticket)]
