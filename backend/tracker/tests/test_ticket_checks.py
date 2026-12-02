"""A ticket's requirements and questions, and the sessions asked about them.

The two lists are plain ticket writes. The two runs go through the same on-demand
machinery as the automations, so each test here presses the button through the API and
then does the run in-process, as its detached worker would (``work``); the only fake is
the child-process boundary, which stands in for ``git`` and ``claude``.
"""

import json
import sys

import pytest
from django.core.management import call_command
from django.utils.dateparse import parse_datetime

from tracker import models, schemas
from tracker.tests import fakes
from tracker.tests.conftest import register_session
from tracker.tests.test_automation_schedules import create_ticket

pytestmark = pytest.mark.django_db

HEAD = "9f2c1e7ab04d5c6b8a31f0e2d4c5b6a798e0f1a2"
NEVER_RUN = {"requirements": None, "questions": None}

SSO = "Users can sign in with SSO"
AUDIT = "Every sign-in is written to the audit log"
FAST = "Sign-in answers within 200ms at p95"


# ---- the two lists ----


def add_requirement(client, ticket_id: int, text: str, kind="functional", actor="human"):
    return client.post(
        f"/tickets/{ticket_id}/requirements",
        json={"kind": kind, "text": text, "actor_session_id": actor},
    )


def added_requirement(client, ticket_id: int, text: str, kind="functional") -> dict:
    """Add a requirement, expect it to be taken, and return it as the ticket shows it."""
    response = add_requirement(client, ticket_id, text, kind)
    assert response.status_code == 201, response.content
    return response.json()["requirements"][-1]


def add_question(client, ticket_id: int, text: str, actor="human"):
    return client.post(
        f"/tickets/{ticket_id}/questions", json={"text": text, "actor_session_id": actor}
    )


def added_question(client, ticket_id: int, text: str) -> dict:
    response = add_question(client, ticket_id, text)
    assert response.status_code == 201, response.content
    return response.json()["questions"][-1]


def remove(client, ticket_id: int, what: str, row_id: int, actor="human"):
    return client.delete(
        f"/tickets/{ticket_id}/{what}/{row_id}?actor_session_id={actor}"
    )


def detail(client, ticket_id: int) -> dict:
    return client.get(f"/tickets/{ticket_id}").json()


def test_the_api_names_a_run_for_every_ticket_check():
    """A check added to the enum without its field would be a run the page never shows."""
    assert set(schemas.TicketCheckRuns.model_fields) == set(models.TicketCheck.values)


def test_a_new_ticket_has_no_requirements_no_questions_and_no_runs(client):
    ticket_id = create_ticket(client)

    ticket = detail(client, ticket_id)

    assert ticket["requirements"] == []
    assert ticket["questions"] == []
    assert ticket["check_runs"] == NEVER_RUN


def test_requirements_are_functional_or_non_functional_and_say_who_added_them(client):
    """Listed in the order written, each with its kind and no verdict yet."""
    session_id = "5e1d9c3a-7b24-4f60-a8d1-2c9e6f0b4a73"
    name = register_session(client, session_id=session_id)["name"]
    ticket_id = create_ticket(client)

    first = add_requirement(client, ticket_id, f"  {SSO}  ")
    second = add_requirement(client, ticket_id, FAST, "non_functional", actor=session_id)

    assert first.status_code == 201, first.content
    assert second.status_code == 201, second.content
    assert second.json()["id"] == ticket_id
    listed = second.json()["requirements"]
    assert [(row["kind"], row["text"], row["checks"]) for row in listed] == [
        ("functional", SSO, []),
        ("non_functional", FAST, []),
    ]
    assert [(e["kind"], e["actor"]["name"], e["body"]) for e in second.json()["timeline"]] == [
        ("field_change", "human", f"human added a functional requirement: {SSO}"),
        ("field_change", name, f"{name} added a non-functional requirement: {FAST}"),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "functional", "text": "   ", "actor_session_id": "human"},
        {"kind": "nice_to_have", "text": SSO, "actor_session_id": "human"},
        {"text": SSO, "actor_session_id": "human"},
        {"kind": "functional", "text": SSO},
    ],
)
def test_a_requirement_needs_a_known_kind_some_words_and_an_actor(client, body):
    ticket_id = create_ticket(client)

    response = client.post(f"/tickets/{ticket_id}/requirements", json=body)

    assert response.status_code == 422, response.content
    assert detail(client, ticket_id)["requirements"] == []


def test_adding_to_an_unknown_ticket_is_404_before_an_unknown_actor_is_400(client):
    ticket_id = create_ticket(client)

    assert add_requirement(client, ticket_id + 1, SSO, actor="nobody").status_code == 404
    assert add_question(client, ticket_id + 1, "Why?", actor="nobody").status_code == 404
    for refused in (
        add_requirement(client, ticket_id, SSO, actor="nobody"),
        add_question(client, ticket_id, "Why?", actor="nobody"),
    ):
        assert refused.status_code == 400, refused.content
        assert refused.json() == {"detail": "unknown actor"}
    ticket = detail(client, ticket_id)
    assert ticket["requirements"] == [] and ticket["questions"] == []


def test_removing_a_requirement_takes_it_off_the_ticket_and_quotes_it_on_the_timeline(
    client,
):
    ticket_id = create_ticket(client)
    kept = added_requirement(client, ticket_id, SSO)
    dropped = added_requirement(client, ticket_id, FAST, "non_functional")

    response = remove(client, ticket_id, "requirements", dropped["id"])

    assert response.status_code == 200, response.content
    assert [row["id"] for row in response.json()["requirements"]] == [kept["id"]]
    assert response.json()["timeline"][-1]["body"] == (
        f"human removed a non-functional requirement: {FAST}"
    )


def test_a_requirement_is_only_removed_through_its_own_ticket_and_by_a_known_actor(client):
    ticket_id = create_ticket(client)
    other_id = create_ticket(client, title="Another ticket")
    requirement = added_requirement(client, ticket_id, SSO)

    assert remove(client, other_id, "requirements", requirement["id"]).status_code == 404
    assert remove(client, ticket_id, "requirements", requirement["id"] + 1).status_code == 404
    unknown = remove(client, ticket_id, "requirements", requirement["id"], actor="nobody")
    assert unknown.status_code == 400, unknown.content
    assert client.delete(
        f"/tickets/{ticket_id}/requirements/{requirement['id']}"
    ).status_code == 422
    assert [row["id"] for row in detail(client, ticket_id)["requirements"]] == [
        requirement["id"]
    ]


def test_questions_are_listed_in_the_order_asked_and_can_be_removed(client):
    ticket_id = create_ticket(client)

    why = added_question(client, ticket_id, "  Why is the retry capped at three?  ")
    where = added_question(client, ticket_id, "Where is the token refreshed?")

    assert (why["text"], why["answers"]) == ("Why is the retry capped at three?", [])
    assert add_question(client, ticket_id, "   ").status_code == 422

    removed = remove(client, ticket_id, "questions", why["id"])

    assert removed.status_code == 200, removed.content
    assert [row["id"] for row in removed.json()["questions"]] == [where["id"]]
    assert [entry["body"] for entry in removed.json()["timeline"]] == [
        "human added a question: Why is the retry capped at three?",
        "human added a question: Where is the token refreshed?",
        "human removed a question: Why is the retry capped at three?",
    ]
    other_id = create_ticket(client, title="Another ticket")
    assert remove(client, other_id, "questions", where["id"]).status_code == 404
    assert remove(client, ticket_id, "questions", where["id"], actor="nobody").status_code == 400


# ---- the two runs ----


def ask(client, ticket_id: int, check: str):
    return client.post(f"/tickets/{ticket_id}/checks/{check}/run")


def asked(client, ticket_id: int, check: str) -> dict:
    """Press the button, expect it to start a run, and return that run as the ticket shows it."""
    response = ask(client, ticket_id, check)
    assert response.status_code == 202, response.content
    run = response.json()["check_runs"][check]
    assert run["status"] == "running", run
    return run


def work(client, ticket_id: int, check: str, run: dict) -> dict:
    """Do the run in-process, as its detached worker would, and return how it ended."""
    call_command("run_cron", str(run["id"]))
    ended = detail(client, ticket_id)["check_runs"][check]
    assert ended["id"] == run["id"], ended
    return ended


def ran(client, ticket_id: int, check: str) -> dict:
    return work(client, ticket_id, check, asked(client, ticket_id, check))


def on_commit(fake_processes, sha: str = HEAD) -> None:
    """Make the checkout answer ``git rev-parse HEAD`` with ``sha``."""
    fake_processes.on("git", "rev-parse", "HEAD", stdout=f"{sha}\n")


def judge(fake_processes, *results: dict, summary: str = "Judged.") -> None:
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result({"results": list(results), "summary": summary}),
    )


def answer(fake_processes, *answers: dict, summary: str = "Answered.") -> None:
    fake_processes.on(
        "claude",
        stdout=fakes.claude_result({"answers": list(answers), "summary": summary}),
    )


def session_of(client, ticket_id: int, purpose: str) -> dict:
    """The one session of this purpose the ticket has."""
    [session] = [
        s
        for s in client.get("/sessions").json()
        if s["ticket_id"] == ticket_id and s["purpose"] == purpose
    ]
    return session


def actor_of(session: dict) -> dict:
    return {key: session[key] for key in ("session_id", "name", "directory")}


@pytest.mark.parametrize(
    ("check", "reason"),
    [
        ("requirements", "This ticket has no requirements to check."),
        ("questions", "This ticket has no questions to ask."),
    ],
)
def test_a_check_of_an_empty_list_is_refused_with_the_reason_and_starts_nothing(
    client, cron_settings, fake_processes, check, reason
):
    ticket_id = create_ticket(client)

    refused = ask(client, ticket_id, check)

    assert refused.status_code == 400, refused.content
    assert refused.json() == {"detail": reason}
    assert fake_processes.popen_calls == []
    assert client.get("/crons/runs").json() == []


def test_unknown_ticket_is_404_and_unknown_check_is_422(client, fake_processes):
    ticket_id = create_ticket(client)
    added_requirement(client, ticket_id, SSO)

    assert ask(client, ticket_id + 1, "requirements").status_code == 404
    assert ask(client, ticket_id, "vibes").status_code == 422
    # An automation is not a check: it has its own button and its own endpoint.
    assert ask(client, ticket_id, "ticket_brief").status_code == 422
    assert fake_processes.popen_calls == []


def test_asking_records_an_on_demand_run_for_a_detached_worker_and_asking_again_joins_it(
    client, cron_settings, fake_processes
):
    """Each list has its own run: a check in flight does not hold up the questions."""
    ticket_id = create_ticket(client)
    added_requirement(client, ticket_id, SSO)
    added_question(client, ticket_id, "Where is the token refreshed?")

    run = asked(client, ticket_id, "requirements")

    [worker] = fake_processes.popen_calls
    manage_py = str(cron_settings.BASE_DIR / "manage.py")
    assert worker.argv == [sys.executable, manage_py, "run_cron", str(run["id"])]
    recorded = client.get(f"/crons/runs/{run['id']}").json()
    assert recorded["kind"] == "on_demand"
    assert recorded["ticket_id"] == ticket_id
    assert recorded["automation"] == "requirements"

    again = ask(client, ticket_id, "requirements")
    assert again.status_code == 200, again.content
    assert again.json()["check_runs"]["requirements"]["id"] == run["id"]
    assert len(fake_processes.popen_calls) == 1

    questions = asked(client, ticket_id, "questions")
    assert questions["id"] != run["id"]
    assert len(fake_processes.popen_calls) == 2
    # Neither is an automation run, so the automations' own buttons are untouched.
    assert set(detail(client, ticket_id)["automation_runs"].values()) == {None}


def test_a_requirements_check_records_a_verdict_per_requirement_with_session_commit_and_time(
    client, cron_settings, fake_processes
):
    """One read-only session judges the whole list, in the checkout, at a known commit.

    The prompt names every requirement by id under its kind and the commit the
    verdicts will be recorded against; the run may read and may not write. Each
    verdict lands on its own requirement with the session that reached it, that
    commit, and the moment the session was started.
    """
    ticket_id = create_ticket(client, description="Sign-in is password only today.")
    sso = added_requirement(client, ticket_id, SSO)
    audit = added_requirement(client, ticket_id, AUDIT)
    fast = added_requirement(client, ticket_id, FAST, "non_functional")
    on_commit(fake_processes)
    judge(
        fake_processes,
        {"id": sso["id"], "verdict": "satisfied", "evidence": " auth/sso.py:41 handles it. "},
        {"id": audit["id"], "verdict": "partial", "evidence": "Failures are not logged."},
        {"id": fast["id"], "verdict": "unknown", "evidence": "Needs a load test."},
        summary="1 satisfied, 1 partial, 1 unknown.",
    )

    ended = ran(client, ticket_id, "requirements")

    assert ended["status"] == "finished"
    assert ended["summary"] == "3 requirements"
    assert ended["problems"] == []
    session = session_of(client, ticket_id, "requirements_check")
    assert session["status"] == "finished"
    assert session["result_summary"] == "1 satisfied, 1 partial, 1 unknown."
    assert ended["sessions"] == [actor_of(session)]

    repo_dir = cron_settings.REPO_DIRS["mosaic-avantos/avantos"]
    [git] = fake_processes.calls_to("git")
    assert git.argv == ["git", "rev-parse", "HEAD"]
    assert git.cwd == repo_dir
    [claude] = fake_processes.calls_to("claude")
    assert claude.cwd == repo_dir == session["directory"]
    assert claude.arg_after("--session-id") == session["session_id"]
    assert claude.arg_after("--model") == session["model"] == "opus"
    assert claude.arg_after("--effort") == session["effort"] == "high"
    prompt = claude.arg_after("-p")
    assert f"ticket {ticket_id} — Fix login" in prompt
    assert "Sign-in is password only today." in prompt
    assert f"Checkout: {repo_dir} at commit {HEAD}" in prompt
    functional, non_functional = prompt.split("Non-functional requirements:")
    assert f"Functional requirements:\n[{sso['id']}] {SSO}\n[{audit['id']}] {AUDIT}" in functional
    assert f"[{fast['id']}] {FAST}" in non_functional
    schema = json.loads(claude.arg_after("--json-schema"))
    assert schema["properties"]["results"]["items"]["properties"]["verdict"]["enum"] == [
        "satisfied",
        "partial",
        "not_satisfied",
        "unknown",
    ]
    # Read-only: nothing that writes a file or moves the checkout is allowed, and no
    # permission mode is passed that would accept an edit.
    allowed = claude.values_after("--allowedTools")
    assert {"Read", "Grep", "Glob"} <= set(allowed)
    assert not {"Write", "Edit"} & set(allowed)
    assert {"Write", "Edit", "Bash(git checkout:*)", "Bash(git commit:*)"} <= set(
        claude.values_after("--disallowedTools")
    )
    assert claude.arg_after("--permission-mode") is None

    by_id = {row["id"]: row for row in detail(client, ticket_id)["requirements"]}
    [check] = by_id[sso["id"]]["checks"]
    assert check["verdict"] == "satisfied"
    assert check["evidence"] == "auth/sso.py:41 handles it."
    assert check["commit_sha"] == HEAD
    assert check["session"] == actor_of(session)
    assert parse_datetime(check["checked_at"]) == parse_datetime(session["created_at"])
    assert by_id[audit["id"]]["checks"][0]["verdict"] == "partial"
    assert by_id[fast["id"]]["checks"][0]["verdict"] == "unknown"


def test_a_later_check_is_added_before_the_earlier_one_which_is_kept(
    client, cron_settings, fake_processes
):
    """The first of ``checks`` is where the requirement stands; the rest is its history."""
    ticket_id = create_ticket(client)
    sso = added_requirement(client, ticket_id, SSO)
    on_commit(fake_processes, "1" * 40)
    judge(fake_processes, {"id": sso["id"], "verdict": "not_satisfied", "evidence": "No SSO."})
    first = ran(client, ticket_id, "requirements")

    on_commit(fake_processes, "2" * 40)
    judge(fake_processes, {"id": sso["id"], "verdict": "satisfied", "evidence": "Added."})
    second = ran(client, ticket_id, "requirements")

    assert second["id"] != first["id"]
    [requirement] = detail(client, ticket_id)["requirements"]
    assert [(c["verdict"], c["commit_sha"]) for c in requirement["checks"]] == [
        ("satisfied", "2" * 40),
        ("not_satisfied", "1" * 40),
    ]
    sessions = {check["session"]["session_id"] for check in requirement["checks"]}
    assert len(sessions) == 2

    # Removing the requirement takes its history with it.
    assert remove(client, ticket_id, "requirements", sso["id"]).status_code == 200
    assert models.RequirementCheck.objects.count() == 0


def test_a_requirement_the_session_passed_over_is_reported_and_keeps_no_verdict(
    client, cron_settings, fake_processes
):
    """Ids are handed out and must come back: an invented one is dropped, a missing one said.

    Without the report a skipped requirement would keep its old verdict and read as
    freshly checked.
    """
    ticket_id = create_ticket(client)
    sso = added_requirement(client, ticket_id, SSO)
    audit = added_requirement(client, ticket_id, AUDIT)
    fast = added_requirement(client, ticket_id, FAST, "non_functional")
    judge(
        fake_processes,
        {"id": sso["id"], "verdict": "satisfied", "evidence": "Yes."},
        {"id": audit["id"], "verdict": "probably", "evidence": "Not a verdict."},
        {"id": fast["id"] + 100, "verdict": "satisfied", "evidence": "No such requirement."},
        "not an object",
    )

    ended = ran(client, ticket_id, "requirements")

    assert ended["status"] == "finished"
    assert ended["summary"] == "1 requirement"
    assert ended["problems"] == [
        f"Requirements check for ticket {ticket_id}: 2 of 3 requirements got no verdict."
    ]
    checked = {row["id"]: len(row["checks"]) for row in detail(client, ticket_id)["requirements"]}
    assert checked == {sso["id"]: 1, audit["id"]: 0, fast["id"]: 0}
    assert models.RequirementCheck.objects.count() == 1


def test_a_check_session_that_dies_records_nothing_and_says_why_beside_the_button(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(
        client, linear_url="https://linear.app/avantos/issue/CON-7/flaky"
    )
    models.Ticket.objects.filter(id=ticket_id).update(linear_identifier="CON-7")
    added_requirement(client, ticket_id, SSO)
    fake_processes.on("claude", returncode=1, stderr="credit balance too low")

    ended = ran(client, ticket_id, "requirements")

    assert ended["status"] == "finished"
    assert ended["summary"] == "0 requirements"
    assert ended["problems"] == [
        "Requirements check for CON-7 failed: exited 1: credit balance too low"
    ]
    assert session_of(client, ticket_id, "requirements_check")["status"] == "failed"
    assert detail(client, ticket_id)["requirements"][0]["checks"] == []


def test_a_check_that_cannot_start_for_want_of_a_setting_says_which(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    added_requirement(client, ticket_id, SSO)
    cron_settings.CLAUDE_BIN = ""

    ended = ran(client, ticket_id, "requirements")

    assert ended["summary"] == ""
    assert ended["problems"] == ["Skipped check requirements: set CLAUDE_BIN."]
    assert fake_processes.calls_to("claude") == []


def test_a_check_runs_in_the_tickets_own_checkout_and_tolerates_one_that_is_not_git(
    client, cron_settings, fake_processes, tmp_path
):
    """The ticket's working directory wins over the default; no commit is not an error."""
    worktree = tmp_path / "3_sso"
    worktree.mkdir()
    ticket_id = create_ticket(client)
    models.Ticket.objects.filter(id=ticket_id).update(working_directory=str(worktree))
    sso = added_requirement(client, ticket_id, SSO)
    fake_processes.on(
        "git", "rev-parse", "HEAD", returncode=128, stderr="fatal: not a git repository"
    )
    judge(fake_processes, {"id": sso["id"], "verdict": "satisfied", "evidence": "Yes."})

    ended = ran(client, ticket_id, "requirements")

    assert ended["problems"] == []
    [claude] = fake_processes.calls_to("claude")
    assert claude.cwd == str(worktree)
    assert f"Checkout: {worktree}\n" in claude.arg_after("-p") + "\n"
    [check] = detail(client, ticket_id)["requirements"][0]["checks"]
    assert check["commit_sha"] == ""
    assert check["session"]["directory"] == str(worktree)


def test_asking_the_questions_records_each_answer_with_session_commit_and_time(
    client, cron_settings, fake_processes
):
    """Every question is put to one session; each answer keeps who was asked, when, on what.

    Asked again, the new answer is listed first and the old one stays: an answer is
    about the code at one commit.
    """
    linear_url = "https://linear.app/avantos/issue/CON-42/fix-login"
    ticket_id = create_ticket(
        client, description="Sign-in is password only today.", linear_url=linear_url
    )
    why = added_question(client, ticket_id, "Why is the retry capped at three?")
    where = added_question(client, ticket_id, "Where is the token refreshed?")
    on_commit(fake_processes)
    answer(
        fake_processes,
        {"id": why["id"], "answer": " The vendor rate-limits a fourth call (client.py:88). "},
        {"id": where["id"], "answer": "auth/refresh.py:12."},
    )

    ended = ran(client, ticket_id, "questions")

    assert ended["status"] == "finished"
    assert ended["summary"] == "2 answers"
    assert ended["problems"] == []
    session = session_of(client, ticket_id, "ticket_questions")
    assert ended["sessions"] == [actor_of(session)]
    [claude] = fake_processes.calls_to("claude")
    prompt = claude.arg_after("-p")
    # Only the Linear link: the ticket itself is not restated.
    assert prompt.startswith(f"Linear ticket: {linear_url}\n")
    assert "Sign-in is password only today." not in prompt
    assert "git diff main...HEAD" in prompt
    assert "Do not change anything" in prompt
    assert (
        f"Questions:\n[{why['id']}] Why is the retry capped at three?\n"
        f"[{where['id']}] Where is the token refreshed?"
    ) in prompt
    assert "answers" in json.loads(claude.arg_after("--json-schema"))["properties"]
    assert not {"Write", "Edit"} & set(claude.values_after("--allowedTools"))

    by_id = {row["id"]: row for row in detail(client, ticket_id)["questions"]}
    [first] = by_id[why["id"]]["answers"]
    assert first["answer"] == "The vendor rate-limits a fourth call (client.py:88)."
    assert first["commit_sha"] == HEAD
    assert first["session"] == actor_of(session)
    assert parse_datetime(first["asked_at"]) == parse_datetime(session["created_at"])

    on_commit(fake_processes, "2" * 40)
    answer(fake_processes, {"id": why["id"], "answer": "The cap is now configurable."})
    again = ran(client, ticket_id, "questions")

    # The second run left one question out, and says so beside the button.
    assert again["summary"] == "1 answer"
    assert again["problems"] == [
        f"Questions for ticket {ticket_id}: 1 of 2 questions got no answer."
    ]
    by_id = {row["id"]: row for row in detail(client, ticket_id)["questions"]}
    assert [(a["answer"], a["commit_sha"]) for a in by_id[why["id"]]["answers"]] == [
        ("The cap is now configurable.", "2" * 40),
        ("The vendor rate-limits a fourth call (client.py:88).", HEAD),
    ]
    assert len(by_id[where["id"]]["answers"]) == 1


def test_a_blank_answer_is_not_an_answer_and_a_dead_session_answers_nothing(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    why = added_question(client, ticket_id, "Why is the retry capped at three?")
    answer(fake_processes, {"id": why["id"], "answer": "   "})

    blank = ran(client, ticket_id, "questions")

    assert blank["summary"] == "0 answers"
    assert blank["problems"] == [
        f"Questions for ticket {ticket_id}: 1 of 1 questions got no answer."
    ]

    fake_processes.on("claude", returncode=1, stderr="boom")
    dead = ran(client, ticket_id, "questions")

    assert dead["problems"] == [f"Questions for ticket {ticket_id} failed: exited 1: boom"]
    assert detail(client, ticket_id)["questions"][0]["answers"] == []


# ---- one item at a time ----


def ask_one(client, ticket_id: int, check: str, row_id: int):
    action = "check" if check == "requirements" else "ask"
    return client.post(f"/tickets/{ticket_id}/{check}/{row_id}/{action}")


def row(detail_json: dict, check: str, row_id: int) -> dict:
    [found] = [r for r in detail_json[check] if r["id"] == row_id]
    return found


def test_asking_one_question_asks_only_it_and_shows_the_run_on_that_question(
    client, cron_settings, fake_processes
):
    """A run about one question is its own job: shown on the question, not the button.

    The answer joins that question's history like any other, with the session, commit
    and time, and the other questions are neither asked nor touched.
    """
    ticket_id = create_ticket(client)
    where = added_question(client, ticket_id, "Where is the token refreshed?")
    why = added_question(client, ticket_id, "Why is the retry capped at three?")
    assert where["last_run"] is None

    started = ask_one(client, ticket_id, "questions", why["id"])

    assert started.status_code == 202, started.content
    run = row(started.json(), "questions", why["id"])["last_run"]
    assert run["status"] == "running"
    assert row(started.json(), "questions", where["id"])["last_run"] is None
    assert started.json()["check_runs"] == NEVER_RUN
    recorded = client.get(f"/crons/runs/{run['id']}").json()
    assert (recorded["kind"], recorded["automation"]) == ("on_demand", "questions")

    on_commit(fake_processes)
    answer(fake_processes, {"id": why["id"], "answer": "retry.py:12 caps it."})
    call_command("run_cron", str(run["id"]))

    after = detail(client, ticket_id)
    ended = row(after, "questions", why["id"])["last_run"]
    assert (ended["id"], ended["status"], ended["problems"]) == (run["id"], "finished", [])
    session = session_of(client, ticket_id, "ticket_questions")
    assert ended["sessions"] == [actor_of(session)]
    [given] = row(after, "questions", why["id"])["answers"]
    assert given["answer"] == "retry.py:12 caps it."
    assert given["commit_sha"] == HEAD
    assert given["session"] == actor_of(session)
    assert row(after, "questions", where["id"])["answers"] == []
    prompt = fake_processes.calls_to("claude")[0].arg_after("-p")
    assert f"[{why['id']}] Why is the retry capped at three?" in prompt
    assert "Where is the token refreshed?" not in prompt


def test_checking_one_requirement_records_only_its_verdict(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    sso = added_requirement(client, ticket_id, SSO)
    audit = added_requirement(client, ticket_id, AUDIT)

    started = ask_one(client, ticket_id, "requirements", audit["id"])
    assert started.status_code == 202, started.content
    run = row(started.json(), "requirements", audit["id"])["last_run"]

    on_commit(fake_processes)
    judge(fake_processes, {"id": audit["id"], "verdict": "partial", "evidence": "No failures."})
    call_command("run_cron", str(run["id"]))

    after = detail(client, ticket_id)
    [check] = row(after, "requirements", audit["id"])["checks"]
    assert (check["verdict"], check["commit_sha"]) == ("partial", HEAD)
    assert row(after, "requirements", sso["id"])["checks"] == []
    assert row(after, "requirements", audit["id"])["last_run"]["status"] == "finished"
    prompt = fake_processes.calls_to("claude")[0].arg_after("-p")
    assert AUDIT in prompt and SSO not in prompt


def test_one_item_runs_are_single_flight_per_item_and_apart_from_the_whole_list(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    where = added_question(client, ticket_id, "Where is the token refreshed?")
    why = added_question(client, ticket_id, "Why is the retry capped at three?")

    first = ask_one(client, ticket_id, "questions", where["id"])
    again = ask_one(client, ticket_id, "questions", where["id"])
    other = ask_one(client, ticket_id, "questions", why["id"])
    whole = asked(client, ticket_id, "questions")

    assert (first.status_code, again.status_code, other.status_code) == (202, 200, 202)
    first_run = row(first.json(), "questions", where["id"])["last_run"]
    assert row(again.json(), "questions", where["id"])["last_run"]["id"] == first_run["id"]
    other_run = row(other.json(), "questions", why["id"])["last_run"]
    assert len({first_run["id"], other_run["id"], whole["id"]}) == 3
    assert len(fake_processes.popen_calls) == 3


def test_asking_about_a_row_not_on_the_ticket_is_404_and_starts_nothing(
    client, cron_settings, fake_processes
):
    ticket_id = create_ticket(client)
    other_id = create_ticket(client, title="Another ticket")
    elsewhere = added_question(client, other_id, "Where is the token refreshed?")
    sso = added_requirement(client, other_id, SSO)

    assert ask_one(client, ticket_id, "questions", elsewhere["id"]).status_code == 404
    assert ask_one(client, ticket_id, "requirements", sso["id"]).status_code == 404
    assert ask_one(client, ticket_id + 99, "questions", elsewhere["id"]).status_code == 404
    assert fake_processes.popen_calls == []
