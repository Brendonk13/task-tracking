"""The one place this app starts a headless Claude Code session.

Everything a run needs is described by a :class:`ClaudeRequest` and everything it
produced comes back as a :class:`ClaudeResult`, so the callers — briefs today, triage
later — never assemble argv or read stdout themselves. The process itself is started
through ``processes.run`` (PLAN crons §3, S3), which is what lets a test see the real
argv while no ``claude`` is started.
"""

import json
import os
import subprocess
from dataclasses import dataclass
from typing import Any

from tracker.integrations import processes

NESTED_SESSION_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
"""The marks a Claude Code session leaves in the environment it hands to its children."""

LINEAR_MCP_SERVERS = ("claude_ai_Linear", "plugin_linear_linear")
"""The names Linear's MCP server goes by, depending on how it was installed.

A tool is called ``mcp__<server>__<tool>``, and the server half is not Linear's to
choose: the claude.ai connector registers as ``claude_ai_Linear`` and the Claude Code
plugin as ``plugin_linear_linear``. A rule naming only one of them does nothing at all
on a machine that has the other — an allow rule that matches no tool is not an error,
the run is simply denied Linear and briefs a ticket it never read.
"""

LINEAR_READ_PATTERNS = ("get_*", "list_*", "search_*", "extract_images")
LINEAR_WRITE_PATTERNS = (
    "create_*",
    "update_*",
    "delete_*",
    "save_*",
    "add_*",
    "archive_*",
    "mark_*",
    "merge_*",
    "prepare_*",
    "resolve_*",
    "restore_*",
    "retire_*",
    "share_*",
    "submit_*",
    "unshare_*",
)


def _linear_tools(patterns: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        f"mcp__{server}__{pattern}"
        for server in LINEAR_MCP_SERVERS
        for pattern in patterns
    )


LINEAR_READ_TOOLS = _linear_tools(LINEAR_READ_PATTERNS)
"""Linear's query side, under every name its server goes by: for an allow list."""

LINEAR_WRITE_TOOLS = _linear_tools(LINEAR_WRITE_PATTERNS)
"""Every Linear tool that changes something, under every server name: for a deny list.

The two servers do not name their writes alike (``update_*`` on one is ``save_*`` on
the other), so each verb either of them uses is denied on both.
"""

LINEAR_ALL_TOOLS = tuple(f"mcp__{server}__*" for server in LINEAR_MCP_SERVERS)
"""Every Linear tool, reading and writing, under every server name: for an allow list.

For a run a person started on purpose to act on Linear (``services.custom_prompts``),
where naming the verbs one by one would only mean a tool Linear adds later is
silently denied.
"""

MCP_WRITE_PATTERNS: dict[str, tuple[str, ...]] = {
    "plugin_slack_slack": (
        "slack_add_*",
        "slack_complete_*",
        "slack_create_*",
        "slack_get_file_upload_url",
        "slack_schedule_*",
        "slack_send_*",
        "slack_update_*",
    ),
    "plugin_datadog_mcp": (
        "create_*",
        "delete_*",
        "edit_*",
        "execute_code_write",
        "recover_*",
        "submit_*",
        "upsert_*",
    ),
    "notion": (
        "notion-calendar-cancel-*",
        "notion-calendar-create-*",
        "notion-calendar-update-*",
        "notion-complete-*",
        "notion-convert-*",
        "notion-create-*",
        "notion-delete-*",
        "notion-duplicate-*",
        "notion-link-*",
        "notion-move-*",
        "notion-resolve-*",
        "notion-restore-*",
        "notion-send-*",
        "notion-set-*",
        "notion-spawn-*",
        "notion-stop-*",
        "notion-update-*",
        "notion-upload-*",
    ),
    "launchdarkly": (
        "apply-*",
        "archive-*",
        "copy-*",
        "create-*",
        "delete-*",
        "get-sdk-key",
        "invite-*",
        "link-*",
        "run-*",
        "save-*",
        "start-*",
        "stop-*",
        "toggle-*",
        "unlink-*",
        "update-*",
    ),
    "sleeper": (),
}
"""Every other MCP server this machine has, and the tools on each that change something.

The servers are opened wholesale (``MCP_READ_TOOLS``) and closed verb by verb
(``MCP_WRITE_TOOLS``), which is the lax way round on purpose: a brief that may only
call the tools somebody thought to list cannot follow a ticket into a Slack thread or
a feature flag nobody predicted. The price is that a write tool a server adds later
under a verb not named here is allowed until it is added, so the list is kept next to
the server it belongs to and is the thing to re-read when a server is upgraded.

No server names its tools like another — ``slack_send_message``, ``notion-create-pages``,
``toggle-flag`` — so the verbs cannot be shared the way Linear's are. ``get-sdk-key``
reads rather than writes, and is denied because what it reads is a credential that
would land in a transcript. Plannotator is left out altogether: its tools open a
review for a person to answer, and nobody is there.

Only names seen on this machine are listed. The claude.ai connectors for the same
services register under other names (``claude_ai_Datadog``) with other tools, and
opening a server whose write tools are unknown would be an allow list with no deny
list behind it.
"""

MCP_READ_TOOLS = tuple(f"mcp__{server}__*" for server in MCP_WRITE_PATTERNS)
"""Every tool on every server in ``MCP_WRITE_PATTERNS``: for an allow list.

Only safe beside ``MCP_WRITE_TOOLS`` in the deny list of the same run — a deny rule
beats an allow rule, and that is all that makes this "read".
"""

MCP_WRITE_TOOLS = tuple(
    f"mcp__{server}__{pattern}"
    for server, patterns in MCP_WRITE_PATTERNS.items()
    for pattern in patterns
)
"""The changing half of every server in ``MCP_WRITE_PATTERNS``: for a deny list."""

LINGERING_TOOLS = ("ScheduleWakeup", "CronCreate")
"""Tools that leave a headless process waiting on a clock after its work is done.

``claude -p`` does not exit while a wakeup it scheduled is pending. A brief session
once set a twenty-minute "fallback" wakeup, finished its brief three minutes later,
and then sat idle: the worker waiting on it could not close the run, so the ticket
page read "Running…" long after the brief was on disk. A run nobody is watching has
nothing to wake up for, so every run this app starts is denied them.
"""


def _child_environment() -> dict[str, str]:
    """This process's environment, minus the marks of the session that started us.

    The backend is itself usually started from a Claude Code session, and every child
    inherits that session's marks, so a headless ``claude`` we spawn would read them and
    take itself for a nested run. Only those names are dropped: the session still needs
    ``PATH``, ``HOME`` and the rest of the ambient environment to find its binary and its
    credentials, so starting from an empty environment would break every real run.
    """
    return {
        name: value
        for name, value in os.environ.items()
        if name not in NESTED_SESSION_VARIABLES
    }


def _as_text(output) -> str:
    """Whatever a killed process left on a stream, as a string.

    ``TimeoutExpired`` carries bytes or text depending on how the process was started,
    and carries nothing at all when it was killed before writing.
    """
    if output is None:
        return ""
    return output.decode(errors="replace") if isinstance(output, bytes) else str(output)


@dataclass(frozen=True)
class ClaudeRequest:
    """One headless run: what to ask, as whom, and where."""

    prompt: str
    cwd: str
    session_id: str
    model: str
    effort: str
    timeout: float | None = None
    permission_mode: str = ""
    add_dirs: tuple[str, ...] = ()
    json_schema: dict | None = None
    max_budget_usd: float | None = None
    allowed_tools: tuple[str, ...] = ()
    disallowed_tools: tuple[str, ...] = ()
    append_system_prompt: str = ""
    # Variables set for this run on top of the ambient environment, as ``(name, value)``
    # pairs: for a run that has to steer the tools it calls, such as ``git`` opening no
    # editor in a session nobody can type into.
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ClaudeResult:
    """What one headless run produced.

    ``claude -p --output-format json`` answers with a single JSON envelope. A run that
    dies, times out or is killed writes something else entirely, so parsing is lenient:
    an envelope we cannot read leaves these fields empty rather than raising inside an
    unattended cron.
    """

    exit_code: int
    result_text: str = ""
    structured: Any = None
    stderr: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


TIMEOUT_EXIT_CODE = 124
"""What ``timeout(1)`` reports for a process it had to kill; used for the same reason."""


class ClaudeRunner:
    """Runs headless Claude Code sessions with the configured executable."""

    def __init__(self, binary: str = "claude"):
        self._binary = binary

    def build_command(self, request: ClaudeRequest) -> list[str]:
        """The argv for one headless run.

        ``--session-id`` is ours, not Claude's: the caller already wrote the session row
        under that id, so the transcript this run leaves behind is the one the Sessions
        page offers to resume.

        Everything after it is what makes the run survivable unattended: no permission
        prompt can stop a cron, ``--json-schema`` makes the answer something the caller
        can read instead of prose, ``--add-dir`` grants the one directory outside ``cwd``
        the run must write to, and the budget is the ceiling on a run nobody is watching.

        Because no prompt can stop it, the allow and deny lists are the only thing
        standing between an unattended run and a write it can never take back, so both
        are passed the way the binary reads them: the flag once, then every tool as its
        own argv value. The appended system prompt states the same rule in words, for
        the model rather than for the permission layer.

        ``LINGERING_TOOLS`` are denied on every run, whatever the caller listed: they
        are about the process ending when its work does, not about what one kind of
        run may touch, so no caller should have to remember them.
        """
        command = [
            self._binary,
            "-p",
            request.prompt,
            "--output-format",
            "json",
            "--model",
            request.model,
            "--effort",
            request.effort,
            "--session-id",
            request.session_id,
            "--permission-prompts",
            "none",
        ]
        if request.permission_mode:
            command += ["--permission-mode", request.permission_mode]
        if request.allowed_tools:
            command += ["--allowedTools", *request.allowed_tools]
        command += ["--disallowedTools", *request.disallowed_tools, *LINGERING_TOOLS]
        if request.append_system_prompt:
            command += ["--append-system-prompt", request.append_system_prompt]
        if request.json_schema is not None:
            command += ["--json-schema", json.dumps(request.json_schema)]
        for directory in request.add_dirs:
            command += ["--add-dir", directory]
        if request.max_budget_usd is not None:
            command += ["--max-budget-usd", str(request.max_budget_usd)]
        return command

    def run(self, request: ClaudeRequest) -> ClaudeResult:
        """Run one headless session and describe how it went, however it ended.

        A session that never comes back is killed after ``request.timeout`` and reaches
        us as a ``TimeoutExpired`` instead of a result to parse. That is an outcome of
        the run, not a fault of the caller — an unattended cron cannot be stopped by one
        slow session — so it is answered as a ``ClaudeResult`` like any other, marked
        ``timed_out`` so the caller can say so in words.
        """
        try:
            completed = processes.run(
                self.build_command(request),
                cwd=request.cwd,
                env={**_child_environment(), **dict(request.env)},
                capture_output=True,
                text=True,
                timeout=request.timeout,
            )
        except subprocess.TimeoutExpired as expired:
            return ClaudeResult(
                exit_code=TIMEOUT_EXIT_CODE,
                stderr=_as_text(expired.stderr),
                timed_out=True,
            )
        return self._parse(completed)

    @staticmethod
    def _parse(completed) -> ClaudeResult:
        try:
            envelope = json.loads(completed.stdout or "")
        except ValueError:
            envelope = {}
        if not isinstance(envelope, dict):
            envelope = {}
        return ClaudeResult(
            exit_code=completed.returncode,
            result_text=envelope.get("result") or "",
            structured=envelope.get("structured_output"),
            stderr=completed.stderr or "",
        )
