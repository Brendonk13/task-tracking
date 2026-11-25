"""A PR's commits one at a time, and explanations of the change between any two of them.

The whole-PR explanation (``diff_explanations``) answers "what does this PR do". A
reviewer coming back to a PR that has moved on wants something narrower: "what did
this push change", or "what did this one commit do". So a PR's commits are listed
straight from GitHub, each with the commit before it, and a person can ask for the
change between any two of them to be explained.

Commits are read live rather than cached on the PR row: the list is only wanted when
someone opens it, it changes with every push, and a stale list would offer ranges that
no longer exist. What *is* stored is the request, because an explanation is a paid
session that takes minutes; the cron picks up the pending ones (see
``diff_explanations.explain_ranges``). A range names fixed commits and so never goes
stale, which is why a range is explained once and never again.
"""

from dataclasses import dataclass

from django.db import IntegrityError, transaction

from tracker import models
from tracker.integrations import github

SHORT_SHA_LENGTH = 7
"""How many characters of a commit id the UI shows, the way git and GitHub do."""

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
"""The most commits one page will carry, however many are asked for.

GitHub has already answered with every commit by the time a page is cut, so the cap
is not about ``gh``; it keeps one response a size the UI can render without a stall.
"""

NOT_AN_ANCESTOR = "base is not an ancestor of head in this PR"


class RangeError(ValueError):
    """A range a person asked for that cannot be explained; the message says why."""


@dataclass(frozen=True)
class CommitEntry:
    """One of the PR's commits and the commit its own change is measured from."""

    commit: github.PullRequestCommit
    base_sha: str


def short(sha: str) -> str:
    return sha[:SHORT_SHA_LENGTH]


def compare_url(repo: str, base_sha: str, head_sha: str) -> str:
    """GitHub's page for exactly ``base..head``.

    The compare page is three-dot, i.e. from the merge base of the two. For a base that
    is an ancestor of head — which every consecutive pair on a PR is — the merge base is
    base itself, so the page shows exactly the commits after base up to head.
    """
    return f"https://github.com/{repo}/compare/{base_sha}...{head_sha}"


def entries(listed: github.PullRequestCommits) -> list[CommitEntry]:
    """Every commit, newest first, each paired with the one before it.

    ``gh`` lists the branch oldest first, which is the order that says what came before
    what, so the pairing is done in that order and only then turned round: a reviewer
    reads a PR's history from the latest push backwards. The oldest commit has nothing
    before it on the branch, so its change is measured from the commit the PR grew from.
    """
    paired = []
    before = listed.base_sha
    for commit in listed.commits:
        paired.append(CommitEntry(commit=commit, base_sha=before))
        before = commit.sha
    return list(reversed(paired))


def commits_page(
    pull_request: models.PullRequest,
    listed: github.PullRequestCommits,
    *,
    offset: int,
    limit: int,
) -> dict:
    """One page of ``listed``, newest first, with each commit's stored explanation.

    The explanations for the page are read in one query and matched in Python on the
    exact pair, because a commit's explanation is the one of ``(its base, it)`` and
    nothing wider: a range that happens to end on the same commit explains more than
    that commit did.
    """
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    offset = max(0, offset)
    everything = entries(listed)
    page = everything[offset : offset + limit]
    stored = {
        (explanation.base_sha, explanation.head_sha): explanation
        for explanation in models.CommitRangeExplanation.objects.filter(
            pull_request=pull_request,
            head_sha__in=[entry.commit.sha for entry in page],
        ).select_related("session")
    }
    following = offset + len(page)
    return {
        "items": [
            {
                "sha": entry.commit.sha,
                "short_sha": short(entry.commit.sha),
                "headline": entry.commit.headline,
                "committed_at": entry.commit.committed_at,
                "author": entry.commit.author,
                "base_sha": entry.base_sha,
                "compare_url": compare_url(
                    pull_request.repo, entry.base_sha, entry.commit.sha
                ),
                "explanation": stored.get((entry.base_sha, entry.commit.sha)),
            }
            for entry in page
        ],
        "total": len(everything),
        "offset": offset,
        "next_offset": following if following < len(everything) else None,
        "base_sha": listed.base_sha,
    }


def resolve(sha: str, candidates: list[str], what: str) -> str:
    """The one full commit id in ``candidates`` that ``sha`` names, short or long.

    People paste short shas, and the UI may send long ones; both have to land on the
    same row, so a request is always normalised to the full id GitHub listed. A short
    sha that fits two commits is refused rather than guessed at, since explaining the
    wrong range is a paid session nobody wanted.
    """
    wanted = sha.strip().lower()
    if wanted in candidates:
        return wanted
    matches = [candidate for candidate in candidates if candidate.startswith(wanted)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise RangeError(f"{what} {sha} names more than one commit of this pull request")
    raise RangeError(f"{what} {sha} is not a commit of this pull request")


def validated_range(
    pull_request: models.PullRequest,
    client: github.GhClient,
    base_sha: str,
    head_sha: str,
) -> tuple[str, str]:
    """The full ids of a range that can be explained, or ``RangeError`` saying why not.

    Head must be one of the PR's own commits: an explanation of anything else is not an
    explanation of this PR. Base may also be the commit the PR grew from, so the first
    commit — or the whole PR up to some point — can be asked for.

    Being on the PR is not enough: the branch may have been force-pushed, or merged main
    in, so two of its commits need not be one after the other. The compare endpoint is
    the authority on ancestry, and only ``ahead`` — base strictly before head — is a
    range with a change to explain. ``identical`` is nothing to explain, and ``behind``
    or ``diverged`` would explain a diff that runs backwards or across two histories.
    The same commit twice is refused before GitHub is asked, since the answer is known.
    """
    listed = client.pr_commits(pull_request.repo, pull_request.number)
    shas = [commit.sha.lower() for commit in listed.commits]
    head = resolve(head_sha, shas, "head_sha")
    base = resolve(base_sha, [listed.base_sha.lower(), *shas], "base_sha")
    if base == head:
        raise RangeError(f"{NOT_AN_ANCESTOR}: base and head are the same commit")
    status = client.compare(pull_request.repo, base, head).status
    if status != "ahead":
        why = {
            "identical": "the two commits are identical",
            "behind": "head comes before base",
            "diverged": "the two commits are on different lines of history",
        }.get(status, f"GitHub says the two are {status}")
        raise RangeError(f"{NOT_AN_ANCESTOR}: {why}")
    return base, head


def request_explanation(
    pull_request: models.PullRequest, base_sha: str, head_sha: str
) -> tuple[models.CommitRangeExplanation, bool]:
    """The explanation row for ``base..head``, created ``pending`` if there was none.

    Returns the row and whether this call made it. A row that already exists is the
    answer as it stands — pending, running or done alike — because the range cannot
    have changed and a second session would say the same thing. The exception is a row
    that failed: asking again is how a person retries, so it is put back to ``pending``
    and its error cleared for the cron to pick up.

    Two requests racing both miss the lookup, so the last word is the unique
    constraint: the loser's INSERT fails and it takes the winner's row, which is the
    row it would have found had it arrived a moment later.
    """
    try:
        with transaction.atomic():
            explanation, created = models.CommitRangeExplanation.objects.get_or_create(
                pull_request=pull_request, base_sha=base_sha, head_sha=head_sha
            )
    except IntegrityError:
        explanation = models.CommitRangeExplanation.objects.get(
            pull_request=pull_request, base_sha=base_sha, head_sha=head_sha
        )
        created = False
    if explanation.status == models.CommitRangeExplanationStatus.FAILED:
        explanation.status = models.CommitRangeExplanationStatus.PENDING
        explanation.error = ""
        explanation.save(update_fields=["status", "error", "updated_at"])
    return explanation, created
