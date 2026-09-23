from pathlib import Path
from typing import List

from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router
from ninja.errors import HttpError

from tracker import models, schemas
from tracker.services import actors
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
