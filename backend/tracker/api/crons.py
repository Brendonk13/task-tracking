from typing import List

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router
from ninja.responses import Status

from tracker import models, schemas
from tracker.services import crons, global_automations

router = Router(tags=["crons"])


def start_or_join(kind: models.CronRunKind) -> Status:
    """Start a run of ``kind`` in a detached worker, or join the one in flight.

    Both trigger endpoints answer the same way, because both kinds are the same
    machinery: 202 with a run that is already ``running`` when this call started it,
    200 with the run already in flight when there was one. Only the kind differs, and
    single flight is per kind, so an import in flight never turns a tick into a join,
    nor the other way round.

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


@router.post(
    "/tick",
    response={200: schemas.CronRun, 202: schemas.CronRun, 204: None},
)
def tick(request):
    """The clock: run whatever has fallen due this minute.

    This is the one endpoint a system cron line hits, once a minute. It asks which
    tickets have a schedule whose slot has come (``services.automations``) and whether
    a commit range is waiting to be explained, and when there is anything, a detached
    worker does it: 202 with the run it started.

    When nothing is due there is nothing for a run to do, and it answers 204 without
    recording one. A row per minute that says "nothing was due" would bury the runs
    that did something, and the history is where a person goes to find those.

    Only one scheduled run works at a time. A tick that arrives while the last one is
    still going joins it with 200, before anything is counted, and starts nothing; what
    has fallen due meanwhile stays due, and the first tick after the run ends takes it.

    The same tick is also the clock of the global automations: when the nightly rebase
    schedule has come it starts (or joins) a ``rebase_prs`` run too, alongside whatever
    the scheduled kind does — they are different kinds, so neither waits for the other.
    A rebase slot more than ``MISSED_SLOT_GRACE`` old (the machine was asleep at 3 AM)
    is not run; the schedule just moves to its next slot. The answer is the scheduled
    run when there is one, else the rebase run, else 204.
    """
    crons.reap_stale()
    now = timezone.now()
    answer = None
    running = crons.running_run(models.CronRunKind.SCHEDULED)
    if running is not None:
        answer = Status(200, running)
    elif crons.work_due(now):
        answer = start_or_join(models.CronRunKind.SCHEDULED)
    rebase = models.GlobalAutomationKind.REBASE_PRS
    if global_automations.take_due(rebase, now):
        rebase_answer = start_or_join(global_automations.RUN_KINDS[rebase])
        if answer is None:
            answer = rebase_answer
    return answer if answer is not None else Status(204, None)


@router.post("/import", response={200: schemas.CronRun, 202: schemas.CronRun})
def start_import(request):
    """Read Linear and GitHub for new tickets and pull requests, because a person asked.

    No clock does this: it is the header's button. It records the run here, then lets
    a detached worker do it (§4 C5.1, C5.2). An import talks to Linear and GitHub and
    can take longer than a request should hold, and longer than the autoreloading web
    process can promise to live. So the answer is 202 with a run that is already
    ``running``: the work has been accepted and started elsewhere, and
    ``GET /crons/summary`` is how the caller follows it.

    Only one import runs at a time. A caller that arrives while one is in flight is not
    doing anything wrong, so it joins that run with 200 and no second worker is started;
    202 is kept for "I started one".
    """
    return start_or_join(models.CronRunKind.IMPORT)


@router.get("/summary", response=schemas.CronsSummary)
def crons_summary(request):
    """What the header shows: whether an import is in flight, and what the last one did.

    Only imports count. A scheduled run starts whenever a ticket falls due, and a header
    that reported those would read "running" for much of the day and hide the import a
    person pressed the button to start.
    """
    imports = models.CronRun.objects.filter(kind=models.CronRunKind.IMPORT)
    return {
        "running": imports.filter(status=models.CronRunStatus.RUNNING).exists(),
        # Newest first, per CronRun.Meta.ordering, so the first row is the latest import.
        "last_run": imports.first(),
    }


@router.get("/runs", response=List[schemas.CronRun])
def list_runs(request):
    # Every kind, newest first, per CronRun.Meta.ordering.
    return models.CronRun.objects.all()


@router.get("/runs/{int:run_id}", response=schemas.CronRun)
def get_run(request, run_id: int):
    return get_object_or_404(models.CronRun, id=run_id)
