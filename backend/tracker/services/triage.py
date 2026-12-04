"""PR comment triage: a headless ``/github-pr-comment-triage`` session per PR that owes
a reviewer an answer.

A review comment nobody has answered is work a human owes somebody else, and it is the
only reason this app watches pull requests at all. A ticket whose triage schedule is on
has each of its open PRs handed to a Claude Code session when a new comment is waiting,
so the reading — which comment is right, what the code actually says — is already done
by the time a person sits down with the PR. The session runs in the working copy
configured for that PR's repository, because a triage reads the diff, and the wrong
checkout reads the wrong code.

The schedule fires every few minutes over the same conversation, so nothing here may
judge a comment twice. That is held in two places. A comment a session has judged is
marked (``mark_triaged``), and a PR with no unmarked comment waiting starts no session
at all. And when one new comment does start a session on a PR that was triaged before,
the prompt names which comments are new and which an earlier run already judged, so the
session does not write the old ones up a second time.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from tracker import models
from tracker.integrations import github, linear
from tracker.integrations.claude_runner import (
    LINEAR_WRITE_TOOLS,
    ClaudeRequest,
    ClaudeResult,
    ClaudeRunner,
)
from tracker.services import actors, automations, linear_identifiers, sessions
from tracker.services import pull_requests as pull_request_service
from tracker.services import tasks as task_service
from tracker.services import tickets as ticket_service

BLOCKED_STATUS = "blocked"
"""Where a triaged ticket lands: every task on it is behind a gate only a human can
open, so the work genuinely cannot proceed."""

TRIAGE_MODEL = "opus"
TRIAGE_EFFORT = "high"

TRIAGE_SKILL = "/github-pr-comment-triage"
"""The skill that does the reading; the session is only the thing that starts it."""

TRIAGE_SCRATCH_DIR = "/tmp"
"""The skill's own scratch space: it renders its report through a script it writes
there."""

TRIAGE_DIR_NAME = "triage"
"""The folder under ``CRON_WORK_DIR`` that holds one analysis per triage run."""

TRIAGE_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "Write",
    "Bash(python3:*)",
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(gh repo view:*)",
    "Bash(gh api:*)",
    "Bash(git fetch:*)",
    "Bash(git show:*)",
    "Bash(git log:*)",
    "Bash(git diff:*)",
    "Bash(git rev-parse:*)",
    "Bash(rg:*)",
    "Bash(grep:*)",
    "Bash(ls:*)",
)
"""Everything a triage run is allowed to touch.

The job is to read: the pull request, the feeds behind it and the code it talks about.
``gh api`` is opened as a whole because the comment feeds are plain GETs against paths
this app does not enumerate, and the deny list below is what keeps it a read.
``git fetch`` and ``git show`` are here because the checkout is very likely parked on
another branch, so the PR's own code can only be read out of the fetched ref rather than
the working tree. ``Write`` stays, and only for the analysis JSON the run is asked for.
"""

TRIAGE_DISALLOWED_TOOLS = (
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "Bash(gh pr comment:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh api -X:*)",
    "Bash(gh api --method:*)",
    "Bash(gh api graphql:*)",
    "Bash(gh api -f:*)",
    "Bash(gh api -F:*)",
    "Bash(gh api --input:*)",
    "Bash(git commit:*)",
    "Bash(git push:*)",
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git stash:*)",
    "Bash(git rebase:*)",
    "Bash(git reset:*)",
    *LINEAR_WRITE_TOOLS,
)
"""Every way a triage run could answer a reviewer or disturb the checkout.

The run is unattended under ``--permission-prompts none``, which denies silently, so an
omission here is not a question to a human — it is permission. Two hazards are being
closed. Posting: the skill's whole subject is review comments, and a reply left on a PR
in the user's name cannot be recalled, so ``gh pr comment``/``review`` are shut and with
them the forms in which ``gh api`` stops being a read — a verb via ``-X``/``--method``, a
mutation in a ``graphql`` body, fields via ``-f``/``-F``/``--input``. The working tree:
the run may know exactly which line to change, but that change belongs in a task behind
the human gate, so it can neither edit the code it reads nor commit, push or move the
branch a person is standing on. The list is named rather than inlined so a reader can
audit it against §6 at a glance.
"""

TRIAGE_SYSTEM_PROMPT = (
    "Automated run from task-tracking. READ-ONLY on GitHub and Linear: never post a "
    "comment or a review, never create, update or archive anything. "
    "The checkout may not be on the PR branch: git fetch origin <branch> and read with "
    "git show origin/<branch>:<path> or gh pr diff. "
    "Never run a full test suite."
)
"""The same rules as the deny list, in words the model itself reads.

Tools are a fence, not an instruction, and a model that knows why the fence is there
stops walking into it. The two things the deny list cannot say are said here: which
commands to read the PR's code with, since a blocked ``git checkout`` otherwise reads as
a dead end rather than a redirection, and that a full test suite is not part of a
triage — it is not dangerous, only slow enough to burn the run's whole budget.
"""

TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "pr": {
            "type": "object",
            "properties": {
                "number": {"type": "integer"},
                "title": {"type": "string"},
                "url": {"type": "string"},
                "headRefName": {"type": "string"},
                "headRefOid": {"type": "string"},
            },
            "required": ["number", "title", "url", "headRefName", "headRefOid"],
        },
        "summary": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "url": {"type": "string"},
                    "path": {"type": "string"},
                    "line": {"type": "integer"},
                    "author": {"type": "string"},
                    "comment": {"type": "string"},
                    "verdict": {
                        "type": "string",
                        "enum": [
                            "valid",
                            "partially-valid",
                            "invalid",
                            "needs-clarification",
                        ],
                    },
                    "needs_code_change": {"type": "boolean"},
                    "verdict_reason": {"type": "string"},
                    "background": {"type": "string"},
                    "plan": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
                    "confidence_reason": {"type": "string"},
                    "suggested_comment": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "id",
                    "url",
                    "author",
                    "comment",
                    "verdict",
                    "needs_code_change",
                    "verdict_reason",
                    "plan",
                    "confidence",
                    "confidence_reason",
                ],
            },
        },
    },
    "required": ["pr", "summary", "items"],
}
"""The shape of one triage, as the report renderer already describes it.

Each item is a judgement about one comment, and what the cron does with it — a task per
code change, a single task holding the drafted replies — needs the verdict, whether
code has to change, the plan and the confidence on every one of them, so those are
required.
``suggested_comment`` is not: a comment answered by changing the code has no reply to
draft, and demanding one would only invite an invented answer.
"""


TITLE_MAX_LENGTH = models.Task._meta.get_field("title").max_length
"""Asked of the column rather than repeated, because a task title is built out of a
reviewer's prose, which has no length limit at all."""

SENTENCE_END = re.compile(r"(?<=[.!?])\s")
"""Where one sentence of a reason stops, so a title can carry only its first."""


@dataclass(frozen=True)
class TriageItem:
    """One judgement about one review comment.

    The fields are the ones the cron acts on: a task is made out of the comment, the
    verdict behind it, the plan and the confidence, and nothing here decides anything a
    human cannot check against the conversation the ``url`` points back at.

    ``raw`` is the item exactly as the skill wrote it, every field included, because
    that is what is kept on the comment it judges (``store_judgements``): the
    comment-triage page shows the background and the evidence too, and the skill adds
    fields faster than this class would.
    """

    url: str = ""
    comment: str = ""
    verdict: str = ""
    verdict_reason: str = ""
    needs_code_change: bool = False
    plan: list[str] = field(default_factory=list)
    confidence: int | None = None
    confidence_reason: str = ""
    suggested_comment: str = ""
    path: str = ""
    line: int | None = None
    author: str = ""
    raw: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class TriageAnalysis:
    """What one triage run concluded about one pull request."""

    summary: str = ""
    items: list[TriageItem] = field(default_factory=list)

    @property
    def code_change_items(self) -> list[TriageItem]:
        """The judgements that call for a change to the code.

        The rest are answered in words rather than in code, which is a different piece
        of work; making a task out of one would put something on the ticket that nobody
        could ever do.
        """
        return [item for item in self.items if item.needs_code_change]

    @property
    def reply_items(self) -> list[TriageItem]:
        """The judgements that came back with a reply already written.

        An item needing a code change can owe a reply too, so this is not the complement
        of ``code_change_items``: it is every draft the run produced, and a draft is the
        only thing here a person could send to a reviewer as themselves.
        """
        return [item for item in self.items if item.suggested_comment]

    @property
    def needs_a_human(self) -> bool:
        """Whether this triage found anything a person has to look at.

        An analysis with no items is an answer, not a failed run: judging whether the
        comments on a pull request need anything is the session's whole job, and
        "nothing here does" is one of the conclusions it is asked for. Treating it as
        work would cost the ticket the three signals that mean a person is needed —
        the block, the flag and the alert — every time the cron asked about a quiet PR,
        until none of them meant anything.
        """
        return bool(self.items)


def parse_analysis(payload) -> TriageAnalysis | None:
    """Read one analysis object into something typed, or ``None`` if it is not one.

    The run is unattended, so the payload is whatever a model chose to emit: prose, a
    list, a half-filled object. Anything that is not an object with items is refused
    here, and every field is read defensively, so a malformed analysis produces no
    tasks rather than a task made of ``None``.
    """
    if not isinstance(payload, dict):
        return None
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        return None
    # ``raw`` is filled in from the item itself, never from a key the model chose to
    # call ``raw``.
    fields = {f.name for f in TriageItem.__dataclass_fields__.values()} - {"raw"}
    items = [
        TriageItem(
            **{key: value for key, value in item.items() if key in fields}, raw=dict(item)
        )
        for item in raw_items
        if isinstance(item, dict)
    ]
    return TriageAnalysis(summary=str(payload.get("summary") or ""), items=items)


def read_analysis(session: models.Session, result: ClaudeResult) -> TriageAnalysis | None:
    """What the run concluded, from whichever of its two answers survived.

    The prompt asks for the analysis twice on purpose (§5), because either copy can go
    missing on its own: a long run can end without an envelope to parse, and a run that
    answers in prose still leaves the file behind. The structured output is preferred
    only because it needs no disk; the file is read when it is absent or unusable.
    """
    analysis = parse_analysis(result.structured)
    if analysis is not None:
        return analysis
    try:
        written = json.loads(Path(analysis_path(session)).read_text())
    except (OSError, ValueError):
        return None
    return parse_analysis(written)


def normalised_url(url: str | None) -> str:
    """A comment's GitHub URL in the one spelling both sides of a match agree on.

    The skill copies ``html_url`` into its item, but a model copying a URL may add or
    drop a trailing slash, and an unmatched judgement is silently lost, so that is the
    one difference forgiven.
    """
    return (url or "").strip().rstrip("/")


def store_judgements(
    pull_request: models.PullRequest, analysis: TriageAnalysis
) -> list[models.PRComment]:
    """Keep each judgement on the comment it is about, verbatim.

    The analysis file is named after the session, so without this the only way back
    from a comment to what was concluded about it is to open every run's file and
    search it. An item's ``id`` is the skill's own label ("T1", "C3"), not GitHub's, so
    the match is on the URL, which is GitHub's ``html_url`` on both sides. An item
    naming no stored comment is left in the file and nowhere else.

    Written whether or not the analysis needs a human: "this bot comment asks for
    nothing" is a judgement a person reading the comment still wants to see.
    """
    by_url = {
        normalised_url(comment.url): comment
        for comment in pull_request.comments.all()
        if comment.url
    }
    judged: dict[int, models.PRComment] = {}
    for item in analysis.items:
        comment = by_url.get(normalised_url(item.url))
        if comment is None:
            continue
        comment.triage = item.raw
        judged[comment.id] = comment
    models.PRComment.objects.bulk_update(list(judged.values()), ["triage"])
    return list(judged.values())


def judgements_from_files(comments) -> dict[int, dict]:
    """What older triage runs concluded about ``comments``, read out of their files.

    A comment triaged before judgements were kept on the row (``store_judgements``)
    has its judgement only in the analysis file of the session that triaged it, which
    is named after that session. So for each comment that names a ``triaged_by`` and
    holds no ``triage``, that one file is read — once per session, however many of its
    comments are asked about — and the item with the comment's URL is the answer.

    Read-only on purpose: this serves a GET, and a GET that wrote the judgements back
    would make reading the page a migration nobody asked for. The directory is not
    created either (``triage_dir`` would): no directory simply means no file.

    Keyed by the comment's row id; a comment with no file, or no item in it, is absent.
    """
    directory = Path(settings.CRON_WORK_DIR) / TRIAGE_DIR_NAME
    by_session: dict[str, dict[str, dict]] = {}
    found: dict[int, dict] = {}
    for comment in comments:
        session_id = comment.triaged_by_id
        if session_id is None or comment.triage is not None or not comment.url:
            continue
        if session_id not in by_session:
            by_session[session_id] = _items_by_url(directory / f"{session_id}.json")
        item = by_session[session_id].get(normalised_url(comment.url))
        if item is not None:
            found[comment.id] = item
    return found


def _items_by_url(path: Path) -> dict[str, dict]:
    """Every item of one analysis file, by URL; nothing for a file that is not one."""
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    return {
        normalised_url(item.get("url")): item
        for item in items
        if isinstance(item, dict) and item.get("url")
    }


def gate_title(pull_request: models.PullRequest) -> str:
    """The name of the one task a human is meant to pick up first."""
    return f"Human review of PR comment triage for PR #{pull_request.number}"


def item_title(item: TriageItem) -> str:
    """Name one piece of work by where it is and why it is being asked for.

    The place comes first because that is what a person scanning a ticket recognises,
    and only the first sentence of the reason follows: the rest of the argument is in
    the description, and the column is finite where a reviewer's prose is not.
    """
    where = f"{item.path}:{item.line}" if item.path else item.author
    reason = SENTENCE_END.split(item.verdict_reason.strip(), 1)[0]
    return " - ".join(part for part in (where, reason) if part)[:TITLE_MAX_LENGTH]


def item_description(item: TriageItem) -> str:
    """Everything the gate — and later whoever does the work — has to decide on.

    That is the reviewer's own words rather than a paraphrase of them, the verdict with
    the confidence that was placed in it, every step of the plan (a plan missing its
    last step is a different plan), and the link back to the conversation this task came
    out of, which is the only way to check any of it.
    """
    lines = [f"> {line}" for line in (item.comment or "").splitlines() or ["> "]]
    confidence = "" if item.confidence is None else f" ({item.confidence}%)"
    lines += ["", f"Verdict: {item.verdict}{confidence}"]
    if item.verdict_reason:
        lines.append(item.verdict_reason)
    if item.confidence_reason:
        lines.append(f"Confidence: {item.confidence_reason}")
    if item.plan:
        lines += ["", "Plan:"] + [f"- {step}" for step in item.plan]
    lines += ["", item.url]
    return "\n".join(lines)


def replies_title(items: list[TriageItem]) -> str:
    """Name the one task that carries every drafted reply.

    The count is of the drafts actually held, not of the items the triage judged, because
    that number is what makes the task legible on a ticket page without opening it.
    """
    return f"Post replies to {len(items)} PR comments"


def replies_description(items: list[TriageItem]) -> str:
    """Every draft, each under the comment it answers.

    A reply has to be posted beneath the thread it belongs to, and the url is the only
    thing that says which one — a batch of unattributed paragraphs would have to be
    matched back to threads by hand, which is the work this task has already done.
    """
    lines: list[str] = []
    for item in items:
        if lines:
            lines.append("")
        lines.append(item.url)
        lines += [f"> {line}" for line in item.suggested_comment.splitlines()]
    return "\n".join(lines)


def create_tasks(
    pull_request: models.PullRequest,
    session: models.Session,
    analysis: TriageAnalysis,
) -> list[models.Task]:
    """Turn one analysis into work on the PR's ticket, behind a human gate.

    The analysis is an opinion written unattended, so none of it becomes work anybody
    may start until a person has agreed to it. The gate task is created first and
    depends on nothing, which is what makes it the only startable piece; everything
    derived from the analysis depends on it, and because ``blocked_by`` drops finished
    dependencies, marking the gate done is the single act that releases the batch.

    A PR with no ticket has nowhere to put any of this, so nothing is written at all
    rather than tasks nobody would find.
    """
    ticket = pull_request.ticket
    if ticket is None:
        return []
    gate = task_service.create(
        ticket,
        title=gate_title(pull_request),
        description=(
            f"Read the triage of PR #{pull_request.number} and decide which of the "
            f"tasks below are worth doing. Nothing on this ticket can start until this "
            f"task is done.\n\n{analysis.summary}"
        ),
    )
    created = [gate]
    for item in analysis.code_change_items:
        created.append(
            task_service.create(
                ticket,
                title=item_title(item),
                description=item_description(item),
                depends_on=[gate.id],
            )
        )
    reply_items = analysis.reply_items
    if reply_items:
        created.append(
            task_service.create(
                ticket,
                title=replies_title(reply_items),
                description=replies_description(reply_items),
                depends_on=[gate.id],
            )
        )
    for task in created:
        task_service.record(
            task,
            models.TaskHistoryKind.CREATED,
            session.session_id,
            f"{session.name} created this task from the triage of PR "
            f"#{pull_request.number}",
        )
    return created


def block_reason(pull_request: models.PullRequest, analysis: TriageAnalysis) -> str:
    """Why this ticket stopped, in the one sentence the timeline shows.

    A ``blocked`` with no reason leaves whoever opens the ticket to guess which of its
    pull requests stalled it, so the number is named, and with it how much was judged
    and what is now owed: a human's agreement.
    """
    return (
        f"PR #{pull_request.number}: {len(analysis.items)} review comments triaged, "
        f"awaiting human review"
    )


def hand_to_a_human(
    pull_request: models.PullRequest,
    session: models.Session,
    analysis: TriageAnalysis,
) -> None:
    """Stop the ticket, flag it and raise the alert that finds somebody not looking at it.

    A triage finishes nothing: every task it made is behind the gate and every reply it
    drafted is text nobody has sent. A ticket left as it was would look like ordinary
    work and be stalled, so it is blocked — the status says the work cannot proceed —
    and flagged, which is what puts it on the badge and the filter a person watches.
    Both writes are made as the triage session rather than as ``cron``, so the timeline
    points at the transcript that decided this, which is the only way to check it.

    The alert is the third signal and the only one that reaches a person who is not
    already on the ticket, so it carries all three links at once: the ticket holds the
    tasks and the gate, the pull request is the conversation being answered, and the
    session is what produced the judgements.

    Finally the pull request remembers the session that triaged it, which is how a
    person reading the PR row gets back to that run without going through the ticket.
    """
    pull_request.last_triage_session = session
    pull_request.save(update_fields=["last_triage_session"])
    ticket = pull_request.ticket
    if ticket is None:
        return
    reason = block_reason(pull_request, analysis)
    ticket_service.change_status(
        ticket, BLOCKED_STATUS, session.session_id, session.name, reason=reason
    )
    ticket_service.set_needs_human_eyes(
        ticket, True, session.session_id, session.name, reason=reason
    )
    models.Alert.objects.create(
        kind=models.AlertKind.PR_TRIAGED,
        ticket=ticket,
        pull_request=pull_request,
        session=session,
        cron_run=session.cron_run,
        message=(
            f"PR #{pull_request.number} triaged: {len(analysis.items)} comments judged, "
            f"waiting on a human review"
        ),
    )


def record_failure(
    pull_request: models.PullRequest,
    session: models.Session,
    result: ClaudeResult,
) -> models.Alert:
    """Close out a dead triage run and tell a human about it, as a brief failure does.

    A run that exited non-zero judged nothing, so nothing here is derived from it: no
    tasks, no block, no flag, no ``pr_triaged``. Inferring any of those from a crash
    would send a person to a gate with nothing behind it. Closing the session and
    raising the failure is the same act for every dead managed run, so
    ``sessions.record_failure`` does it; what is this step's own is naming the pull
    request whose triage is still owed — in the message a person reads, and as a link
    the alerts page can filter by, alongside the ticket it was work on.
    """
    return sessions.record_failure(
        session,
        result,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=(
            f"Triage of PR #{pull_request.number} failed: "
            f"{sessions.failure_reason(result)}"
        ),
    )


def triage_dir() -> Path:
    """The directory triage analyses are written into, created if it is not there yet.

    It lives under ``CRON_WORK_DIR`` because the cron owns that place: the checkout is
    what the triage is reading and is forbidden to touch, and ``/tmp`` is where the
    skill falls back when it is given nowhere better, which no second reader can rely
    on.
    """
    directory = Path(settings.CRON_WORK_DIR) / TRIAGE_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def analysis_path(session: models.Session) -> str:
    """Where one run is asked to leave its analysis.

    The file is named after the session rather than the pull request, so a later triage
    of the same PR can never be handed the previous run's findings, and the file that is
    read back is provably the one this run was told to write.
    """
    return str(triage_dir() / f"{session.session_id}.json")


def comment_line(comment: models.PRComment) -> str:
    """One comment, named the way GitHub and a reader both can find it."""
    where = ""
    if comment.path:
        where = f" on {comment.path}" + (f":{comment.line}" if comment.line else "")
    return (
        f"- {comment.kind} {comment.github_id} by {comment.author}{where}: {comment.url}"
    )


def triage_prompt(
    pull_request: models.PullRequest,
    path: str,
    pending: list[models.PRComment],
    judged: list[models.PRComment],
) -> str:
    """Point the skill at one pull request, and at the comments nobody has judged yet.

    The skill takes the PR, its repository and the login whose unanswered comments are
    being looked for, because it talks to GitHub itself rather than being handed what
    this app already cached.

    Left to itself it would judge every comment that login has not answered — and a
    comment a person has not answered *yet* is still unanswered on GitHub after a
    triage has judged it and made its task. So the run is told what this app knows and
    GitHub does not: ``pending`` are the comments to judge, and ``judged`` are the ones
    an earlier run already wrote up, to be read as context and left out of the items.
    That is what keeps one new comment on a long thread from producing a second copy of
    every task the last triage made.

    The analysis is then asked for twice — as a file at ``path`` and as the structured
    output — because either one alone can go missing: a long run may end without an
    envelope to parse, and a run that answers in prose still leaves the file behind. The
    ban on posting is repeated here in words the model reads, even though the deny list
    already enforces it, because the skill is capable of replying on GitHub by itself.
    """
    lines = [
        f"{TRIAGE_SKILL} --pr {pull_request.number} --repo {pull_request.repo} "
        f"--user {settings.GITHUB_USER}",
        "Judge ONLY these comments, which no earlier triage has judged:",
        *[comment_line(comment) for comment in pending],
    ]
    if judged:
        lines += [
            "An earlier triage of this PR already judged the comments below, and the "
            "tasks for them already exist. Do NOT include them as items, even where "
            "they still look unanswered on GitHub; read them only as context:",
            *[comment_line(comment) for comment in judged],
        ]
    lines.append(
        f"Regardless of item count, write the full analysis JSON "
        f"(render_report.py input schema) to {path} and return the same object as your "
        f"structured output. Do not post anything."
    )
    return "\n".join(lines)


def thread_root(comment: models.PRComment, by_github_id: dict[int, models.PRComment]):
    """The comment that started the review thread ``comment`` belongs to.

    A reply carries the id of the comment it answers, so the thread is walked upwards
    until a comment answers nothing — that one is the root. A comment from a flat feed,
    which never answers anything, is the root of a thread of one.
    """
    seen = set()
    while comment.in_reply_to_id is not None and comment.github_id not in seen:
        seen.add(comment.github_id)
        parent = by_github_id.get(comment.in_reply_to_id)
        if parent is None:
            break
        comment = parent
    return comment


# The one bot whose comments are review worth judging. Its login is
# ``devin-ai-integration[bot]``; a prefix keeps a renamed Devin app in.
TRIAGED_BOT_PREFIX = "devin-ai"


def from_a_reviewer(comment: models.PRComment) -> bool:
    """Whether a comment is review a person would answer: a human's, or Devin's.

    Other bots (CI, Linear, Datadog) post status, not questions, so triaging them only
    makes tasks nobody owes.
    """
    return not comment.is_bot or comment.author.startswith(TRIAGED_BOT_PREFIX)


def pending_comments(pull_request: models.PullRequest) -> list[models.PRComment]:
    """The comments on a PR that are still waiting on its author.

    Waiting means four things. It is from a reviewer — a GitHub user or Devin, not some
    other bot (``from_a_reviewer``). Nobody here has triaged it yet, so a schedule firing over
    unchanged work starts nothing. It was not written by the configured user — their own comments
    are the answers, not the questions. And the thread it hangs in does not end in one
    of the user's comments: once he has replied, the reviewer's comment is settled, and
    answering somebody never deletes what they wrote, so a rule that only counted other
    people's comments would keep triaging the same conversation forever.
    """
    comments = list(pull_request.comments.all())
    by_github_id = {comment.github_id: comment for comment in comments}
    last_in_thread: dict[int, models.PRComment] = {}
    for comment in comments:
        last_in_thread[thread_root(comment, by_github_id).github_id] = comment
    return [
        comment
        for comment in comments
        if comment.triaged_at is None
        and from_a_reviewer(comment)
        and comment.author != settings.GITHUB_USER
        and last_in_thread[thread_root(comment, by_github_id).github_id].author
        != settings.GITHUB_USER
    ]


def judged_comments(pull_request: models.PullRequest) -> list[models.PRComment]:
    """The other people's comments on a PR that an earlier triage already judged.

    The configured user's own comments are left out: those are the answers, which a
    session can read on GitHub, and nothing was ever judged about them.
    """
    return list(
        pull_request.comments.filter(triaged_at__isnull=False).exclude(
            author=settings.GITHUB_USER
        )
    )


def mark_triaged(comments: list[models.PRComment], session: models.Session) -> None:
    """Record that this session judged these comments, so nothing judges them again.

    A schedule sees the same pull request every time it fires, and answering a reviewer never
    deletes what they wrote, so the feed a later run reads is the feed this one read.
    Being triaged therefore has to live on the comment itself: it is what takes the
    comment out of the pending set for good, and it is per comment rather than per pull
    request because one new comment is a new question nobody has judged.
    """
    models.PRComment.objects.filter(id__in=[comment.id for comment in comments]).update(
        triaged_by=session, triaged_at=timezone.now()
    )


def triage_pull_request(
    run: models.CronRun,
    runner: ClaudeRunner,
    pull_request: models.PullRequest,
    directory: str,
) -> models.Session:
    """Run one triage session for one pull request, and act on what it concluded.

    As with briefs, the session row is written before the process is started, so the
    sessions page never shows a ``claude`` running with nothing to explain it, and a
    crash still leaves the session behind to be found. The session is linked to the PR's
    ticket, because that is where the resulting work will land — a session that found
    its ticket only at the end could not be followed while it ran.

    ``directory`` is the repository's configured checkout; the ticket's own worktree is
    used instead when a person chose one, since the branch under review is the one
    checked out there.
    """
    directory = sessions.directory_for(pull_request.ticket, directory)
    # Read before the run, because what this session judged is what was pending when
    # it started; a comment landing mid-run was never in front of it.
    pending = pending_comments(pull_request)
    session = sessions.create_managed_session(
        purpose=models.SessionPurpose.PR_TRIAGE,
        directory=directory,
        model=TRIAGE_MODEL,
        effort=TRIAGE_EFFORT,
        ticket=pull_request.ticket,
        cron_run=run,
    )
    result = runner.run(
        ClaudeRequest(
            prompt=triage_prompt(
                pull_request,
                analysis_path(session),
                pending,
                judged_comments(pull_request),
            ),
            cwd=directory,
            session_id=session.session_id,
            model=session.model,
            effort=session.effort,
            timeout=settings.CLAUDE_SESSION_TIMEOUT_SECONDS,
            add_dirs=(str(triage_dir()), TRIAGE_SCRATCH_DIR),
            json_schema=TRIAGE_SCHEMA,
            allowed_tools=TRIAGE_ALLOWED_TOOLS,
            disallowed_tools=TRIAGE_DISALLOWED_TOOLS,
            append_system_prompt=TRIAGE_SYSTEM_PROMPT,
            max_budget_usd=settings.CLAUDE_MAX_BUDGET_USD,
        )
    )
    if not result.ok:
        # Nothing judged these comments, so they stay pending and the next run owes
        # them a triage; this run is recorded only as the failure it was.
        record_failure(pull_request, session, result)
        return session
    analysis = read_analysis(session, result)
    if analysis is not None:
        store_judgements(pull_request, analysis)
        if analysis.needs_a_human:
            create_tasks(pull_request, session, analysis)
            hand_to_a_human(pull_request, session, analysis)
        # Judged either way: the comments had their turn, and leaving them pending
        # would hand the same unchanged feed to the next run forever.
        mark_triaged(pending, session)
    return session


def cannot_triage(
    run: models.CronRun, pull_request: models.PullRequest, reason: str
) -> models.Alert:
    """Record why a triage could not look at one of a ticket's PRs.

    Whether a person pressed the button or turned the schedule on, they asked for this
    ticket's PRs to be triaged, and are owed the reason when one cannot be — or the
    schedule would tick over in silence for ever.
    """
    return models.Alert.objects.create(
        kind=models.AlertKind.CRON_ERROR,
        cron_run=run,
        ticket=pull_request.ticket,
        pull_request=pull_request,
        message=f"Could not triage PR #{pull_request.number}: {reason}",
    )


def make_linear_client() -> linear.LinearClient | None:
    """The Linear client triage asks for a ticket's PRs, or ``None`` with no key.

    Triage does not need Linear — a ticket whose PRs are already linked is triaged
    without it — so a blank ``LINEAR_API_KEY`` only means the lookup in
    ``find_pull_requests_on_linear`` is not made, never that triage is skipped.
    """
    return linear.LinearClient(settings.LINEAR_API_KEY) if settings.LINEAR_API_KEY else None


def open_pull_requests(ticket: models.Ticket) -> list[models.PullRequest]:
    return list(ticket.pull_requests.filter(state=models.PullRequestState.OPEN))


def find_pull_requests_on_linear(
    run: models.CronRun,
    ticket: models.Ticket,
    client: github.GhClient,
    linear_client: linear.LinearClient | None,
) -> None:
    """Ask Linear for the PRs of a ticket that has no open one linked here.

    The PR import guesses a PR's ticket from its branch or title, and a guess can miss,
    so a ticket whose triage is on can hold no PR at all while Linear's GitHub
    integration knows exactly which PR is the work on it. Before triage concludes there
    is nothing to look at, the issue's attachments are read and their PRs brought in
    (``pull_requests.import_from_linear``), linked in the ``cron`` actor's name.

    When that still leaves nothing open — Linear could not be asked, has no such
    issue, or lists no open PR — the person who turned triage on is told why it has
    nothing to look at, rather than the schedule ticking over in silence. The schedule
    fires every ten minutes and the answer rarely changes in between, so the alert is a
    standing one (``pull_requests.standing_cron_error``): one per reason, not per tick.

    A ticket with no Linear identifier, or a run with no Linear key, has nobody to ask,
    so nothing is asked and nothing is said, as before.
    """
    identifier = ticket.linear_identifier or linear_identifiers.identifier_in_url(
        ticket.linear_url
    )
    if not identifier or linear_client is None:
        return
    nothing = f"Nothing to triage on {identifier}: no open pull request is linked to it"
    try:
        issue = linear_client.issue(identifier)
    except linear.LinearError as error:
        reason = f"{nothing}, and Linear could not be asked for one: {error}"
    else:
        if issue is None:
            reason = f"{nothing}, and Linear has no issue {identifier}."
        elif not issue.pull_request_urls:
            reason = f"{nothing}, and Linear lists no pull request on the issue."
        else:
            pull_request_service.import_from_linear(
                client,
                ticket,
                issue.pull_request_urls,
                actors.CRON,
                actors.CRON,
                cron_run=run,
            )
            if open_pull_requests(ticket):
                return
            reason = (
                f"{nothing}, and none of the pull requests Linear lists on the issue "
                f"is open and linked to this ticket."
            )
    pull_request_service.standing_cron_error(ticket, reason, cron_run=run)


def triage_ticket(
    run: models.CronRun,
    ticket: models.Ticket,
    runner: ClaudeRunner,
    client: github.GhClient,
    linear_client: linear.LinearClient | None = None,
) -> tuple[list[models.Session], int]:
    """Triage each open pull request of one ticket that has a comment waiting.

    Returns the sessions started, and how many of the ticket's PRs were left unlooked
    at because the run's session allowance was spent.

    GitHub is asked first, for each PR: nothing else keeps the stored row current now
    that imports only happen when a person asks for one. What it says about the PR
    itself is written onto the row, so a PR merged or closed since the last look is
    passed over — its conversation is finished, and a triage would make work on code
    that has shipped. Then its comments are read, because the stored conversation is as
    old as the last look and a triage is about what was said since.

    A PR nobody is waiting on starts nothing — a session with no comment to judge is
    paid for and concludes nothing — so a quiet ticket costs a few ``gh`` reads per PR
    and no session, however often it is looked at. A PR that cannot be looked at says why in an
    alert and the rest still get their turn.

    A ticket with no open PR linked asks Linear for one first, through
    ``linear_client`` (see ``find_pull_requests_on_linear``); without one, it has none.
    """
    waiting = open_pull_requests(ticket)
    if not waiting:
        find_pull_requests_on_linear(run, ticket, client, linear_client)
        waiting = open_pull_requests(ticket)
    started = []
    for index, pull_request in enumerate(waiting):
        directory = settings.REPO_DIRS.get(pull_request.repo)
        if not directory:
            cannot_triage(
                run, pull_request, f"REPO_DIRS has no checkout for {pull_request.repo}."
            )
            continue
        try:
            pull_request_service.refresh(client, pull_request)
            if pull_request.state != models.PullRequestState.OPEN:
                continue
            pull_request_service.store_comments(client, pull_request)
        except github.GitHubError as error:
            cannot_triage(run, pull_request, str(error))
            continue
        if not pending_comments(pull_request):
            continue
        if sessions.remaining_session_budget(run) <= 0:
            return started, len(waiting) - index
        started.append(triage_pull_request(run, runner, pull_request, directory))
    return started, 0


def work_due(now) -> bool:
    """Whether any ticket's triage schedule has fallen due."""
    return bool(automations.due(models.Automation.PR_TRIAGE, now))


def stand_down(run: models.CronRun) -> None:
    """Give the due schedules their turn, for a run whose triage step could not start.

    Left due, they would start the same empty run, and the same alert, every minute
    until the config is fixed.
    """
    automations.advance_due(models.Automation.PR_TRIAGE)


def triage_scheduled(run: models.CronRun) -> list[models.Session]:
    """Triage the tickets whose triage schedule has fallen due.

    Each due ticket is looked at once and then waits for its next slot
    (``automations.advance``), whether or not a session was started: "nothing new was
    said" is the usual answer, and it is an answer. The exception is a ticket the run
    could not finish because its session allowance ran out. That one is left due, so
    the next minute's tick takes it up again, and the PRs already triaged cost it
    nothing, since their comments are marked. The work is deferred, never dropped.

    A ticket a person is triaging by hand at this moment is given its turn without
    being looked at: two sessions over the same comments would write every task twice.
    """
    runner = ClaudeRunner(settings.CLAUDE_BIN)
    client = github.GhClient()
    linear_reader = make_linear_client()
    started = []
    for schedule in automations.due(models.Automation.PR_TRIAGE, timezone.now()):
        if automations.running_on_demand(schedule.ticket, models.Automation.PR_TRIAGE):
            automations.advance(schedule)
            continue
        sessions_started, left = triage_ticket(
            run, schedule.ticket, runner, client, linear_reader
        )
        started += sessions_started
        if not left:
            automations.advance(schedule)
    return started


def triage_on_demand(run: models.CronRun) -> list[models.Session]:
    """Triage the open pull requests of the one ticket a person asked about.

    The ticket's triage schedule is not consulted: it is for what the clock does
    unasked, and asking was the request. Otherwise this is what the schedule does
    (``triage_ticket``), so a run that started no session means every reviewer has
    been answered or already judged. A run a person asked for has no next minute to
    leave work to, so PRs left over when the allowance ran out are said in an alert.
    """
    ticket = run.ticket
    if ticket is None:
        return []
    started, left = triage_ticket(
        run,
        ticket,
        ClaudeRunner(settings.CLAUDE_BIN),
        github.GhClient(),
        make_linear_client(),
    )
    if left:
        sessions.record_allowance_spent(run, ticket=ticket, left=left, noun="pull request")
    return started
