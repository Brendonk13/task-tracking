from typing import List, Optional

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router

from tracker import models, schemas

router = Router(tags=["alerts"])


@router.get("", response=List[schemas.Alert])
def list_alerts(request, hidden: bool = False):
    """The visible alerts, viewed or not; or only the hidden ones when ``hidden=true``.

    Viewing an alert does not remove it from the list, so the page doubles as a log of
    recent notifications. Hiding is the explicit "get this out of my way", and the hidden
    ones stay reachable through the flag; nothing is deleted.
    """
    alerts = models.Alert.objects.all()  # Newest first, per Alert.Meta.ordering.
    return alerts.filter(hidden_at__isnull=not hidden)


# Registered before "/{id}" (A14), or "summary" would be parsed as an id.
@router.get("/summary", response=schemas.AlertsSummary)
def alerts_summary(request):
    """What the nav badge counts: visible alerts nobody has viewed yet."""
    unviewed = models.Alert.objects.filter(viewed_at__isnull=True, hidden_at__isnull=True)
    return {"unviewed_count": unviewed.count()}


@router.post("/view-all", response=schemas.ViewAllAlerts)
def view_all_alerts(request, up_to_id: Optional[int] = None):
    """Mark every unviewed alert as seen in one go: the page's "Mark all viewed" button.

    The alerts stay on the page; only the badge clears. ``up_to_id`` is the newest alert
    the person had on screen. A cron pass can raise a new alert between the page loading
    and the click, and only what was actually seen should count as viewed; ids only grow,
    so anything above it stays unviewed. Already viewed alerts keep their first
    ``viewed_at``.
    """
    alerts = models.Alert.objects.filter(viewed_at__isnull=True)
    if up_to_id is not None:
        alerts = alerts.filter(id__lte=up_to_id)
    return {"viewed_count": alerts.update(viewed_at=timezone.now())}


@router.post("/{int:alert_id}/hide", response=schemas.Alert)
def hide_alert(request, alert_id: int):
    """Move an alert to the hidden log. Hiding counts as viewing it, too.

    A second call is a no-op in the A14 sense: 200, and the stored timestamps stay the
    moments the first call wrote, so the log does not lie about when it was handled.
    """
    alert = get_object_or_404(models.Alert, id=alert_id)
    now = timezone.now()
    changed = []
    if alert.viewed_at is None:
        alert.viewed_at = now
        changed.append("viewed_at")
    if alert.hidden_at is None:
        alert.hidden_at = now
        changed.append("hidden_at")
    if changed:
        alert.save(update_fields=changed)
    return alert
