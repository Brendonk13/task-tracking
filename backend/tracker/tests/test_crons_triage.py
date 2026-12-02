"""PR comment triage on a ticket's schedule: what a due schedule does, and what it leaves.

Every test here hangs the captured PR 10172 on a hand-raised CON-2386 ticket, turns the
ticket's triage schedule on at 4:57 PM Eastern (``NOW``), and lets the tick at 5:00 PM
(``FIRST_SLOT``) do the work, exactly as the system cron line and its detached worker
would. What a triage session concludes — tasks behind a gate, the block, the flag, the
alert — is the same whichever way the session was started; the on-demand button is
covered in ``test_automations_on_demand``.
"""

import json
import re
from pathlib import Path

import pytest

from tracker.tests import fakes
from tracker.tests.fakes import fixture_json
from tracker.tests.test_automation_schedules import (
    FIRST_SLOT,
    SECOND_SLOT,
    next_run_at,
    raise_ticket_for,
    run_due,
    scheduled,
    switched_on,
    tick,
)
from tracker.tests.test_crons_prs import (
    import_pull_requests,
    number_for,
    serve_feed,
    serve_view,
    views_of,
)

pytestmark = pytest.mark.django_db

PR_REPO = "mosaic-avantos/avantos"
TRIAGED_IDENTIFIER = "CON-2386"
TRIAGE_SKILL = "/github-pr-comment-triage"
REVIEW_COMMENTS = "gh/review_comments.json"


def serve_pending_review(fake_processes, number: int) -> None:
    """One PR with review comments nobody answered; every other feed is silent."""

    serve_feed(fake_processes, "", "[]")
    serve_feed(fake_processes, f"/pulls/{number}/comments", fakes.fixture_text(REVIEW_COMMENTS))


def triage_calls(fake_processes) -> list[fakes.Call]:
    return [
        call
        for call in fake_processes.calls_to("claude")
        if TRIAGE_SKILL in (call.arg_after("-p") or "")
    ]


def triaged_number() -> int:

    return number_for(TRIAGED_IDENTIFIER)


def ticket_with_triage_on(client, cron_settings, fake_processes, feed: str | None = None):
    """A ticket for CON-2386 with PR 10172 imported and linked, and its triage turned on.

    The import reads silent feeds, so nothing is stored yet: the comments arrive when the
    schedule fires and re-reads the PR, which is what a schedule has to do now that an
    import only happens when a person asks for one. From then on PR 10172's inline feed
    holds ``feed`` (the real capture by default) and every other feed stays silent.

    Returns the ticket id and the PR as ``GET /pull-requests`` lists it.
    """

    number = triaged_number()
    ticket_id = raise_ticket_for(client, TRIAGED_IDENTIFIER)
    serve_feed(fake_processes, "", "[]")
    pull_request = import_pull_requests(client, cron_settings, fake_processes)[number]
    assert pull_request["ticket_id"] == ticket_id, pull_request
    serve_feed(
        fake_processes,
        f"/pulls/{number}/comments",
        fakes.fixture_text(REVIEW_COMMENTS) if feed is None else feed,
    )
    switched_on(client, ticket_id, "pr_triage")
    return ticket_id, pull_request


def analysis_for(number: int, name: str = "claude/triage_ok.json") -> dict:
    analysis = fixture_json(name)["structured_output"]
    analysis["pr"] = {**analysis["pr"], "number": number}
    return analysis


def asked_path(call: fakes.Call, cron_settings) -> Path:
    """The analysis file the prompt told the run to write, read back out of the prompt."""
    triage_dir = str(Path(cron_settings.CRON_WORK_DIR) / "triage")
    prompt = call.arg_after("-p") or ""
    wanted = [
        word.strip("'\"`,.;:()")
        for word in re.split(r"\s+", prompt)
        if word.strip("'\"`,.;:()").startswith(triage_dir + "/")
    ]
    assert wanted, (triage_dir, prompt)
    return Path(wanted[0])


def answer_triage(fake_processes, cron_settings, analysis: dict, **reply) -> None:
    """Make every triage ``claude`` do what the skill does on the success path.

    It writes the analysis to the path the prompt named and returns the same object as
    its structured output (§5), so no test here depends on which of the two is read.
    """

    def write(call: fakes.Call) -> None:
        path = asked_path(call, cron_settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(analysis))

    fake_processes.replies.append(
        fakes.Reply(
            match=lambda argv: argv[0].endswith("claude")
            and any(TRIAGE_SKILL in arg for arg in argv),
            stdout=fakes.claude_result(analysis),
            side_effect=write,
            **reply,
        )
    )


def gates(tasks: list[dict], number: int) -> list[dict]:
    title = f"Human review of PR comment triage for PR #{number}"
    return [task for task in tasks if task["title"] == title]


def tasks_of(client, ticket_id: int) -> list[dict]:
    response = client.get(f"/tickets/{ticket_id}/tasks")
    assert response.status_code == 200, response.content
    return response.json()


LISTED_COMMENT = re.compile(r"^- \w+ (\d+) by ", re.MULTILINE)


def prompt_lists(prompt: str) -> tuple[list[int], list[int]]:
    """The comment ids a triage prompt asks to be judged, and the ids it says are done.

    The prompt names the new comments first, under "Judge ONLY", and then — only when
    an earlier triage judged some — the old ones, after "Do NOT include them as items".
    """
    to_judge, _, judged = prompt.partition("Do NOT include them as items")
    return (
        [int(found) for found in LISTED_COMMENT.findall(to_judge)],
        [int(found) for found in LISTED_COMMENT.findall(judged)],
    )


def waiting_comment_ids(user: str) -> list[int]:
    """The captured comments still waiting on ``user``: not theirs, and not answered."""
    comments = fixture_json(REVIEW_COMMENTS)
    answered = {comment.get("in_reply_to_id") for comment in comments}
    return [
        comment["id"]
        for comment in comments
        if comment["user"]["login"] != user and comment["id"] not in answered
    ]


def test_a_due_schedule_with_a_comment_waiting_starts_one_session_linked_to_the_ticket(
    client, cron_settings, fake_processes
):
    """A PR somebody is waiting on gets a triage session, and the row comes first (§4 C4.2).

    The review-comment capture is a real conversation: ``garciavalter`` wrote three
    inline comments and only one has an answer — a later ``Brendonk13`` comment pointing
    back at it through ``in_reply_to_id``. Two are therefore still waiting on the author,
    which is the whole trigger for triage.

    What that spawns is a managed session, and as with briefs the row exists before the
    process it describes, so the sessions page never shows a ``claude`` running with
    nothing to explain it. The fake ``claude`` is asked what ``GET /sessions`` could see
    at the moment it was started, and every assertion about the session is made against
    that snapshot: already ``pr_triage``, already ``running``, already in the checkout
    configured for the PR's repo (a triage reads the diff, so the wrong directory reads
    the wrong code), and already linked to the ticket the tasks will land on.

    The run then gives the schedule its turn: it waits for its next slot, 5:10 PM, and
    the run's summary — the line the run history shows — says one triage was done.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    assert waiting_comment_ids(cron_settings.GITHUB_USER), "nothing in the capture is waiting"

    listed_when_started: dict[str, list[dict]] = {}

    def snapshot(call: fakes.Call) -> None:
        listed_when_started[call.arg_after("--session-id")] = client.get("/sessions").json()

    answer_triage(fake_processes, cron_settings, analysis_for(number))
    write = fake_processes.replies[-1].side_effect
    fake_processes.replies[-1].side_effect = lambda call: (snapshot(call), write(call))

    response = tick(client, FIRST_SLOT)

    assert response.status_code == 202, response.content
    run = client.get(f"/crons/runs/{response.json()['id']}").json()
    assert run["kind"] == "scheduled", run
    assert run["status"] == "finished", run
    assert run["summary"] == "1 triage", run

    [call] = triage_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    [session] = [s for s in listed_when_started[session_id] if s["session_id"] == session_id]
    assert session["purpose"] == "pr_triage"
    assert session["status"] == "running"
    assert session["model"] == "opus"
    assert session["effort"] == "high"
    assert session["directory"] == cron_settings.REPO_DIRS[PR_REPO]
    assert session["ticket_id"] == ticket_id
    assert call.cwd == cron_settings.REPO_DIRS[PR_REPO]

    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def test_a_pr_whose_comments_are_all_answered_starts_no_session_but_the_schedule_advances(
    client, cron_settings, fake_processes
):
    """An answered review thread is not work owed to anyone, so it starts nothing (§4 C4.1).

    "Pending" is not "exists": a comment is pending while it is still waiting on the
    user. The user's own comments are not waiting, and neither are the ones he has
    replied to — GitHub records the reply as a separate comment pointing back through
    ``in_reply_to_id``, and nothing about answering deletes what the reviewer wrote. A
    rule that only counted other people's comments would start a session every time the
    schedule fired, for as long as the PR is open.

    The feed is the capture cut down to the one exchange that did get an answer. The
    negative is only worth something if the comments really reached the run, so the
    stored ``comment_count`` is checked first. "Nothing new was said" is an answer, so
    the schedule still has its turn and waits for 5:10 PM.
    """

    captured = fixture_json(REVIEW_COMMENTS)
    by_id = {comment["id"]: comment for comment in captured}
    [reply] = [
        comment
        for comment in captured
        if comment.get("in_reply_to_id") and comment["user"]["login"] == cron_settings.GITHUB_USER
    ]
    settled = [by_id[reply["in_reply_to_id"]], reply]
    ticket_id, pull_request = ticket_with_triage_on(
        client, cron_settings, fake_processes, feed=json.dumps(settled)
    )
    answer_triage(fake_processes, cron_settings, analysis_for(pull_request["number"]))

    response = tick(client, FIRST_SLOT)

    assert response.status_code == 202, response.content
    detail = client.get(f"/pull-requests/{pull_request['id']}").json()
    assert detail["comment_count"] == len(settled), detail
    assert triage_calls(fake_processes) == [], fake_processes.argvs_to("claude")
    assert client.get(f"/crons/runs/{response.json()['id']}").json()["summary"] == "0 triages"
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def test_triage_prompt_names_the_pr_the_comments_to_judge_and_an_analysis_path_under_cron_work_dir(
    client, cron_settings, fake_processes
):
    """The argv the real ``claude`` would have seen for a triage run (§4 C4.3, §5).

    The prompt names the skill with the arguments the skill itself takes — ``--pr``,
    ``--repo``, ``--user`` — because the skill reads the PR from GitHub, and a triage
    aimed at the wrong number or login judges somebody else's comments. It then lists
    exactly the comments waiting on the user, under "Judge ONLY": left to itself the
    skill judges everything the user has not answered on GitHub, which is not the same
    set once a triage has run. On a PR nobody triaged before there is no list of
    already-judged comments at all.

    The analysis has to land somewhere the run can read it back: a concrete file under
    ``CRON_WORK_DIR/triage/``, a directory granted with ``--add-dir``. The schema makes
    the reply a list of judgements carrying what C4.5 turns into task text, and permits
    a ``suggested_comment`` without demanding one — a comment answered in code has no
    reply to draft, and requiring one would invite an invented answer.
    """

    number = triaged_number()
    ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(number))

    tick(client, FIRST_SLOT)

    [call] = triage_calls(fake_processes)
    prompt = call.arg_after("-p") or ""
    assert prompt.startswith(
        f"{TRIAGE_SKILL} --pr {number} --repo {PR_REPO} --user {cron_settings.GITHUB_USER}"
    ), prompt
    assert "Judge ONLY these comments" in prompt, prompt
    to_judge, judged = prompt_lists(prompt)
    assert sorted(to_judge) == sorted(waiting_comment_ids(cron_settings.GITHUB_USER)), prompt
    assert judged == [], prompt
    assert "Do NOT include them as items" not in prompt, prompt

    triage_dir = Path(cron_settings.CRON_WORK_DIR) / "triage"
    assert asked_path(call, cron_settings).parent == triage_dir
    assert str(triage_dir) in call.values_after("--add-dir"), call.argv

    schema = json.loads(call.arg_after("--json-schema") or "")
    item = schema["properties"]["items"]["items"]
    assert {"verdict", "needs_code_change", "plan", "confidence"} <= set(item["required"]), item
    assert "suggested_comment" in item["properties"], item
    assert "suggested_comment" not in item["required"], item


def test_triage_session_cannot_post_edit_or_change_git_state(
    client, cron_settings, fake_processes
):
    """A triage reads the PR and writes one JSON file; it can do nothing else (§4 C4.4, §6).

    The session runs unattended with ``--permission-prompts none``, pointed at a real
    checkout and told to judge what reviewers said. Posting a reply is the most natural
    next step it could take, and a reply posted by a machine in the user's name cannot
    be recalled, so ``gh pr comment``/``review`` are denied and with them the ways ``gh
    api`` stops being a read. ``Edit``, ``git commit``, ``git push`` and ``git checkout``
    are denied so it can neither change the code it reads nor move the branch a person
    is standing on. What remains has to be enough to do the job: reading the PR, its
    diff and its feeds, and ``git fetch``/``git show`` for a checkout parked elsewhere.
    Tools are a fence, not an instruction, so the system prompt says in words that this
    session never posts.
    """

    ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(triaged_number()))

    tick(client, FIRST_SLOT)

    [call] = triage_calls(fake_processes)
    disallowed = call.values_after("--disallowedTools")
    for forbidden in (
        "Edit",
        "Bash(gh pr comment:*)",
        "Bash(gh pr review:*)",
        "Bash(gh api -X:*)",
        "Bash(gh api --method:*)",
        "Bash(gh api graphql:*)",
        "Bash(git commit:*)",
        "Bash(git push:*)",
        "Bash(git checkout:*)",
    ):
        assert forbidden in disallowed, (forbidden, call.argv)
    allowed = call.values_after("--allowedTools")
    for needed in (
        "Bash(gh pr view:*)",
        "Bash(gh pr diff:*)",
        "Bash(gh api:*)",
        "Bash(git fetch:*)",
        "Bash(git show:*)",
    ):
        assert needed in allowed, (needed, call.argv)

    system_prompt = (call.arg_after("--append-system-prompt") or "").lower()
    about_posting = [s for s in re.split(r"[.\n]", system_prompt) if "post" in s]
    assert about_posting, system_prompt
    assert any("never" in s or "not" in s for s in about_posting), about_posting


def test_code_change_items_become_tasks_blocked_by_a_human_review_gate_task(
    client, cron_settings, fake_processes
):
    """A triage's judgements land as tasks nobody may start before a human agrees (§4 C4.5).

    The analysis is an opinion written unattended, so the first task is the gate —
    depending on nothing, which makes it the one piece of work a person can start — and
    every task derived from the analysis depends on it; marking the gate done is the
    single act that releases the batch. Only ``needs_code_change`` items become tasks of
    their own: the bot summary judged invalid has nothing to build. Each description
    carries what a person needs to decide at the gate: the reviewer's words, the verdict
    and its confidence, every step of the plan and the link back to the comment. Every
    task is written as the triage session, so its history points at the transcript that
    produced it.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    analysis = analysis_for(number)
    code_change_items = [item for item in analysis["items"] if item["needs_code_change"]]
    assert len(code_change_items) == 2, analysis["items"]
    assert len(code_change_items) < len(analysis["items"]), "no reply-only item to ignore"
    answer_triage(fake_processes, cron_settings, analysis)

    tick(client, FIRST_SLOT)

    [call] = triage_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    tasks = tasks_of(client, ticket_id)
    gate = tasks[0]
    assert gate["title"] == f"Human review of PR comment triage for PR #{number}"
    assert gate["depends_on"] == []

    own_tasks = [task for task in tasks[1:] if not task["title"].startswith("Post replies")]
    for item in code_change_items:
        [task] = [task for task in own_tasks if item["url"] in (task["description"] or "")]
        description = task["description"]
        assert item["comment"] in description, description
        assert item["verdict"] in description, description
        assert str(item["confidence"]) in description, description
        for line in item["plan"]:
            assert line in description, (line, description)
        assert task["blocked_by"] == [gate["id"]], task
    for task in tasks:
        assert len(task["title"]) <= 500, task["title"]

    name = next(s["name"] for s in client.get("/sessions").json() if s["session_id"] == session_id)
    history = client.get(f"/tasks/{own_tasks[0]['id']}").json()["history"]
    assert history, own_tasks[0]
    assert {entry["actor"]["session_id"] for entry in history} == {session_id}
    assert {entry["actor"]["name"] for entry in history} == {name}


def test_all_suggested_replies_are_collected_into_one_task_blocked_by_the_gate(
    client, cron_settings, fake_processes
):
    """Drafted replies never go out on their own; they queue up behind the gate (§4 C4.6, §6).

    The session may not post, so every reply it drafts comes back as text somebody still
    has to send, and that text already reads as the user's own answer. So the drafts
    land in one task — one sitting at the PR, not a task per paragraph — that depends on
    the same gate. The count in its title is of the drafts it carries, not of the items
    judged, and each draft sits under the URL of the comment it answers, because a reply
    has to be posted in the right thread.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    analysis = analysis_for(number)
    reply_items = [item for item in analysis["items"] if item.get("suggested_comment")]
    assert len(reply_items) == 2, analysis["items"]
    assert len(reply_items) < len(analysis["items"]), "no draft-free item to leave out"
    answer_triage(fake_processes, cron_settings, analysis)

    tick(client, FIRST_SLOT)

    tasks = tasks_of(client, ticket_id)
    [gate] = gates(tasks, number)
    [replies] = [
        task for task in tasks if task["title"] == f"Post replies to {len(reply_items)} PR comments"
    ]
    for item in reply_items:
        assert item["suggested_comment"] in replies["description"], item["id"]
        assert item["url"] in replies["description"], item["id"]
    assert replies["blocked_by"] == [gate["id"]], replies


def test_triaged_ticket_is_blocked_flagged_and_alerted(client, cron_settings, fake_processes):
    """A triage does not finish the work; it hands the ticket to a person (§4 C4.7).

    Every task it made is behind the gate and every reply it drafted is unsent, so a
    ticket left as it was would look like ordinary work and be stalled. It is blocked
    and flagged — the two signals this app has for "a person is needed here" — with a
    reason naming the PR, both written as the triage session so the timeline points at
    the transcript that decided it. The ``pr_triaged`` alert is the signal that finds
    somebody not already on the ticket, so it links the ticket, the PR and the session
    (with the directory its resume button needs). The PR remembers which session
    triaged it, so the PR row leads back to the run too.
    """

    number = triaged_number()
    ticket_id, pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(number))

    tick(client, FIRST_SLOT)

    [call] = triage_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    session_name = next(
        s["name"] for s in client.get("/sessions").json() if s["session_id"] == session_id
    )
    ticket = client.get(f"/tickets/{ticket_id}").json()
    assert ticket["status"] == "blocked", ticket["status"]
    [blocked] = [
        entry
        for entry in ticket["timeline"]
        if entry["kind"] == "status_change" and entry["to_status"] == "blocked"
    ]
    assert blocked["actor"]["session_id"] == session_id, blocked
    assert blocked["actor"]["name"] == session_name, blocked
    assert f"#{number}" in (blocked["reason"] or ""), blocked
    assert ticket["needs_human_eyes"] is True, ticket
    [flagged] = [entry for entry in ticket["timeline"] if entry["kind"] == "flag_change"]
    assert flagged["actor"]["session_id"] == session_id, flagged

    [alert] = [alert for alert in client.get("/alerts").json() if alert["kind"] == "pr_triaged"]
    assert alert["ticket"]["id"] == ticket_id, alert
    assert alert["pull_request"]["number"] == number, alert
    assert alert["session"]["session_id"] == session_id, alert
    assert alert["session"]["name"] == session_name, alert
    assert alert["session"]["directory"] == cron_settings.REPO_DIRS[PR_REPO], alert

    last = client.get(f"/pull-requests/{pull_request['id']}").json()["last_triage_session"]
    assert last["session_id"] == session_id and last["name"] == session_name, last


def test_a_second_slot_over_the_same_comments_starts_no_second_session(
    client, cron_settings, fake_processes
):
    """The schedule fires every ten minutes over a conversation that has not moved.

    Nothing about triaging a comment deletes it from GitHub, so the feed the 5:10 run
    reads is the feed the 5:00 run read. Being triaged is recorded on the comment
    (``triaged_by``/``triaged_at``) and takes it out of the pending set, so the second
    slot asks GitHub, finds nobody waiting and starts nothing: no second ``claude``, no
    second gate, no copy of every task — and none of the next run's allowance spent on
    judgements already made. It still had its turn, so it waits for 5:20.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(number))
    tick(client, FIRST_SLOT)
    assert len(triage_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    after_first = tasks_of(client, ticket_id)

    second = tick(client, SECOND_SLOT)

    assert second.status_code == 202, second.content
    assert len(views_of(fake_processes, number)) == 2, "the second slot did not look again"
    assert len(triage_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    assert tasks_of(client, ticket_id) == after_first
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:20:00+00:00"


def test_a_new_comment_after_a_triage_is_judged_alone_with_the_old_ones_named_as_done(
    client, cron_settings, fake_processes
):
    """A reviewer who adds one comment has asked one new question (§4 C4.8).

    Triage is recorded per comment rather than per PR, so one new comment is enough to
    start a second session at the next slot, with a gate of its own — the first may
    already have been reviewed and closed, and hanging new judgements off it would let
    them through unread. The new session's prompt names the new comment under "Judge
    ONLY" and the two the first triage judged in the already-judged list, which is what
    keeps it from writing every old task up a second time; the comment the user had
    answered was never judged and is in neither list. The block is not repeated: the
    ticket is still blocked, and a ``blocked`` to ``blocked`` entry would be a timeline
    event in which nothing happened.
    """

    number = triaged_number()
    captured = fixture_json(REVIEW_COMMENTS)
    first_waiting = waiting_comment_ids(cron_settings.GITHUB_USER)
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(number))
    tick(client, FIRST_SLOT)

    template = next(comment for comment in captured if comment["id"] == first_waiting[0])
    fresh = {
        **template,
        "id": max(comment["id"] for comment in captured) + 1,
        "body": "one more thing: this branch is unreachable when the node type is empty.",
    }
    serve_feed(fake_processes, f"/pulls/{number}/comments", json.dumps([*captured, fresh]))

    tick(client, SECOND_SLOT)

    first, second = triage_calls(fake_processes)
    assert first.arg_after("--session-id") != second.arg_after("--session-id")
    to_judge, judged = prompt_lists(second.arg_after("-p") or "")
    assert to_judge == [fresh["id"]], second.arg_after("-p")
    assert sorted(judged) == sorted(first_waiting), second.arg_after("-p")

    assert len(gates(tasks_of(client, ticket_id), number)) == 2
    ticket = client.get(f"/tickets/{ticket_id}").json()
    assert ticket["status"] == "blocked", ticket["status"]
    assert len([e for e in ticket["timeline"] if e["kind"] == "status_change"]) == 1


def test_empty_analysis_marks_comments_triaged_without_blocking_the_ticket(
    client, cron_settings, fake_processes
):
    """A triage that finds nothing owes the ticket nothing (§4 C4.9).

    "Nothing here needs attention" is one of the session's ordinary answers — the
    ``triage_empty.json`` capture is a real run that reached it. Blocking, flagging and
    alerting all say "a person is needed here", and firing them on an empty analysis
    every ten minutes over a quiet PR would teach the reader to ignore all three. So the
    ticket keeps its status and flag, and gains no tasks and no timeline entry.

    The comments are still judged: a comment the triage read and dismissed has had its
    turn, so the next slot over the same feed starts nothing.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    analysis = analysis_for(number, "claude/triage_empty.json")
    assert analysis["items"] == [], analysis
    answer_triage(fake_processes, cron_settings, analysis)
    before = client.get(f"/tickets/{ticket_id}").json()

    tick(client, FIRST_SLOT)

    assert len(triage_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")
    assert tasks_of(client, ticket_id) == []
    ticket = client.get(f"/tickets/{ticket_id}").json()
    assert ticket["status"] == before["status"] and ticket["status"] != "blocked"
    assert ticket["needs_human_eyes"] is False
    assert ticket["timeline"] == before["timeline"]
    assert [a for a in client.get("/alerts").json() if a["kind"] == "pr_triaged"] == []

    tick(client, SECOND_SLOT)

    assert len(triage_calls(fake_processes)) == 1, fake_processes.argvs_to("claude")


def test_failed_triage_leaves_comments_pending_and_the_next_slot_retries(
    client, cron_settings, fake_processes
):
    """A triage that dies decides nothing, and the work stays owed (§4 C4.10).

    A non-zero exit carries no judgement, so nothing may be inferred from it: no tasks,
    no block, no flag, no ``pr_triaged``. The failure itself is reported — one
    ``cron_error`` carrying the session, so the reader can resume the transcript. The
    comments are not marked, since only a session that judged them may say so, and the
    next slot owes them a fresh ``claude`` with its own session id. The ticket was
    looked at, so the schedule had its turn: the retry is at 5:10, not every minute in
    between.
    """

    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    fake_processes.replies.append(
        fakes.Reply(
            match=lambda argv: argv[0].endswith("claude")
            and any(TRIAGE_SKILL in arg for arg in argv),
            returncode=1,
            stderr="Credit balance is too low to continue.",
        )
    )
    before = client.get(f"/tickets/{ticket_id}").json()

    first = tick(client, FIRST_SLOT)

    assert client.get(f"/crons/runs/{first.json()['id']}").json()["status"] == "finished"
    [call] = triage_calls(fake_processes)
    session_id = call.arg_after("--session-id")
    assert tasks_of(client, ticket_id) == []
    ticket = client.get(f"/tickets/{ticket_id}").json()
    assert (ticket["status"], ticket["needs_human_eyes"]) == (before["status"], False)
    assert ticket["timeline"] == before["timeline"]
    alerts = client.get("/alerts").json()
    assert [a for a in alerts if a["kind"] == "pr_triaged"] == []
    [failure] = [
        a for a in alerts if (a["session"] or {}).get("session_id") == session_id
    ]
    assert failure["kind"] == "cron_error", failure
    assert "Credit balance is too low" in failure["message"], failure

    assert tick(client, "2026-12-01 22:01:03").status_code == 204

    tick(client, SECOND_SLOT)

    retried = triage_calls(fake_processes)
    assert len(retried) == 2, fake_processes.argvs_to("claude")
    assert retried[1].arg_after("--session-id") != session_id


def test_a_pr_github_now_says_is_merged_is_skipped_and_its_row_updated(
    client, cron_settings, fake_processes
):
    """GitHub is asked first, and a PR that has shipped is not triaged.

    Imports only happen when a person presses the button, so the stored row can be days
    old; the schedule asks ``gh pr view`` before anything else and writes the answer onto
    the row. A merged PR's conversation is over, and a triage would make work on code
    that has already shipped — so its feeds are not even read, no session starts, the PR
    row reads ``merged`` from then on, and the schedule still had its turn.
    """

    number = triaged_number()
    ticket_id, pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    serve_view(fake_processes, number, state="MERGED")
    answer_triage(fake_processes, cron_settings, analysis_for(number))
    before = len(fake_processes.calls)

    tick(client, FIRST_SLOT)

    assert triage_calls(fake_processes) == []
    feed_reads = [
        call
        for call in fake_processes.calls[before:]
        if call.program == "gh" and "api" in call.argv and any(f"/{number}/" in a for a in call.argv)
    ]
    assert feed_reads == [], feed_reads
    assert client.get(f"/pull-requests/{pull_request['id']}").json()["state"] == "merged"
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def test_a_pr_github_cannot_describe_is_alerted_and_the_schedule_still_advances(
    client, cron_settings, fake_processes
):
    """One PR ``gh`` cannot answer about says why, and costs the schedule only its turn.

    A person turned the schedule on, so a PR passed over in silence would leave them
    waiting on a triage that can never come; the alert quotes ``gh`` and links the PR
    and the ticket. Left due, the same failure would repeat every minute, so the
    schedule waits for its next slot like any other.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    fake_processes.on("gh", "pr", "view", str(number), returncode=1, stderr="HTTP 502")

    tick(client, FIRST_SLOT)

    assert triage_calls(fake_processes) == []
    [alert] = [
        a for a in client.get("/alerts").json() if a["kind"] == "cron_error" and a["pull_request"]
    ]
    assert alert["message"] == f"Could not triage PR #{number}: gh exited 1: HTTP 502", alert
    assert alert["ticket"]["id"] == ticket_id and alert["pull_request"]["number"] == number
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def test_a_ticket_whose_schedule_is_off_is_never_looked_at(
    client, cron_settings, fake_processes
):
    """Off means the clock passes the ticket over entirely; on again picks it up.

    The ticket's PR has comments waiting, but nobody turned its triage on (or it was
    turned off again), so the tick has nothing due and answers 204, and a scheduled run
    forced by hand neither asks GitHub about the PR nor starts a session. Nothing is
    dropped: turned back on, the next slot triages it.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    scheduled(client, ticket_id, pr_triage={"enabled": False})
    answer_triage(fake_processes, cron_settings, analysis_for(number))

    assert tick(client, "2026-12-01 22:00:03").status_code == 204
    run_due(client, "2026-12-01 22:00:30")

    assert views_of(fake_processes, number) == []
    assert triage_calls(fake_processes) == []

    switched_on(client, ticket_id, "pr_triage", at="2026-12-01 22:05:00")
    tick(client, SECOND_SLOT)

    assert len(triage_calls(fake_processes)) == 1


def test_a_ticket_a_person_is_triaging_by_hand_is_passed_over_but_given_its_turn(
    client, cron_settings, fake_processes
):
    """The clock gives way to a button somebody pressed and is waiting on.

    A triage run on demand is in flight for this ticket when its slot comes. Two
    sessions over the same comments would write every task twice, so the scheduled run
    does not ask GitHub about the PR or start anything for it — and the schedule still
    moves to its next slot, or it would be due, and skipped, every minute until the
    button's run ends.
    """

    number = triaged_number()
    ticket_id, _pull_request = ticket_with_triage_on(client, cron_settings, fake_processes)
    answer_triage(fake_processes, cron_settings, analysis_for(number))
    pressed = client.post(f"/tickets/{ticket_id}/automations/pr_triage/run")
    assert pressed.status_code == 202, pressed.content

    response = tick(client, FIRST_SLOT)

    assert response.status_code == 202, response.content
    assert views_of(fake_processes, number) == []
    assert triage_calls(fake_processes) == []
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"


def feed_for(number: int, offset: int) -> str:
    """The captured conversation, re-keyed so it belongs to this PR alone.

    Comment identity is ``(kind, github_id)`` within a PR, but the ids are re-keyed so
    no two PRs in one test carry the same comment URLs.
    """
    comments = []
    for comment in fixture_json(REVIEW_COMMENTS):
        moved = {**comment, "id": comment["id"] + offset}
        if comment.get("in_reply_to_id"):
            moved["in_reply_to_id"] = comment["in_reply_to_id"] + offset
        moved["html_url"] = f"https://github.com/{PR_REPO}/pull/{number}#discussion_r{moved['id']}"
        comments.append(moved)
    return json.dumps(comments)


def test_a_ticket_the_allowance_ran_out_on_stays_due_and_the_next_minute_finishes_it(
    client, cron_settings, fake_processes
):
    """``CRON_MAX_SESSIONS_PER_RUN`` defers work; it never drops it.

    The ticket has two PRs with comments waiting and a run may start one session. The
    5:00 run triages the first and stops, and the schedule is *not* given its turn: a
    ticket advanced with a PR unlooked-at would wait ten minutes for no reason, or for
    ever if the allowance ran out every time. So it is still due, the tick at 5:01
    starts a run, and that run triages the second PR — and only the second, since the
    first one's comments are marked — and then moves the schedule to 5:10.
    """

    cron_settings.CRON_MAX_SESSIONS_PER_RUN = 1
    number = triaged_number()
    other = number_for("CON-2223")
    ticket_id, _pull_request = ticket_with_triage_on(
        client, cron_settings, fake_processes, feed=feed_for(number, 0)
    )
    serve_feed(fake_processes, f"/pulls/{other}/comments", feed_for(other, 1_000))
    other_id = next(pr["id"] for pr in client.get("/pull-requests").json() if pr["number"] == other)
    linked = client.patch(
        f"/pull-requests/{other_id}", json={"ticket_id": ticket_id, "actor_session_id": "human"}
    )
    assert linked.status_code == 200, linked.content
    answer_triage(fake_processes, cron_settings, analysis_for(number))

    tick(client, FIRST_SLOT)

    [first] = triage_calls(fake_processes)
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:00:00+00:00"

    assert tick(client, "2026-12-01 22:01:03").status_code == 202

    first_again, second = triage_calls(fake_processes)
    assert first_again is first
    triaged = {
        int(re.search(r"--pr (\d+)", call.arg_after("-p")).group(1)) for call in (first, second)
    }
    assert triaged == {number, other}, triaged
    assert next_run_at(ticket_id, "pr_triage") == "2026-12-01T22:10:00+00:00"
