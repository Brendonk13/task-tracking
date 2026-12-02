from typing import List

from django.db import transaction
from ninja import Router

from tracker import models, schemas
from tracker.api.crons import start_or_join
from tracker.services import global_automations

router = Router(tags=["automations"])


@router.get("", response=List[schemas.GlobalAutomation])
def list_automations(request):
    """Every global automation: what it does, its schedule, and its last run.

    These are about all of one person's work rather than one ticket — today only
    ``rebase_prs``, the nightly rebase of every open PR onto main. Each is off until a
    person turns it on.
    """
    return [
        global_automations.state(automation) for automation in models.GlobalAutomationKind
    ]


@router.patch("/{automation}", response=schemas.GlobalAutomation)
def set_automation(
    request, automation: models.GlobalAutomationKind, payload: schemas.GlobalAutomationIn
):
    """Turn a global automation on or off, or change when it fires.

    Turning it on, or changing ``cron`` while it is on, makes it wait for its next slot
    from now rather than run this minute; turning it off clears the slot. A ``cron``
    that cannot be scheduled answers 422 with the reason, and ``null`` is refused.
    """
    with transaction.atomic():
        global_automations.configure(automation, enabled=payload.enabled, cron=payload.cron)
    return global_automations.state(automation)


@router.post(
    "/{automation}/run", response={200: schemas.CronRun, 202: schemas.CronRun}
)
def run_automation(request, automation: models.GlobalAutomationKind):
    """Run a global automation now, whatever its schedule says.

    202 with the run when this call started it, 200 with the run already in flight
    when there was one; a detached worker does the work, and ``GET /automations``
    (``running``, ``last_run``) is how a caller follows it. The schedule is neither
    consulted nor moved: it works when the automation is off.
    """
    return start_or_join(global_automations.RUN_KINDS[automation])
