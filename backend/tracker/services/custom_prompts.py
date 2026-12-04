"""Custom prompts: a headless session started with whatever a person typed on a ticket.

Every other session this app starts has a job it was built for, and a tool list cut to
that job. A custom prompt has no job until someone types one, so it is the one run
that is let do real work: edit the ticket's checkout, commit, push, open pull requests
and update Linear. That is why it runs only where the ticket's own work is
(``Ticket.working_directory``) and never in a configured checkout another ticket's
sessions share; the endpoint refuses a ticket without one before a run is recorded.

Nobody can answer a permission prompt in a headless run, so the lists below are the
whole of what it may do. They are module constants so the grant can be read and
audited in one place, as the brief's are.
"""

from pathlib import Path

from django.conf import settings

from tracker import models
from tracker.integrations.claude_runner import (
    LINEAR_ALL_TOOLS,
    MCP_READ_TOOLS,
    MCP_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeRunner,
)
from tracker.services import sessions

PROMPT_MODEL = "opus"
PROMPT_EFFORT = "high"
PROMPT_PERMISSION_MODE = "acceptEdits"
"""File edits are the point of most prompts, and nobody is there to accept them."""

PROMPT_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "Write",
    "Edit",
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "Bash",
    *LINEAR_ALL_TOOLS,
    *MCP_READ_TOOLS,
)
"""Everything a custom prompt may touch: the checkout, the shell, GitHub and Linear.

``Bash`` is allowed whole, ``git`` and ``gh`` included, because a person who asks a
session to fix something and open the pull request means it, and a list of commands
would deny whichever one nobody predicted. Linear is opened on both server names
(``claude_runner.LINEAR_ALL_TOOLS``), writes included, for the same reason. Every
other MCP server — Slack, Notion, Datadog, LaunchDarkly — is opened whole and then
closed verb by verb by the deny list below, as for a brief: what a person wants the
session to read can be anywhere, but nothing it does may speak for them there.
"""

PROMPT_DISALLOWED_TOOLS = (*MCP_WRITE_TOOLS,)
"""Every tool that changes something on Slack, Notion, Datadog or LaunchDarkly.

A deny rule beats an allow rule, so this is all that keeps ``MCP_READ_TOOLS`` read-only.
Linear and GitHub are deliberately absent: writing to them is what a custom prompt is
for.
"""

PROMPT_SYSTEM_PROMPT = (
    "Automated run started by a person from task-tracking for ticket {ticket}. "
    "You may create, edit and delete files in the working directory {directory}, "
    "commit, push, use gh, and read and update Linear. Slack, Notion, Datadog and "
    "LaunchDarkly are READ-ONLY: never send, create, update or delete anything there. "
    "Nobody can answer a permission prompt, so a command that needs approval is "
    "denied, not asked about."
)
"""What the run may and may not do, in words the model itself reads."""


def ticket_name(ticket: models.Ticket) -> str:
    """The ticket as the system prompt names it: its Linear key and title."""
    key = ticket.linear_identifier or f"#{ticket.id}"
    return f"{key} ({ticket.title})"


def prompt_system_prompt(ticket: models.Ticket, directory: str) -> str:
    """The grant, naming the ticket the run is about and the one checkout it works in."""
    return PROMPT_SYSTEM_PROMPT.format(ticket=ticket_name(ticket), directory=directory)


def record_missing_directory(run: models.CronRun, ticket: models.Ticket) -> models.Alert:
    """Say that the run could not start because the ticket's checkout is gone.

    The endpoint checked the directory, but a worktree can be removed in the moment
    between the press and the worker. Falling back to a shared checkout would hand
    write access to a directory nobody chose, so the run stops and says why.
    """
    where = ticket.working_directory or "no working directory"
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=ticket,
        message=(
            f"Custom prompt for {ticket_name(ticket)} did not start: {where} is not a "
            "directory. Set this ticket's working directory first: a custom prompt "
            "runs with write access in it."
        ),
    )


def run_prompt(
    run: models.CronRun, runner: ClaudeRunner, ticket: models.Ticket
) -> models.Session:
    """Run one custom prompt session in the ticket's checkout, and close it out.

    The prompt is handed over verbatim and nothing structured is asked back: the
    session's own last message is the answer, kept on the session for the ticket
    page to show beside the prompt.
    """
    directory = ticket.working_directory
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.CUSTOM_PROMPT,
        directory=directory,
        model=PROMPT_MODEL,
        effort=PROMPT_EFFORT,
        ticket=ticket,
        cron_run=run,
    )
    result = runner.run(
        ClaudeRequest(
            prompt=run.prompt,
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            permission_mode=PROMPT_PERMISSION_MODE,
            allowed_tools=PROMPT_ALLOWED_TOOLS,
            disallowed_tools=PROMPT_DISALLOWED_TOOLS,
            append_system_prompt=prompt_system_prompt(ticket, directory),
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )
    if not result.ok:
        sessions.record_failure(
            session,
            result,
            ticket=ticket,
            message=(
                f"Custom prompt for {ticket_name(ticket)} failed: "
                f"{sessions.failure_reason(result)}"
            ),
        )
        return session
    sessions.finish_session(session, last_message=result.result_text)
    return session


def prompt_on_demand(run: models.CronRun) -> list[models.Session]:
    """Start the one session the person's prompt asked for, if its checkout is there."""
    ticket = run.ticket
    if ticket is None or not run.prompt.strip():
        return []
    if not ticket.working_directory or not Path(ticket.working_directory).is_dir():
        record_missing_directory(run, ticket)
        return []
    return [run_prompt(run, ClaudeRunner(settings.CLAUDE_BIN), ticket)]
