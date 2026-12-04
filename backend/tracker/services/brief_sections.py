"""Brief sections: one tab of ``/ticket-brief``, written by a headless session of its own.

A full brief writes every tab — Background, Bug report, API calls, Next steps — and
takes the time and money all of them cost. A person who only wants one of them asks
for that one (``models.BriefSection``), and the skill is told to skip the rest.

Everything about how the session runs is the full brief's (``services.briefs``): the
same model and effort, the same allow and deny lists, the same read-only system
prompt, the same checkout. A section is a brief narrowed, not a different kind of
run, so a rule tightened for the brief tightens it for every section too. What is a
section's own is the prompt, the file names it is told to write, and where its paths
are kept (``TicketBriefSection``): apart from the full brief, so neither replaces the
other.
"""

from pathlib import Path

from django.conf import settings
from django.utils import timezone

from tracker import models
from tracker.integrations.claude_runner import (
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import briefs, sessions

SECTION_SLUGS: dict[models.BriefSection, str] = {
    models.BriefSection.BACKGROUND: "background",
    models.BriefSection.BUG_REPORT: "bug-report",
    models.BriefSection.API_CALLS: "api-calls",
    models.BriefSection.NEXT_STEPS: "next-steps",
}
"""The suffix each section's files carry: ``<date>-<identifier>-<slug>.md`` and ``.html``.

The suffix is what keeps a section's files apart from the full brief's
(``<date>-<identifier>.html``) on disk, so the full brief's glob never claims a
section as the brief, and each section's glob finds only its own.
"""

SECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "md_path": {"type": "string"},
        "html_path": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["md_path", "html_path", "summary"],
}
"""What a section run has to hand back: where its two files landed, and a one-liner.

The brief's schema (``briefs.BRIEF_SCHEMA``) without its ``next_step``: demanding a
verdict on the next step from a run told to write only the Background would push it
into the very tab it was told to skip.
"""


def section_label(section: models.BriefSection | str) -> str:
    """What the skill and a person call the section: "Bug report", "API calls"."""
    return models.BriefSection(section).label


def section_prompt(ticket: models.Ticket, section: models.BriefSection) -> str:
    """Ask the skill for one tab, by name, and say what to call the files.

    The skill names its output ``<date>-<identifier>.md``, which is the full brief's
    name: a section written there would overwrite the brief a person may still be
    reading. So the run is told the section's own name, with an example, and told in
    so many words not to touch the brief's.
    """
    identifier = ticket.linear_identifier
    slug = SECTION_SLUGS[models.BriefSection(section)]
    example = f"{timezone.localdate().isoformat()}-{identifier}-{slug}.html"
    return (
        f"/ticket-brief {identifier} but only give me the {section_label(section)} "
        f"please. Skip the other tabs.\n"
        f"Write it into {settings.BRIEFS_DIR} as <YYYY-MM-DD>-{identifier}-{slug}.md "
        f"and .html (for example {example}). "
        f"Do not write or overwrite <YYYY-MM-DD>-{identifier}.md/.html."
    )


def newest_section_on_disk(
    ticket: models.Ticket,
    section: models.BriefSection,
    *,
    since: float | None = None,
) -> tuple[str, str] | None:
    """The newest ``(md, html)`` pair in ``BRIEFS_DIR`` for this ticket's section, if any.

    ``briefs.newest_brief_on_disk`` for a section's own name: an ``.html`` without its
    ``.md`` does not count, the newest wins, and ``since`` ignores anything older, so a
    run never claims an earlier run's files as its own.
    """
    briefs_dir = Path(settings.BRIEFS_DIR)
    if not briefs_dir.is_dir():
        return None
    slug = SECTION_SLUGS[models.BriefSection(section)]
    candidates = []
    for html in briefs_dir.glob(f"*-{ticket.linear_identifier}-{slug}.html"):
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


def store_section(
    ticket: models.Ticket,
    section: models.BriefSection,
    session: models.Session,
    structured,
) -> models.TicketBriefSection | None:
    """Record where the run says it wrote the section, so the ticket page can open it.

    As for the brief (``briefs.store_brief``): the structured output first, the naming
    convention when the run stayed silent, and one row per ticket and section that a
    later run replaces.
    """
    structured = structured if isinstance(structured, dict) else {}
    md_path = structured.get("md_path")
    html_path = structured.get("html_path")
    if not md_path or not html_path:
        found = newest_section_on_disk(
            ticket, section, since=session.created_at.timestamp()
        )
        if found is None:
            return None
        md_path, html_path = found
    row, _created = models.TicketBriefSection.objects.update_or_create(
        ticket=ticket,
        section=section,
        defaults={"md_path": md_path, "html_path": html_path, "session": session},
    )
    return row


def record_failure(
    ticket: models.Ticket,
    section: models.BriefSection,
    session: models.Session,
    result: ClaudeResult,
) -> models.Alert:
    """Close out a dead section run and say which ticket and which section were lost."""
    return sessions.record_failure(
        session,
        result,
        ticket=ticket,
        message=(
            f"{section_label(section)} brief section for {ticket.linear_identifier} "
            f"failed: {sessions.failure_reason(result)}"
        ),
    )


def brief_section(
    run: models.CronRun,
    runner: ClaudeRunner,
    ticket: models.Ticket,
    section: models.BriefSection,
) -> models.Session:
    """Run one section session for one ticket, and record what it produced.

    The full brief's run (``briefs.brief_ticket``) with the section's prompt and
    schema: the session row is written before the process starts and closed as soon
    as it ends, and a run that died stores nothing.
    """
    directory = sessions.directory_for(ticket, briefs.repo_directory())
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.BRIEF_SECTION,
        directory=directory,
        model=briefs.BRIEF_MODEL,
        effort=briefs.BRIEF_EFFORT,
        ticket=ticket,
        cron_run=run,
    )
    result = runner.run(
        ClaudeRequest(
            prompt=section_prompt(ticket, section),
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            permission_mode=briefs.BRIEF_PERMISSION_MODE,
            add_dirs=(settings.BRIEFS_DIR,),
            json_schema=SECTION_SCHEMA,
            allowed_tools=briefs.BRIEF_ALLOWED_TOOLS,
            disallowed_tools=briefs.BRIEF_DISALLOWED_TOOLS,
            append_system_prompt=briefs.brief_system_prompt(),
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )
    if not result.ok:
        record_failure(ticket, section, session, result)
        return session
    structured = result.structured if isinstance(result.structured, dict) else {}
    store_section(ticket, section, session, structured)
    sessions.finish_session(
        session,
        last_message=result.result_text,
        summary=structured.get("summary", ""),
    )
    return session


def section_on_demand(run: models.CronRun) -> list[models.Session]:
    """Write the one section of the one ticket a person asked for.

    Which section is the run's ``automation``; every ``BriefSection`` is handed here
    (``crons.ON_DEMAND_STEPS``). As for the full brief, a ticket Linear never knew is
    refused by the endpoint before a run exists, and is passed over here all the same.
    """
    ticket = run.ticket
    if ticket is None or not ticket.linear_identifier:
        return []
    section = models.BriefSection(run.automation)
    return [brief_section(run, ClaudeRunner(settings.CLAUDE_BIN), ticket, section)]
