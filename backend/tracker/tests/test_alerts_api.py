import pytest

from tracker import models
from tracker.tests import fakes
from tracker.tests.conftest import run_cron

pytestmark = pytest.mark.django_db


def test_alerts_list_hides_hidden_alerts_and_hide_is_idempotent(
    client, cron_settings, fake_processes, linear_transport
):
    """Hiding an alert moves it from the main list to the hidden log (§4 C5.6).

    A run against the ordinary fixtures leaves several alerts behind: the three PRs in
    ``gh/pr_list.json`` name no ticket in this database, so each raises a
    ``pr_unlinked`` (C3.3), and the Linear pages import tickets that each announce
    themselves (C1.8). Which alerts they are does not matter here. Hiding one takes it
    off ``GET /alerts`` and puts it on ``GET /alerts?hidden=true``; nothing is deleted.
    Hiding also counts as viewing, so the badge drops by one.

    Hiding again is not an error. The frontend may retry, and two tabs may both have
    the row on screen, so a second POST is a no-op in the sense A14 gives the word: 200,
    and the stored ``hidden_at`` is the one the first POST wrote, not a fresh one.

    ``GET /alerts/summary`` is registered before ``/alerts/{id}`` (A14), or ``summary``
    would be parsed as an id. A hide aimed at an alert that does not exist is a 404.
    """
    linear_transport.serve("linear/assigned_page1.json", "linear/assigned_page2.json")
    fake_processes.on("claude", stdout=fakes.claude_result(result="brief skipped"))
    fake_processes.on_fixture("gh", "pr", "list", name="gh/pr_list.json")

    run_cron(client)

    listed = client.get("/alerts")
    assert listed.status_code == 200, listed.content
    alerts = listed.json()
    assert len(alerts) >= 2, alerts
    assert all(a["hidden_at"] is None and a["viewed_at"] is None for a in alerts), alerts
    assert client.get("/alerts?hidden=true").json() == []

    summary = client.get("/alerts/summary")
    assert summary.status_code == 200, summary.content
    assert summary.json()["unviewed_count"] == len(alerts), summary.json()

    target = alerts[0]

    hidden = client.post(f"/alerts/{target['id']}/hide")
    assert hidden.status_code == 200, hidden.content
    stored = hidden.json()
    assert stored["hidden_at"] is not None, stored
    assert stored["viewed_at"] is not None, stored

    remaining = client.get("/alerts").json()
    assert [alert["id"] for alert in remaining] == [
        alert["id"] for alert in alerts if alert["id"] != target["id"]
    ], remaining
    assert client.get("/alerts/summary").json()["unviewed_count"] == len(alerts) - 1

    log = client.get("/alerts?hidden=true")
    assert log.status_code == 200, log.content
    assert [alert["id"] for alert in log.json()] == [target["id"]], log.json()

    again = client.post(f"/alerts/{target['id']}/hide")
    assert again.status_code == 200, again.content
    assert again.json()["hidden_at"] == stored["hidden_at"], again.json()
    assert again.json()["viewed_at"] == stored["viewed_at"], again.json()
    assert client.get("/alerts/summary").json()["unviewed_count"] == len(alerts) - 1

    unknown = client.post("/alerts/9999/hide")
    assert unknown.status_code == 404, unknown.content


def test_view_all_marks_alerts_viewed_up_to_the_newest_one_seen_and_keeps_them_listed(client):
    """The "Mark all viewed" button clears the badge but leaves the alerts on the page.

    ``up_to_id`` is the newest alert the page showed: one raised after the page loaded
    (a higher id) stays unviewed, because nobody has seen it yet. An alert that was
    already viewed keeps its original ``viewed_at`` and is not counted again. Without
    ``up_to_id`` every unviewed alert is marked.
    """
    already = client.post(
        f"/alerts/{models.Alert.objects.create(kind='cron_error', message='old').id}/hide"
    ).json()
    seen = [
        models.Alert.objects.create(kind="new_ticket", message=f"seen {i}") for i in range(2)
    ]
    unseen = models.Alert.objects.create(kind="new_ticket", message="raised after load")

    viewed = client.post(f"/alerts/view-all?up_to_id={seen[-1].id}")
    assert viewed.status_code == 200, viewed.content
    assert viewed.json() == {"viewed_count": 2}

    listed = {alert["id"]: alert for alert in client.get("/alerts").json()}
    # Nothing left the list: viewing is not hiding.
    assert set(listed) == {seen[0].id, seen[1].id, unseen.id}
    assert listed[seen[0].id]["viewed_at"] is not None
    assert listed[unseen.id]["viewed_at"] is None
    assert client.get("/alerts/summary").json()["unviewed_count"] == 1
    log = client.get("/alerts?hidden=true").json()
    assert [alert["viewed_at"] for alert in log] == [already["viewed_at"]]

    rest = client.post("/alerts/view-all")
    assert rest.status_code == 200, rest.content
    assert rest.json() == {"viewed_count": 1}
    assert client.get("/alerts/summary").json()["unviewed_count"] == 0
    assert len(client.get("/alerts").json()) == 3
