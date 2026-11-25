from pathlib import Path
from typing import List

from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Query, Router
from ninja.errors import HttpError
from ninja.responses import Status

from tracker import models, schemas
from tracker.integrations import github
from tracker.services import actors, commit_ranges
from tracker.services import pull_requests as pull_request_service

router = Router(tags=["pull-requests"])


def _pull_requests():
    """Base queryset for every PR response: no query per row.

    The comment count is annotated, and the rows each item nests — the triage session,
    the explanation and the session that wrote it — are joined in, so a listing stays
    one query however many PRs it holds.
    """
    return models.PullRequest.objects.annotate(
        comment_count=Count("comments")
    ).select_related("last_triage_session", "explanation", "explanation__session")


@router.get("", response=List[schemas.PullRequestItem])
def list_pull_requests(request):
    # Grouped by repo, newest number first, per PullRequest.Meta.ordering.
    return _pull_requests()


@router.get("/{int:pull_request_id}", response=schemas.PullRequestItem)
def get_pull_request(request, pull_request_id: int):
    return get_object_or_404(_pull_requests(), id=pull_request_id)


@router.patch("/{int:pull_request_id}", response=schemas.PullRequestItem)
def patch_pull_request(request, pull_request_id: int, payload: schemas.PullRequestPatch):
    """Link a PR to the ticket a person says it belongs to (C3.7).

    The identifier match only fires when a branch, title or body names a ticket this
    app already holds, so a branch cut before its ticket existed arrives unlinked and
    stays that way until somebody finishes the job by hand.

    Checks run in the A3 order every mutating endpoint here keeps — 404 for the pull
    request, then 400 for the actor, then 400 for the ticket — so a request that names
    two unknown things is told about the pull request first and writes nothing either
    way.
    """
    pull_request = get_object_or_404(_pull_requests(), id=pull_request_id)
    actor = actors.require_actor(payload.actor_session_id)
    ticket = models.Ticket.objects.filter(id=payload.ticket_id).first()
    if ticket is None:
        raise HttpError(400, "unknown ticket")
    pull_request_service.link(pull_request, ticket, payload.actor_session_id, actor["name"])
    return pull_request


@router.put("/{int:pull_request_id}/explain-diff", response=schemas.PullRequestItem)
def set_explain_diff_interval(
    request, pull_request_id: int, payload: schemas.ExplainDiffIn
):
    """Say how often this PR's diff should be explained, or stop it with ``null``.

    This is a setting on how the tracker watches a PR, not a fact about the work, so no
    actor is asked for and no timeline entry is written: the ticket's history is about
    the ticket, and "explain this every ten minutes" changes nothing a reader of that
    history needs to know.

    The last check is forgotten along with the old interval, so a PR that was just
    switched on — or whose interval was shortened — is looked at on the next tick of
    the explain-diffs cron rather than whenever the old interval would have run out.
    """
    pull_request = get_object_or_404(_pull_requests(), id=pull_request_id)
    pull_request.explain_diff_interval_minutes = payload.interval_minutes
    pull_request.explain_diff_checked_at = None
    pull_request.save(
        update_fields=["explain_diff_interval_minutes", "explain_diff_checked_at"]
    )
    return pull_request


@router.get("/{int:pull_request_id}/explanation", include_in_schema=False)
def get_explanation(request, pull_request_id: int):
    """Serve the HTML explanation a session wrote for this PR's diff.

    Like a ticket brief this answers with a page rather than JSON, so it is kept out of
    the OpenAPI document and out of the generated client, which describe the JSON
    contract alone.

    The file lives outside the database, under ``CRON_WORK_DIR``, so the row can outlive
    it; an explanation with no HTML behind it is the same to a reader as never having
    been explained, so it answers 404 rather than raising over a deleted file.
    """
    explanation = get_object_or_404(
        models.DiffExplanation, pull_request_id=pull_request_id
    )
    try:
        html = Path(explanation.html_path).read_bytes()
    except OSError:
        raise HttpError(404, "no explanation for this pull request")
    return HttpResponse(html, content_type="text/html; charset=utf-8")


def _listed_commits(pull_request: models.PullRequest) -> github.PullRequestCommits:
    """The PR's commits as GitHub says they are now, or a 502 naming what ``gh`` said.

    ``gh`` failing — an expired login, a PR deleted upstream, GitHub down — is not a
    bug in this app, so it is answered as the gateway error it is, quoting ``gh``,
    rather than as a 500 that reads like the tracker fell over.
    """
    try:
        return github.GhClient().pr_commits(pull_request.repo, pull_request.number)
    except github.GitHubError as error:
        raise HttpError(502, f"GitHub could not list the commits: {error}")


@router.get(
    "/{int:pull_request_id}/commits", response=schemas.PullRequestCommitsPage
)
def list_commits(
    request,
    pull_request_id: int,
    offset: int = Query(0, ge=0),
    limit: int = Query(commit_ranges.DEFAULT_PAGE_SIZE, ge=1),
):
    """A page of the PR's commits, newest first, read from GitHub on every call.

    Not cached on the PR row: the list changes with every push, is only wanted when a
    person opens it, and a stale copy would offer ranges that are no longer on the
    branch. ``limit`` is capped at ``MAX_PAGE_SIZE`` rather than refused above it, since
    a caller asking for more is served the most there is to give.
    """
    pull_request = get_object_or_404(models.PullRequest, id=pull_request_id)
    listed = _listed_commits(pull_request)
    return commit_ranges.commits_page(pull_request, listed, offset=offset, limit=limit)


@router.get(
    "/{int:pull_request_id}/commit-explanations",
    response=List[schemas.CommitRangeExplanation],
)
def list_commit_explanations(request, pull_request_id: int):
    """Every range of this PR anyone asked to have explained, oldest request first.

    The commits listing only shows each commit's own explanation, so a wider range —
    three pushes at once, say — would have nowhere to appear without this.
    """
    pull_request = get_object_or_404(models.PullRequest, id=pull_request_id)
    return pull_request.commit_explanations.select_related("session")


@router.post(
    "/{int:pull_request_id}/commit-explanations",
    response={200: schemas.CommitRangeExplanation, 201: schemas.CommitRangeExplanation},
)
def request_commit_explanation(
    request, pull_request_id: int, payload: schemas.CommitRangeExplanationIn
):
    """Ask for the change from ``base_sha`` to ``head_sha`` to be explained.

    201 with a new ``pending`` row the explain-diffs cron will pick up; 200 with the row
    that already covers exactly this range, so pressing the button twice never pays for
    a second session. A range that failed is put back to ``pending`` by asking again,
    which is how a person retries. 400 when the range is not one that can be explained
    — see ``commit_ranges.validated_range`` — with a message that says why; 502 when
    GitHub cannot be asked.

    Like the explain-diff interval this is a request about how the tracker reads a PR,
    not a fact about the work, so no actor is asked for and no timeline entry is written.
    """
    pull_request = get_object_or_404(models.PullRequest, id=pull_request_id)
    try:
        base, head = commit_ranges.validated_range(
            pull_request, github.GhClient(), payload.base_sha, payload.head_sha
        )
    except commit_ranges.RangeError as error:
        raise HttpError(400, str(error))
    except github.GitHubError as error:
        raise HttpError(502, f"GitHub could not check the range: {error}")
    explanation, created = commit_ranges.request_explanation(pull_request, base, head)
    return Status(201 if created else 200, explanation)


@router.get(
    "/{int:pull_request_id}/commit-explanations/{int:explanation_id}",
    include_in_schema=False,
)
def get_commit_explanation(request, pull_request_id: int, explanation_id: int):
    """Serve the HTML a session wrote for one commit range of this PR.

    Kept out of the OpenAPI document for the same reason as ``/explanation``: it is a
    page, not JSON. It answers 404 until the file exists — a pending, running or failed
    range has none — and after it has gone from ``CRON_WORK_DIR``, rather than raising.
    The explanation is looked up under its PR, so an id from another PR is a 404 too.
    """
    explanation = get_object_or_404(
        models.CommitRangeExplanation, id=explanation_id, pull_request_id=pull_request_id
    )
    if not explanation.html_path:
        raise HttpError(404, "this range has not been explained yet")
    try:
        html = Path(explanation.html_path).read_bytes()
    except OSError:
        raise HttpError(404, "no explanation for this range")
    return HttpResponse(html, content_type="text/html; charset=utf-8")
