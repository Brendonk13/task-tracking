"""The one place this app talks to GitHub, through the ``gh`` CLI.

Read-only by design, the same way the Linear client is: every method here asks a
question, so no code path — not even a buggy one in an unattended cron — can comment
on, merge or close anything. ``gh`` is used rather than the REST API because it already
holds the user's credentials, so this app never handles a GitHub token.

The process is started through ``processes.run`` (PLAN crons §3, S3), which is what
lets a test see the real argv while no ``gh`` is started.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from tracker.integrations import processes

PR_URL = re.compile(
    r"^https?://(?:www\.)?github\.com/"
    r"(?P<owner>[A-Za-z0-9-]+)/(?P<repo>[A-Za-z0-9._-]+)/pull/(?P<number>\d+)"
    r"(?:[/?#].*)?$"
)
"""A pull request's page on GitHub, with whatever tab or anchor a person linked to.

A link is as often to ``/files`` or to one ``#discussion_r...`` comment as to the PR
itself, and it names the same PR either way, so anything after the number is allowed
and ignored. An issue (``/issues/``) or a repo page is not a PR and does not match.
"""


def pr_in_url(url: str | None) -> tuple[str, int] | None:
    """The ``owner/repo`` and number a GitHub PR URL points at, or ``None``.

    ``(repo, number)`` is the identity a ``PullRequest`` row is kept under, so this is
    the one reading of a PR link: Linear's attachments are filtered by it, and the PR
    import asks ``gh`` about exactly what it returns.
    """
    match = PR_URL.match((url or "").strip())
    if match is None:
        return None
    return f"{match['owner']}/{match['repo']}", int(match["number"])


def pr_url(repo: str, number: int) -> str:
    """The plain URL of PR ``number`` in ``repo``: what every spelling of a link to it
    is normalised to, so the same PR linked twice is recognised as once."""
    return f"https://github.com/{repo}/pull/{number}"

PR_FIELDS = (
    "number",
    "title",
    "url",
    "body",
    "headRefName",
    "headRefOid",
    "state",
    "author",
    "commits",
    "isDraft",
    "baseRefName",
)
"""Every field a :class:`PullRequestSummary` is made of.

``gh`` prints only what ``--json`` names, so anything missing here is a column that
could never be filled — the list is the wire format of a PR row, not a preference.
"""


class GitHubError(RuntimeError):
    """``gh`` could not answer, or answered with something we cannot use."""


def _parsed_time(value) -> datetime | None:
    """One of GitHub's ISO timestamps as an aware UTC datetime, or ``None``.

    GitHub writes ``2026-09-17T19:22:22Z``; the trailing ``Z`` is spelled out as an
    offset so every Python this app runs on reads it, and anything that is not a
    timestamp at all is no answer rather than a crash inside an unattended cron.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def last_pushed_at(commits) -> datetime | None:
    """When the branch was last pushed, as near as GitHub will still say.

    GitHub no longer exposes a push time on a pull request: the push events that
    carried one are gone from the API ``gh pr`` reads. What it does give is every
    commit on the branch with its ``committedDate``, and the committer date is reset
    whenever a commit is rewritten — a rebase, an amend, a squash — which is exactly
    what a force-push publishes. So the newest committer date across the PR's commits
    tracks the last push in practice. It is an approximation and is named as one: a
    push of commits made days earlier reads as days old.

    A PR with no commits has never been pushed to, as far as this can tell, so the
    answer is ``None`` rather than a guessed moment.
    """
    dates = [
        parsed
        for commit in commits or []
        if isinstance(commit, dict)
        and (parsed := _parsed_time(commit.get("committedDate"))) is not None
    ]
    return max(dates) if dates else None


@dataclass(frozen=True)
class PullRequestSummary:
    """One pull request, flattened out of ``gh``'s JSON."""

    number: int
    title: str
    url: str
    body: str
    branch: str
    head_sha: str
    state: str
    author: str
    # The newest committer date on the branch; see ``last_pushed_at`` for why that
    # stands in for the push time GitHub no longer reports.
    last_pushed_at: datetime | None = None
    # Whether the author still marks it as a draft. A draft is work nobody is meant to
    # review yet, so the nightly rebase leaves it alone.
    is_draft: bool = False
    # The branch the PR would merge into. Blank when ``gh`` did not say, which nothing
    # may read as ``main``: a PR stacked on another PR's branch must never be rebased
    # onto main, because that would pull the lower PR's commits into it.
    base_branch: str = ""

    @classmethod
    def from_json(cls, item: dict) -> "PullRequestSummary":
        return cls(
            number=item["number"],
            title=item.get("title") or "",
            url=item.get("url") or "",
            # An empty PR description comes back as ``null``; our column is non-null.
            body=item.get("body") or "",
            branch=item.get("headRefName") or "",
            head_sha=item.get("headRefOid") or "",
            # ``gh`` shouts ``OPEN``/``MERGED``; the rest of this API speaks lower case.
            state=(item.get("state") or "").lower(),
            author=(item.get("author") or {}).get("login") or "",
            last_pushed_at=last_pushed_at(item.get("commits")),
            is_draft=bool(item.get("isDraft")),
            base_branch=item.get("baseRefName") or "",
        )


PR_COMMIT_FIELDS = ("commits", "baseRefOid", "headRefOid")
"""What ``pr_commits`` asks ``gh pr view`` for.

``commits`` is the branch's own history, oldest first. ``baseRefOid`` is *not* the
commit the branch grew from: it is the tip of the base branch as GitHub last saw it,
which is ahead of the fork point as soon as anything else merges to main. It is asked
for only as one side of the compare that finds the real fork point (see
``pr_commits``), with ``headRefOid`` as the other.
"""


@dataclass(frozen=True)
class PullRequestCommit:
    """One commit on a pull request's branch, flattened out of ``gh``'s JSON."""

    sha: str
    headline: str
    committed_at: datetime | None
    author: str

    @classmethod
    def from_json(cls, item: dict) -> "PullRequestCommit":
        # A commit can have several authors (co-authored-by trailers GitHub resolved);
        # the first is the one who made it, and a login is preferred to a display name
        # because it is what every other author column in this app holds.
        authors = [a for a in item.get("authors") or [] if isinstance(a, dict)]
        first = authors[0] if authors else {}
        return cls(
            sha=item.get("oid") or "",
            headline=item.get("messageHeadline") or "",
            committed_at=_parsed_time(item.get("committedDate")),
            author=first.get("login") or first.get("name") or "",
        )


@dataclass(frozen=True)
class PullRequestCommits:
    """A PR's commits, oldest first, and the commit the oldest of them grew from."""

    base_sha: str
    commits: tuple[PullRequestCommit, ...]


@dataclass(frozen=True)
class Comparison:
    """What GitHub's compare endpoint says about ``base...head``.

    ``status`` is GitHub's own word: ``ahead`` when base is a strict ancestor of head,
    ``behind`` the other way round, ``identical`` for the same commit, ``diverged`` when
    neither contains the other. ``merge_base_sha`` is the newest commit both share.
    """

    status: str
    ahead_by: int
    behind_by: int
    merge_base_sha: str


REVIEW_COMMENT = "review_comment"
ISSUE_COMMENT = "issue_comment"
REVIEW = "review"

COMMENT_FEEDS = (
    # Inline comments on the diff, threaded through ``in_reply_to_id``.
    (REVIEW_COMMENT, "pulls/{number}/comments"),
    # Comments on the PR as an issue, which is where the bots talk.
    (ISSUE_COMMENT, "issues/{number}/comments"),
    # The reviews themselves, whose body is the "here is what I think" note.
    (REVIEW, "pulls/{number}/reviews"),
)
"""The three places GitHub keeps the conversation on a pull request.

A triage that read only one of them would answer half the review, and the kinds are
stored alongside the id because the three feeds number their items separately: the same
id can name a review comment and a review. The values pair with
``models.PRCommentKind``.
"""


@dataclass(frozen=True)
class PRCommentPayload:
    """One thing somebody said on a pull request, flattened out of one of the feeds."""

    kind: str
    github_id: int
    in_reply_to_id: int | None
    author: str
    is_bot: bool
    body: str
    path: str
    line: int | None
    url: str
    # The diff lines an inline comment hangs off, as GitHub quotes them; blank on the
    # two flat feeds, which are about the PR rather than a line of it.
    diff_hunk: str = ""

    @classmethod
    def from_json(cls, kind: str, item: dict) -> "PRCommentPayload":
        user = item.get("user") or {}
        return cls(
            kind=kind,
            github_id=item["id"],
            # Only an inline comment can be a reply; the other two feeds are flat.
            in_reply_to_id=item.get("in_reply_to_id"),
            author=user.get("login") or "",
            # GitHub says so itself, rather than us guessing from a ``[bot]`` suffix.
            is_bot=(user.get("type") or "") == "Bot",
            body=item.get("body") or "",
            # Only an inline comment hangs off a file, and a comment on an outdated
            # diff has lost its line.
            path=item.get("path") or "",
            line=item.get("line"),
            # The page a human opens to read it, not the API URL.
            url=item.get("html_url") or "",
            diff_hunk=item.get("diff_hunk") or "",
        )


class GhClient:
    """A read-only ``gh`` client. Construct it with the executable to run."""

    def __init__(self, binary: str = "gh"):
        self._binary = binary

    def open_prs(self, repo: str, author: str) -> list[PullRequestSummary]:
        """The open pull requests ``author`` has in ``repo``.

        The narrowing is done by ``gh`` rather than by us: a busy repository answers
        with thousands of PRs, and filtering them here would mean paging all of them
        over the wire first only to throw nearly all of them away.
        """
        return [
            PullRequestSummary.from_json(item)
            for item in self._query(
                "pr",
                "list",
                "--repo",
                repo,
                "--author",
                author,
                "--state",
                "open",
                "--json",
                ",".join(PR_FIELDS),
            )
        ]

    def pr(self, repo: str, number: int) -> PullRequestSummary:
        """What GitHub currently says about one pull request in ``repo``.

        A listing only ever answers with the PRs that still match it, so a PR that has
        left ``--state open`` can only be asked about by name: this is how a row learns
        it was merged or closed instead of sitting at ``open`` forever.

        ``_query`` reads a silent ``gh`` as an empty listing, which is the right answer
        for a listing and no answer at all for one named PR, so the shape is checked
        here: a caller of this boundary is promised ``GitHubError`` when ``gh`` could
        not say anything usable, not a ``TypeError`` from unpacking a list as a PR.
        """
        answer = self._query(
            "pr",
            "view",
            str(number),
            "--repo",
            repo,
            "--json",
            ",".join(PR_FIELDS),
        )
        if not isinstance(answer, dict):
            raise GitHubError(f"gh did not describe pull request {number} in {repo}")
        return PullRequestSummary.from_json(answer)

    def pr_commits(self, repo: str, number: int) -> PullRequestCommits:
        """Every commit on one pull request, oldest first, and the commit before them.

        The commit before the oldest one is what an explanation of "the first commit"
        diffs against, and ``gh pr view`` has no field that names it: ``commits`` carries
        no parents, and ``baseRefOid`` is the base branch's tip, which stops being an
        ancestor of the branch the moment someone else merges to main — a compare from
        it would then read ``diverged`` and refuse every range that starts at the base.
        What does name it is the merge base of that tip and the PR's head, which the
        compare endpoint reports for free: the newest commit main and the branch share,
        which is the commit the branch grew from (or the last main it merged in).

        That is two ``gh`` calls, both reads. The compare is trimmed with ``--jq`` in
        ``compare``, because GitHub otherwise answers with every file of the whole PR.
        """
        answer = self._query(
            "pr",
            "view",
            str(number),
            "--repo",
            repo,
            "--json",
            ",".join(PR_COMMIT_FIELDS),
        )
        if not isinstance(answer, dict):
            raise GitHubError(f"gh did not describe pull request {number} in {repo}")
        base_ref = answer.get("baseRefOid") or ""
        head = answer.get("headRefOid") or ""
        if not base_ref or not head:
            raise GitHubError(f"gh did not say where pull request {number} in {repo} starts")
        commits = tuple(
            PullRequestCommit.from_json(item)
            for item in answer.get("commits") or []
            if isinstance(item, dict) and item.get("oid")
        )
        merge_base = self.compare(repo, base_ref, head).merge_base_sha
        if not merge_base:
            raise GitHubError(f"GitHub did not say where pull request {number} forked")
        return PullRequestCommits(base_sha=merge_base, commits=commits)

    def compare(self, repo: str, base: str, head: str) -> Comparison:
        """How ``head`` relates to ``base`` in ``repo``, in GitHub's own words.

        A plain GET on ``repos/{repo}/compare/{base}...{head}``: no method flag and no
        field flag, so ``gh api`` cannot turn it into a write. The answer is cut down to
        the four things asked for with ``--jq``, because the full compare carries every
        commit and every patched file between the two, which for a large PR is megabytes
        read only to be thrown away.
        """
        answer = self._query(
            "api",
            f"repos/{repo}/compare/{base}...{head}",
            "--jq",
            "{status: .status, ahead_by: .ahead_by, behind_by: .behind_by, "
            "merge_base_sha: .merge_base_commit.sha}",
        )
        if not isinstance(answer, dict) or not answer.get("status"):
            raise GitHubError(f"GitHub could not compare {base} with {head} in {repo}")
        return Comparison(
            status=str(answer["status"]),
            ahead_by=int(answer.get("ahead_by") or 0),
            behind_by=int(answer.get("behind_by") or 0),
            merge_base_sha=answer.get("merge_base_sha") or "",
        )

    def comments(self, repo: str, number: int) -> list[PRCommentPayload]:
        """Everything said on one pull request, from all three of GitHub's feeds.

        Every feed is paginated, so every read is ``--paginate``: a plain ``gh api``
        stops at the first page and a busy PR would silently lose its review from the
        thirty-first comment on. The three answers become one list because the caller
        cares about the conversation, not about which endpoint carried each line.
        """
        return [
            PRCommentPayload.from_json(kind, item)
            for kind, path in COMMENT_FEEDS
            for item in self._query(
                "api",
                "--paginate",
                f"repos/{repo}/{path.format(number=number)}",
            )
        ]

    def _query(self, *arguments: str):
        """Run one ``gh`` question and parse what it printed.

        ``gh`` answers a listing with an array and a single ``pr view`` with an object,
        so the shape belongs to the caller that asked the question.

        ``gh`` reports trouble — a repo that is gone, an expired login — by exiting
        non-zero with a sentence on stderr, so that sentence is what the alert quotes:
        it is the only description of what went wrong that exists. A run that exited
        cleanly and printed nothing is the opposite: it is a listing with nothing in
        it, which is an ordinary answer and not worth waking anybody for.
        """
        completed = processes.run(
            [self._binary, *arguments],
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            said = (completed.stderr or completed.stdout or "").strip()
            raise GitHubError(f"gh exited {completed.returncode}: {said}")
        printed = (completed.stdout or "").strip()
        if not printed:
            return []
        try:
            return json.loads(printed)
        except ValueError as error:
            raise GitHubError(f"gh printed something we cannot read: {error}") from error
