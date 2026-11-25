from typing import List

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router
from ninja.responses import Status

from tracker import models, schemas
from tracker.services import crons, diff_explanations

router = Router(tags=["crons"])


def start_or_join(kind: models.CronRunKind) -> Status:
    """Start a run of ``kind`` in a detached worker, or join the one in flight.

    Both trigger endpoints answer the same way, because both kinds are the same
    machinery: 202 with a run that is already ``running`` when this call started it,
    200 with the run already in flight when there was one. Only the kind differs, and
    single flight is per kind, so a pass in flight never turns an explain-diffs trigger
    into a join, nor the other way round.

    Two callers racing both pass the check below, so the last word is the
    ``one_running_cron_run_per_kind`` constraint: the loser's INSERT fails and it joins
    the winner's run like any other late caller — or, if the winner has already
    finished by then, starts the run itself, since either way the caller is answered
    with a run that exists.
    """
    # Before asking whether a run is in flight, discard the ones that only look like
    # it: a run whose worker died without closing its row would otherwise block every
    # later trigger for ever (§4 C5.3).
    crons.reap_stale()
    running = crons.running_run(kind)
    if running is not None:
        return Status(200, running)
    try:
        with transaction.atomic():
            run = crons.start_run(models.CronRunTrigger.API, kind=kind)
    except IntegrityError:
        # The winner of that race may already have finished by the time we look, and a
        # caller cannot follow a run that is not there, so the run is asked for again
        # rather than assumed: join the one still in flight, or, when the race left
        # nothing running, start the run this caller asked for after all.
        joined = crons.running_run(kind)
        if joined is not None:
            return Status(200, joined)
        run = crons.start_run(models.CronRunTrigger.API, kind=kind)
    crons.spawn_worker(run)
    return Status(202, run)


@router.post("/run", response={200: schemas.CronRun, 202: schemas.CronRun})
def start_run(request):
    """Record the pass here, then let a detached worker do it (§4 C5.1, C5.2).

    A cron pass talks to Linear, GitHub and Claude Code and takes minutes, which is far
    longer than a request should hold and longer than the autoreloading web process can
    promise to live. So the answer is 202 with a run that is already ``running``: the
    work has been accepted and started elsewhere, and ``GET /crons/summary`` is how the
    caller follows it.

    Only one pass runs at a time. A caller that arrives while one is in flight is not
    doing anything wrong, so it joins that run with 200 and no second worker is started;
    202 is kept for "I started one". ``start_or_join`` is where that lives, because the
    explain-diffs trigger keeps the same promise.
    """
    return start_or_join(models.CronRunKind.PASS)


@router.post(
    "/explain-diffs/run",
    response={200: schemas.CronRun, 202: schemas.CronRun, 204: None},
)
def start_explain_diffs_run(request):
    """Check the PRs someone asked to have explained, when any of them is due.

    This is meant to be hit every minute by a system cron line, so it answers the way a
    pass trigger does — 202 with a run it started, 200 with the one already in flight —
    with one addition: when no marked PR's interval has run out and no commit range is
    waiting to be explained there is nothing for a run to do, and it answers 204 without
    recording one. A row per minute that says "nothing was due" would bury the runs that
    did something, and the history is where a person goes to find those.

    A run already in flight is joined before anything is counted, so a long explanation
    is followed rather than doubled, whether or not more PRs have fallen due behind it.
    """
    crons.reap_stale()
    running = crons.running_run(models.CronRunKind.EXPLAIN_DIFFS)
    if running is not None:
        return Status(200, running)
    if not diff_explanations.work_due(timezone.now()):
        return Status(204, None)
    return start_or_join(models.CronRunKind.EXPLAIN_DIFFS)


@router.get("/summary", response=schemas.CronsSummary)
def crons_summary(request):
    """What the header shows: whether a pass is in flight, and what the last one did.

    Only passes count. The explain-diffs run fires every minute a marked PR is due, and
    a header that reported it would read "running" for most of the day and hide the
    pass a person pressed the button to start.
    """
    passes = models.CronRun.objects.filter(kind=models.CronRunKind.PASS)
    return {
        "running": passes.filter(status=models.CronRunStatus.RUNNING).exists(),
        # Newest first, per CronRun.Meta.ordering, so the first row is the latest pass.
        "last_run": passes.first(),
    }


@router.get("/runs", response=List[schemas.CronRun])
def list_runs(request):
    # Every kind, newest first, per CronRun.Meta.ordering.
    return models.CronRun.objects.all()


@router.get("/runs/{int:run_id}", response=schemas.CronRun)
def get_run(request, run_id: int):
    return get_object_or_404(models.CronRun, id=run_id)
