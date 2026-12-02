# Task Tracking

A private, personal ticket tracker. Claude Code (or any LLM) sessions register
themselves, then post status changes, comments, and "needs human eyes" flags on
tickets over a small JSON API. The human opens the web UI to see what is blocked,
what needs a decision, and which session to resume to pick the work back up.

There is no auth. The app runs on your machine and is meant for one person.
Instead of auth, it only accepts requests from localhost — three separate checks:

- Both servers bind to `127.0.0.1`, so nothing on your network can open a socket
  to them.
- `ALLOWED_HOSTS` is `localhost`, `127.0.0.1`, `[::1]`; any other `Host` header
  gets a `400`.
- `config.middleware.LocalhostOnlyMiddleware` rejects a request with `403` unless
  the peer address is on the loopback interface. It reads `REMOTE_ADDR`, the real
  socket peer, so a forged `X-Forwarded-For` does not get past it.

Do not run `manage.py runserver 0.0.0.0:8000` or `vite --host` to reach the app
from another device: there is no auth behind the localhost check.

## Run it

Prerequisites:

- Python 3.14 and [`uv`](https://docs.astral.sh/uv/)
- Node 22.12+ (24 recommended) and [`pnpm`](https://pnpm.io/) 11

```bash
git clone <this repo> && cd task-tracking
make install   # uv sync + pnpm install --frozen-lockfile
make dev
```

`make dev` runs two servers:

- Django + django-ninja backend on `http://localhost:8000` (it runs migrations first,
  which seeds the built-in statuses into `backend/db.sqlite3`).
- Vite dev server on `http://localhost:5173`, which proxies `/api` to the backend.

Open `http://localhost:5173` for the UI. The OpenAPI document is at
`http://localhost:8000/api/openapi.json` and interactive docs at
`http://localhost:8000/api/docs`.

Other targets:

| Command | What it does |
|---|---|
| `make test` | Backend `pytest`, then frontend `vitest` and `tsc` typecheck. |
| `make check-contract` | Regenerates `frontend/src/api/schema.d.ts` and fails if it differs from the committed file. |
| `make gen-api` | Regenerates the TypeScript API types from the backend (see "Type flow"). |
| `make e2e` | Playwright smoke test against a real backend (`frontend/e2e/`, task 8.1). It starts its own Django on `:8000` and Vite on `:5180` with a throwaway SQLite DB under `frontend/e2e/.tmp/` (`reuseExistingServer: false`), so stop `make dev` first or the backend port collides. Run `cd frontend && pnpm exec playwright install chromium` once before the first run. |

## For LLM sessions: how to register yourself and post

Every write to a ticket carries an `actor_session_id`. The server rejects an id it has
not seen with `400 {"detail": "unknown actor"}`. So a session registers first, then posts.
The reserved actor id `human` is always accepted and is what the UI uses.

The flow a Claude Code session follows:

1. **Register (or refresh) yourself.** `PUT /api/sessions/{session_id}` with your own
   session id in the path and `directory`, `last_message`, `last_message_at` in the body.
   The call is idempotent. The first call generates a short `name` (for example
   `sunny-crane`); later calls keep that name and update the other fields. Omitted keys
   are kept; an explicit `null` clears `last_message` or `last_message_at`. `directory`
   is required every time. The UI builds the resume command
   `cd <directory> && claude --resume <session_id>` from these fields, so keep them accurate.
   Once you know which ticket you are on, PUT again with `ticket_id` so the sessions page
   shows what you are working on.
2. **Create a ticket, or find one.** `POST /api/tickets` returns `201` with the new ticket
   and its `id`. `GET /api/tickets` lists existing tickets. When you break work down, pass
   `parent_id` to create the pieces as sub-tickets of the ticket you were given (see
   "Sub-tickets"), so the decomposition outlives your session.
3. **Set the status with a reason.** `POST /api/tickets/{id}/status` with
   `{status, reason, actor_session_id}`. `reason` is required. Use a built-in status name
   or any new string; unknown names become custom statuses on first use.
4. **Comment.** `POST /api/tickets/{id}/comments` with `{body, actor_session_id}`.
5. **Ask for a human.** `POST /api/tickets/{id}/needs-human-eyes` with
   `{value, reason?, actor_session_id}`. `value: true` sets the flag; `false` clears it.
   This drives the red badge in the sidebar and the `needs_human_eyes=true` filter.
6. **Break the ticket into tasks.** `POST /api/tickets/{id}/tasks` with
   `{title, description?, depends_on?, actor_session_id}` for each small piece of work
   ("write the migration", "expose the endpoint"). `depends_on` is a list of task ids on the
   same ticket; the server rejects cycles, so the tasks always form a DAG. Move a task with
   `POST /api/tasks/{task_id}/state` (`todo` → `in_progress` → `done`, or `cancelled`). Each
   task keeps its own history. Pick the next task from `TicketDetail.tasks`: one in state
   `todo` whose `blocked_by` is empty is ready to start (see "Tasks").

Rules that apply to every mutating ticket endpoint:

- The server checks in this order: `422` (invalid body) → `404` (no such ticket) →
  `400` (unknown actor).
- Every mutation returns `200` with the full `TicketDetail`, including the whole
  `timeline`. `POST /api/tickets` returns `201` with the same shape.
- No-ops (same status again, same flag value, PATCH that changes nothing) return `200`
  and write no timeline entry.
- Timestamps are ISO 8601 UTC with a `Z` suffix.

The ten built-in statuses, in the order the API and UI list them:

`blocked`, `needs-help`, `planning`, `implementing-plan`, `diagnosing-ticket`,
`needs-clarification`, `ready-for-pr`, `merged`, `tested-in-cloud`, `done`

A minimal end-to-end script:

```bash
API=http://localhost:8000/api
SID=0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f      # your Claude Code session id

curl -s -X PUT $API/sessions/$SID -H 'Content-Type: application/json' \
  -d '{"directory":"/home/me/code/avantos","last_message":"Fix the login redirect bug","last_message_at":"2026-09-12T10:00:00Z"}'

TID=$(curl -s -X POST $API/tickets -H 'Content-Type: application/json' \
  -d "{\"title\":\"Fix login redirect\",\"priority\":\"high\",\"actor_session_id\":\"$SID\"}" | jq .id)

curl -s -X PUT $API/sessions/$SID -H 'Content-Type: application/json' \
  -d "{\"directory\":\"/home/me/code/avantos\",\"ticket_id\":$TID}"

curl -s -X POST $API/tickets/$TID/status -H 'Content-Type: application/json' \
  -d "{\"status\":\"blocked\",\"reason\":\"Need the staging credentials\",\"actor_session_id\":\"$SID\"}"

curl -s -X POST $API/tickets/$TID/comments -H 'Content-Type: application/json' \
  -d "{\"body\":\"Root cause is a stale refresh token in the cookie.\",\"actor_session_id\":\"$SID\"}"

curl -s -X POST $API/tickets/$TID/needs-human-eyes -H 'Content-Type: application/json' \
  -d "{\"value\":true,\"reason\":\"Need a decision on cookie lifetime\",\"actor_session_id\":\"$SID\"}"
```

## Crons

The tracker also does work on its own. One **cron run** is recorded as a `CronRun` row.
A run is one of four kinds:

| Kind | What starts it | What it does |
|---|---|---|
| `scheduled` | `POST /api/crons/tick`. A system cron line calls it every minute (see "Scheduling it"). | The automations whose schedule on a ticket has fallen due (see "Scheduling automations per ticket"), and the commit ranges that wait to be explained. |
| `import` | The "Import" button in the header, which calls `POST /api/crons/import`. No clock starts an import. | Imports Linear tickets, then pull requests. It starts no session. |
| `on_demand` | A "Run now" button on one ticket, or the requirements or questions button. | One job on that one ticket (see "Running an automation on demand"). |
| `rebase_prs` | The tick, when the global `rebase_prs` schedule falls due, or `POST /api/automations/rebase_prs/run`. | Rebases each open PR of `GITHUB_USER` onto the newest `main` (see "Rebasing open PRs onto main"). |

An import does two steps, always in this order:

1. **Import Linear tickets.** Open issues assigned to `LINEAR_ASSIGNEE_EMAIL` become
   tickets, with their identifier, priority, URL, project, labels, and Linear state
   (`linear_state_name`, `linear_state_type`). "Open" is every Linear state type except
   `triage`, `completed` and `canceled`: backlog, Todo (`unstarted`), and started. Issues
   in triage and finished issues are not imported; use `POST /api/tickets/import` for
   those. For an issue this app
   already has a ticket for, only the Linear state is updated, and only when it changed.
   This is how a move from Backlog to Todo gets noticed. A ticket a human raised by hand
   and pasted the Linear URL into is adopted, not duplicated. Each new ticket raises a
   `new_ticket` alert.
2. **Import PRs.** Open pull requests by `GITHUB_USER` in `GITHUB_REPOS` are read with
   `gh`, together with their three comment feeds. Each PR is linked to the ticket whose
   Linear identifier appears in its branch, title, or body, and that link writes a
   `field_change` entry on the ticket's timeline under the `cron` actor. A PR that matches
   no ticket raises one `pr_unlinked` alert and does not raise it again until somebody
   hides it. A PR that has left the open listing is asked about by name, so its `state`
   becomes `merged` or `closed` rather than staying a stale `open`.

A scheduled run does only the steps that have work due. When both steps have work due,
they run in this order:

1. **Explain PR diffs**, when a commit range waits to be explained, or when the
   `explain_diff` schedule of a ticket has fallen due (see "Explaining PR diffs"). This
   step is first because a person asked for each commit range and waits for it.
2. **Triage PR comments**, when the `pr_triage` schedule of a ticket has fallen due (see
   "Triaging PR comments").

A ticket brief has no schedule. Only "Run now" for `ticket_brief` writes a brief (see
"Running an automation on demand").

Steps are isolated from each other. A step whose configuration is incomplete is skipped
and writes a `cron_error` alert naming the variables; a step that raises writes a
`cron_error` alert quoting the error. Either way the following steps still run and the run
still ends `finished`. Its `summary` counts only the steps that actually ran, for example
`2 tickets, 3 pull requests` for an import and `1 explanation, 1 triage` for a scheduled
run.

A scheduled run checks the settings of a step only when that step has work due. For
example, when only an explanation is due, a blank `GITHUB_USER` writes no alert, because
the run has no triage to do. When a scheduled step cannot start (a blank setting, or a
`REPO_DIRS` path that is not a directory), or when it raises, the due schedules of that
step move to their next slot. So the alert repeats once per slot, not once per minute. The
pending commit ranges are set to `failed`, with an error that points to the run's alerts.
Ask for the range again when the configuration is fixed.

### Triaging PR comments

The `triage pull request comments` step runs in a scheduled run. It takes each ticket
whose `pr_triage` schedule is due, the one that has waited longest first. For each open PR
of the ticket, it does this:

1. If the PR's repo has no `REPO_DIRS` entry, it writes a `cron_error` alert naming the
   repo and goes to the next PR.
2. It asks `gh pr view` for the PR now. The answer replaces the row's `head_sha`, `state`
   and `last_pushed_at`. If the PR is no longer open, it goes to the next PR.
3. It reads the PR's three comment feeds again and stores the comments that are new.
4. If no comment is pending, it starts no session. A comment is pending when no triage has
   judged it, `GITHUB_USER` did not write it, and its thread does not end in a reply by
   `GITHUB_USER`.
5. Otherwise it starts a headless `/github-pr-comment-triage` session (`pr_triage`, opus,
   high effort) in the checkout for the PR's repo. The prompt lists the pending comments
   to judge. It also lists the comments that an earlier triage of the PR judged, and tells
   the session to read them as context only and not to make items for them. Thus no
   comment is triaged two times.

From the analysis the run writes one gate task, `Human review of PR comment triage for PR
#N`, one task per comment that needs a code change, and — when the triage drafted any
replies — one task carrying all of them. Every one of those tasks depends on the gate, so
nothing is startable until a human marks the gate done. The ticket goes to `blocked`, is
flagged `needs_human_eyes`, and a `pr_triaged` alert is raised. A triage that judged
nothing is an answer, not a failure: the comments are marked triaged, and the block, the
flag and the alert are not spent on a quiet PR.

When `gh` cannot describe a PR or read its comments, the step writes a `cron_error` alert
for that PR; the other PRs still run.

After the step looks at a ticket, the ticket's schedule waits for its next slot. This is
also true when no session started: a quiet PR costs only the `gh` calls. There is one
exception. If the run's session allowance (`CRON_MAX_SESSIONS_PER_RUN`) runs out before the
step gets to all PRs of a ticket, that ticket's schedule stays due. The next minute's tick
takes it first. The PRs that were triaged already cost nothing then, because their
comments are marked triaged.

If a "Run now" triage is in flight on a ticket, the tick does not look at that ticket and
moves its schedule to the next slot. This prevents two sessions on the same comments.

### Scheduling automations per ticket

Each ticket has one schedule for each automation that can run on a clock: `pr_triage` and
`explain_diff`. A schedule has two parts:

- `enabled`: on or off. Every schedule is off until a person turns it on.
- `cron`: a cron expression with five fields (minute, hour, day of month, month, day of
  week). The tick comes once a minute, so the six-field form with seconds is refused.

| Automation | Default `cron` | What each slot does, for each open PR of the ticket |
|---|---|---|
| `pr_triage` | `*/10 * * * *` (every ten minutes) | Reads the comments again. Starts a triage session only when a comment is pending (see "Triaging PR comments"). |
| `explain_diff` | `0 * * * *` (every hour, on the hour) | Asks GitHub for the head. Starts an explanation session only when the head moved since the last explanation (see "Explaining PR diffs"). |

A schedule that nobody has set shows its default `cron`. Turning it on uses that
expression, unless you send a different one.

**Time zone.** The expression is read in `CRON_TIME_ZONE` (default `America/New_York`), not
in the zone of the server's clock. `0 9 * * 1-5` fires at nine in the morning New York
time on weekdays, also across a daylight-saving change. Every time the API returns is UTC.

**Next runs.** The API shows `next_runs` for each schedule: the next three times it fires,
soonest first. `next_runs` is empty while the schedule is off.

**When a schedule first fires.** Turning a schedule on, or changing its expression, does
not run it in that minute. The schedule waits for its next slot. To run an automation at
once, use "Run now".

**Missed slots.** Each schedule stores the next slot it waits for. When the schedule fires,
its next slot is counted from now, not from the slot that fired. So if no tick came for
several slots (the machine was asleep, or a long run was in flight), the schedule runs one
time at the next tick, not once for each slot it missed.

Turning a schedule off drops no work. The comments stay pending, and a branch that moved
stays unexplained. Turn the schedule on again and its first slot does the work that
waited.

A schedule stops nothing that a person asks for. "Run now" works when the schedule is
off, and it does not move the schedule. A commit range that a person asks for is explained
by the next tick, whatever the schedules of its ticket. A PR that is not linked to a
ticket has no schedule, so the clock never triages or explains it. Link it to a ticket
(`PATCH /api/pull-requests/{id}`) to give it the schedules of that ticket.

`PATCH /api/tickets/{id}/automations` sets the schedules. Each change writes an entry on
the ticket's timeline, so the timeline says who turned a schedule on or off, and when.

To turn schedules on before a ticket exists, import it with them.
`POST /api/tickets/import` takes `automations`, for example `{"pr_triage": true}`. Each
schedule set to `true` is on from the start, at its default `cron`.

### Running an automation on demand

Each automation on the ticket page has a "Run now" button. It does that one job for that
one ticket at once, and does not wait for a schedule. The schedule is not checked, because
a person asked: "Run now" works when the schedule is off.
`POST /api/tickets/{id}/automations/{automation}/run` is the endpoint.

| Automation | What "Run now" does |
|---|---|
| `ticket_brief` | Starts a headless `/ticket-brief` session (`ticket_brief`, opus, high effort) and replaces the brief the ticket has. This is the only way to write a brief. The Linear column is not checked, and a brief that is already in `BRIEFS_DIR` is not taken in its place. The session row is written before the process starts, so it is visible on the sessions page while it runs. The brief's `md_path` and `html_path` land on the ticket, and `GET /api/tickets/{id}/brief` serves the HTML. |
| `pr_triage` | Does for this ticket what a due `pr_triage` schedule does: it asks GitHub for each open PR, reads its comments again, and starts a triage session for each PR that has a pending comment. |
| `explain_diff` | Asks GitHub for the head of each open PR of the ticket, then starts an explanation session for each one that is still open. A head that did not move is explained again. |

The request is refused with `400` when the run has nothing to work on: a brief for a
ticket with no Linear issue, or a triage or an explanation for a ticket with no open PR.

A press records a `CronRun` of kind `on_demand` with the ticket and the automation, and a
detached worker does it, the same as for an import. Only one such run is in flight for each
ticket and automation; a second press joins the first. On-demand runs do not block an
import, a scheduled run, or each other. One run can start at most
`CRON_MAX_SESSIONS_PER_RUN` sessions; if a ticket has more open PRs than that, the run
leaves the rest and says so in an alert.

While a run is in flight the button reads "Running…" and the page reads the ticket again
every five seconds. After the run, the row shows when it ran and what it did (`1 brief`,
`0 triages`). If something went wrong, the row shows the message of each `cron_error`
alert the run wrote, for example a session that timed out or a setting that is blank.

The "Diff explanations" row also has a "View latest explanation" button when one of the
ticket's PRs has an explanation. It opens the newest one, and the row shows when that
explanation was written and which commit it explains. An explanation is stored on its
PR, so the ticket's explanations are those of its linked PRs.

### Working directory

Each session that a run starts runs in a checkout from `REPO_DIRS`. When you import a
ticket by hand, you can give that ticket a different directory. The usual choice is the
git worktree where the work on the ticket is done.

On the tickets page, "Import ticket" shows a "Working directory" field. The field starts
on `DEFAULT_WORKING_DIRECTORY`. The dropdown lists each subdirectory of `WORKTREES_DIR`
that has a name starting with a number (`0_main`, `1_lint`), with the branch that is
checked out there. Select one, or type a different path. `POST /api/tickets/import` takes
the path as `working_directory`.

Then all sessions for that ticket run in the directory: the brief, and the triage and diff
explanations of the ticket's PRs, scheduled or on demand. If the directory is removed
later, the sessions run in the `REPO_DIRS` checkout again. No alert is written, because a
worktree is usually removed when the work is done.

A ticket that the header's import makes has no working directory, so its sessions run in
the `REPO_DIRS` checkout. The ticket page shows the directory when a ticket has one.

### Explaining PR diffs

The `explain pull request diffs` step runs in a scheduled run. It does two things, in this
order:

1. It explains the commit ranges that people asked for and that are still `pending`,
   oldest request first. A range does not need a schedule, because a person asked for it.
2. It takes each ticket whose `explain_diff` schedule is due, the one that has waited
   longest first, and looks at each open PR of the ticket.

For each open PR of a due ticket, the step does this:

1. If the PR's repo has no `REPO_DIRS` entry, it writes a `cron_error` alert naming the
   missing checkout and goes to the next PR.
2. It asks `gh pr view` for the PR now, because the row is only as new as the last time
   something asked. The answer replaces the row's `head_sha`, `state` and
   `last_pushed_at`.
3. If the PR is no longer open, it stops. A merged or closed PR keeps the explanation it
   has.
4. If the PR already has an explanation of its current `head_sha`, it stops. This is what
   makes the schedule idempotent: a session starts only when the branch moved. An
   unchanged head costs one `gh pr view` per slot and nothing more.
5. Otherwise it starts a headless `/explain-diff-html` session (`diff_explanation`, opus,
   medium effort) in the checkout for the PR's repo. The prompt names the PR, the branch
   and the head, tells the session to `git fetch origin <branch>` and read with `git show`
   or `gh pr diff` (never check out), and names the one file to write:
   `<CRON_WORK_DIR>/explanations/<YYYY-MM-DD>-explanation-<owner>-<repo>-pr<N>-<session id>.html`.
   The skill requires the date prefix.
6. When the session finishes, the PR gets one `DiffExplanation` row with the path and the
   head the session was pointed at. That head is read before the session starts, so a push
   that lands during the run does not look explained. A later explanation replaces the row.
   `GET /api/pull-requests/{id}/explanation` serves the HTML.

A failed session writes a `cron_error` alert naming the PR and leaves the old explanation
as it was. Its head still differs from the PR's, so the next slot of the schedule tries
again. A PR that `gh` cannot describe writes a `cron_error` alert for that PR only; the
other PRs still run. These alerts repeat once per slot of the ticket's schedule, not once
per minute.

After the step looks at a ticket, the ticket's schedule waits for its next slot, also when
no PR needed an explanation. As for triage, a ticket that the run's session allowance did
not reach stays due, and the next minute's tick takes it first. If a "Run now" explanation
is in flight on the ticket, the tick does not look at the ticket and moves its schedule to
the next slot.

A scheduled run has one session allowance, `CRON_MAX_SESSIONS_PER_RUN`. Explanations run
first and spend from it first: the commit ranges, because a person asked for them and
waits, then the tickets whose `explain_diff` schedule is due. Triage runs after that.

`POST /api/crons/tick` answers `204` and records no run when no schedule is due and no
commit range is pending, so the run history does not fill with one row per minute.

**Last push.** GitHub no longer reports when a branch was pushed. The import asks `gh` for
the PR's `commits` and uses the newest `committedDate` as `last_pushed_at`. A rebase, an
amend or a squash resets the committer date, so this follows force-pushes in practice. A
push of commits that were made earlier shows the earlier time.

### Rebasing open PRs onto main

`rebase_prs` is a **global automation**: it is about all your open PRs, not one ticket.
It has one schedule, which is off until you turn it on. The default `cron` is
`0 3 * * *`: three in the morning, read in `CRON_TIME_ZONE` (default
`America/New_York`). `GET /api/automations` shows it, `PATCH /api/automations/rebase_prs`
sets it, and `POST /api/automations/rebase_prs/run` runs it now, also when it is off.

**What a run does.** For each repo in `GITHUB_REPOS`, the run reads the open PRs of
`GITHUB_USER` with `gh`. It does the PRs one at a time, never in parallel:

1. A draft is skipped. A PR whose base branch is not `main` is skipped too, because it is
   stacked on another PR: a rebase onto `main` would pull the lower PR's commits into it.
2. The run fetches `main` and the PR's branch into the `REPO_DIRS` checkout
   (`git fetch origin +refs/heads/main:refs/remotes/origin/main
   +refs/heads/<branch>:refs/remotes/origin/<branch>`). If `main` is already an ancestor of
   the branch (`git merge-base --is-ancestor`), the PR is up to date and no session starts.
3. Otherwise the run makes a temporary detached worktree at the fetched commit, at
   `<CRON_WORK_DIR>/rebase/<owner>__<repo>-<number>`. A worktree that an earlier crash
   left there is removed first. Your own checkout and your own worktrees are never
   touched, and no local branch is made or moved.
4. One headless Claude Code session (`pr_rebase`, opus, high effort) runs in that
   worktree. It runs `git rebase origin/main`. **The session resolves every merge conflict
   itself**: it reads both sides, keeps the PR's intent and adopts `main`'s changes, then
   runs `git add` and `git rebase --continue` until the rebase is done. It must not abort,
   skip, squash, drop or reword the PR's commits, or change anything that is not part of
   a conflict. When it resolved conflicts, it can run quick checks on the conflicted
   files with at most 2 CPUs (`GOMAXPROCS=2`).
5. The session pushes with exactly
   `git push --force-with-lease=refs/heads/<branch>:<fetched sha> origin HEAD:refs/heads/<branch>`.
   The lease is the commit that was fetched in step 2, so a push that someone made after
   that is never overwritten: the push is refused and the PR fails. **Git hooks run.** If a
   hook fails because of the rebase, the session fixes the cause, commits the fix and
   pushes again. `--no-verify` is denied.
6. The session writes a result (`outcome`, `resolved_conflict_files`, `note`) to
   `<CRON_WORK_DIR>/rebase/results/<session id>.json`. The worktree is then removed
   (`git worktree remove --force`), also when the session failed or timed out.
7. The run does not trust the session's result. It fetches the branch again and checks
   that it now contains the `main` that was fetched in step 2. If yes, the PR is rebased.
   If no, or if the session failed or timed out, the run writes a `pr_rebase_failed`
   alert. The alert links to the PR row when the tracker has one, and quotes the
   session's note. Then the next PR gets its turn.

A repo with no `REPO_DIRS` entry writes a `cron_error` alert naming the repo, and the run
continues with the next repo. The step needs `GITHUB_USER`, `GITHUB_REPOS`, `REPO_DIRS`,
`CLAUDE_BIN` and `CRON_WORK_DIR`; a blank one, or a `REPO_DIRS` path that is not a
directory, skips the step with a `cron_error` alert like every other step. The run's
`summary` reads, for example, `2 rebased, 1 up to date, 1 skipped, 1 failed`.

`CRON_MAX_SESSIONS_PER_RUN` does not apply to this run. Every PR that is behind `main`
gets its session, one after the other. Each session still has `CLAUDE_MAX_BUDGET_USD` and
`CLAUDE_SESSION_TIMEOUT_SECONDS`.

**Missed slots.** A per-ticket schedule that missed its slot runs at the next tick. This
schedule does not, if the tick is more than two hours late (`MISSED_SLOT_GRACE` in
`services/global_automations.py`). For example, when the laptop was asleep at 3 AM and
the first tick comes at 9 AM, the run does not start: a force-push at that time could
land under a person who is working on the branch. The schedule moves to its next slot.
When the slot fires, the next slot is counted from now, as for the per-ticket schedules.

> **Warning:** After a rebase, the branch on GitHub has new commits. A local checkout of
> that branch (yours, or a ticket's worktree) has diverged from it. Before you work on it
> again, run `git fetch` and `git reset --hard origin/<branch>` if you have no local
> commits, or `git pull --rebase` if you do. A plain `git push` from the old checkout is
> refused, and `git push --force` would undo the rebase.

### Single flight and the worker

`POST /api/crons/tick` and `POST /api/crons/import` do not do the work. Each records the run
and starts a detached worker, `manage.py run_cron <id>`, under the same interpreter, in its
own process session (`start_new_session=True`), with its output appended to
`<CRON_WORK_DIR>/crons/run-<id>.log`. Then it answers `202` with a run already `running`.

The work lives outside the web process for two reasons: a run talks to Linear, GitHub and
Claude Code and can take minutes, which is far longer than a request should be held open;
and the dev server autoreloads, so a run inside it would be killed half-finished the next
time you save a file. Detaching the worker is what lets it survive that reload.

Only one run of each kind runs at a time, except on-demand runs, which are one at a time
for each ticket and automation (`one_running_on_demand_run_per_ticket_automation`). An
import and a scheduled run can be in flight together, because they are different jobs. A
caller that arrives while a run of its kind is in flight joins it: `200` with the run
already running, and no second worker. The tick joins before it looks for due work. What
falls due while a scheduled run is in flight stays due, and the first tick after that run
ends takes it. The check in the view is not what makes this safe — the
`one_running_cron_run_per_kind` partial unique constraint is, so two callers racing never
both start a run of one kind; the one the database refuses joins the other, or starts its
own if that one has already finished. Both endpoints use the same code, and the worker is
the same `run_cron <id>`: the row says which kind it is. Before that check, any run whose
worker pid is no longer a live process is reaped: marked `failed` with a `cron_error`
alert saying the worker is gone, so a machine that rebooted mid-run does not block the
cron for ever.

### Safety guarantees

Everything the cron starts is read-only outside this app's own database, with one
exception: the nightly rebase (see "Rebasing open PRs onto main") force-pushes each PR
branch of `GITHUB_USER` that it rebased. It does so only with
`--force-with-lease=refs/heads/<branch>:<fetched sha>`, as the one exact push command its
allow list contains, with hooks, and only when you turned its schedule on or pressed
"Run".

- The Linear client has query methods only. It sends GraphQL queries and nothing else, so
  no cron run can write to Linear.
- GitHub is read through `gh pr list`, `gh pr view`, and `gh api` GETs. There is no
  code path that passes `-X`, `--method`, `-f`, `-F`, `--input`, or `graphql`.
- Spawned sessions run with `--permission-prompts none` plus explicit allow and deny lists.
  Both deny lists block `Bash(gh pr comment:*)`, `Bash(gh pr review:*)`, `Bash(gh api -X:*)`,
  `Bash(git commit:*)`, `Bash(git push:*)`, `Bash(git checkout:*)`, and the Linear
  `create_*`/`update_*`/`delete_*`/`save_*` tools. Triage and diff explanation also deny
  `Edit`, `MultiEdit`, `gh pr merge`/`close`, `gh api --method`/`-f`/`-F`/`--input`/`graphql`,
  and `git switch`/`stash`/`rebase`/`reset`, because they read a checkout they must not
  disturb. A diff explanation is not allowed `gh api` at all.
- A brief session may also read the other MCP servers on this machine: Slack, Datadog,
  Notion, LaunchDarkly and Sleeper are each allowed whole (`mcp__<server>__*`), and the
  tools on each that change something are denied by name (`MCP_WRITE_PATTERNS` in
  `claude_runner.py`). A write tool a server adds later under a verb that list does not
  name is allowed until it is added, so re-read the list when a server is upgraded.
  Plannotator is not allowed: its tools wait for a person.
- A requirements check and a questions run write nothing but their answer. They have the
  same deny list plus `Write`, with `gh api` denied in full, and no permission mode that
  accepts an edit. The tracker stores each verdict against the commit it read before the
  session started, so the session must not move the checkout.
- The same rule is repeated in `--append-system-prompt`, in words the model reads:
  read-only on Linear, GitHub and Slack (a brief also names Notion, Datadog and
  LaunchDarkly). A brief session may write only under `BRIEFS_DIR`
  and never inside the repository; a triage session writes only its analysis JSON under
  `<CRON_WORK_DIR>/triage/`; a diff explanation session writes only its one HTML file under
  `<CRON_WORK_DIR>/explanations/`.
- Drafted replies are never posted. They land in a task that is blocked by the human review
  gate, so a person reads them before anyone answers a reviewer.
- A run may start at most `CRON_MAX_SESSIONS_PER_RUN` sessions, whatever they are for; in a
  scheduled run, triage and explanations share the one allowance. Every session runs under
  `--max-budget-usd` and a timeout. In a scheduled run, work that does not fit stays due
  and the next minute's tick takes it; it is deferred, never dropped.
- No schedule is on until a person turns it on, so the clock starts no paid session for a
  ticket that nobody chose.
- A triage that fails leaves its comments untriaged, writes no tasks, and does not block
  the ticket. The next slot of the ticket's `pr_triage` schedule retries it.

### Scheduling it

The clock is one line in the system crontab, every minute:

```
* * * * * curl -s -X POST http://127.0.0.1:8000/api/crons/tick
```

In a minute when no schedule is due and no commit range is pending, the tick does nothing
and records nothing. The schedules on each ticket decide when each automation runs; the
crontab line only has to call the tick every minute. A schedule fires on the first tick at
or after its slot, so a line that runs less often makes every schedule late.

An import has no crontab line. Press "Import" in the header, or call
`POST /api/crons/import`.

Or in the foreground, without the web server:

```bash
cd backend && uv run python manage.py run_cron
```

With no argument the command records a new scheduled run (`trigger: command`;
`--trigger api` says otherwise) and does the work in the foreground. Unlike the tick, it
records a run when nothing is due; that run does no step. `run_cron --kind import` records
an import instead. `run_cron <id>` executes a run that is already recorded, which is what
the detached worker is given; `--kind` is ignored then, because the row already has one.
The command does not join a run in flight the way the endpoints do: while a run of the
same kind is running, the `one_running_cron_run_per_kind` constraint refuses the insert
and the command fails.

### Configuration

Every variable below is read from `backend/.env` (copy `backend/.env.example`). Nothing is
guessed: when a variable a step needs is blank, that step is skipped and the run writes a
`cron_error` alert reading `Skipped <step>: set <VARIABLE>.`. The rest of the run carries
on.

| Variable | What it is | Blank means |
|---|---|---|
| `LINEAR_API_KEY` | Linear personal API key, sent as the raw `Authorization` header. Used read-only. | Ticket import is skipped, and `POST /api/tickets/import` answers `400`. |
| `LINEAR_ASSIGNEE_EMAIL` | Issues assigned to this person (matched ignoring case) that are not in triage, completed or canceled are the ones an import takes. | Ticket import is skipped. |
| `GITHUB_USER` | GitHub login whose open PRs are imported. Comments by this login count as answers, so they never become pending. | PR import and comment triage are skipped. |
| `GITHUB_REPOS` | Repos to import from, comma separated `owner/repo`. | PR import is skipped. |
| `REPO_DIRS` | Local checkout per repo, `repo=path;repo=path`. A brief session runs in the first one; a triage or diff explanation session runs in the one for its PR's repo. A ticket that was imported with a working directory runs its sessions there instead (see "Working directory"). | Briefs, triage and diff explanations are skipped. A path that is not a directory skips them too, with one alert per run naming `REPO_DIRS`, the path, and the steps that the run had work for. |
| `BRIEFS_DIR` | Where `/ticket-brief` writes briefs, and the only directory a brief session may write to. | Briefs are skipped. |
| `CLAUDE_BIN` | The Claude Code executable. Defaults to `claude`. | Briefs, triage and diff explanations are skipped. |
| `CLAUDE_SESSION_TIMEOUT_SECONDS` | Wall-clock limit per spawned session. Defaults to `1800`. | Never blank; a timed-out session is recorded `failed` with a `cron_error` alert. |
| `CLAUDE_MAX_BUDGET_USD` | `--max-budget-usd` per spawned session. Defaults to `5`. | Never blank. |
| `CRON_MAX_SESSIONS_PER_RUN` | How many sessions one run may start, whatever they are for. In a scheduled run, triage and explanations share it. Defaults to `3`. | Never blank. |
| `CRON_WORK_DIR` | Scratch space the cron owns: worker logs under `crons/`, triage analyses under `triage/`, diff explanations under `explanations/`, the nightly rebase's temporary worktrees and results under `rebase/`. Defaults to `backend/var`. | Triage, diff explanations and the nightly rebase are skipped. |
| `CRON_TIME_ZONE` | The time zone that each ticket's schedule expressions are read in, as an IANA name such as `Europe/London`. Defaults to `America/New_York`. | Never blank. |
| `WORKTREES_DIR` | The directory whose numbered subdirectories are the worktrees that "Import ticket" lists (see "Working directory"). Defaults to `/home/brendon/Documents/work/Jobs/avantos/code/worktrees`. | The dropdown is empty. You can still type a path. |
| `DEFAULT_WORKING_DIRECTORY` | The directory that the "Working directory" field starts on. Defaults to `0_main` in `WORKTREES_DIR`. | The field starts empty, and an import without a path uses the `REPO_DIRS` checkout. |

### Upgrading from the two-line crontab

> **Note:** Read this if your crontab still calls the endpoints that this version removed.

Migration `0025_automation_schedules` replaces the per-ticket switches and the per-PR
explain interval with per-ticket schedules. `make dev` runs it, or run
`cd backend && uv run python manage.py migrate`. The migration renames the kinds of the
old runs in the history: `pass` becomes `import`, and `explain_diffs` becomes `scheduled`.

After the migration, do these steps:

1. Remove the two old lines from the crontab, the one that calls `/api/crons/run` and the
   one that calls `/api/crons/explain-diffs/run`. These endpoints no longer exist. Add the
   one tick line from "Scheduling it".
2. Turn on the schedules that you want, on each ticket. Every schedule starts off, also on
   a ticket that existed before the migration and had its switches on.
3. For each PR that had an explain-diff interval, turn on the `explain_diff` schedule of its
   ticket. The interval was removed and nothing replaces it on the PR. A PR with no ticket
   is never explained by the clock; link it to a ticket first.
4. If you do not want schedules read in New York time, set `CRON_TIME_ZONE`.

Imports and briefs no longer happen by themselves. Press "Import" in the header to read
Linear and GitHub, and press "Run now" for `ticket_brief` to write a brief.

## Requirements and questions

A ticket has two lists that a person or a session writes. The ticket page shows each list
and has a button for each one. The button starts one Claude Code session that works
through the list.

| List | What it holds | What its button does |
|---|---|---|
| Requirements | What the work must satisfy. Each one is `functional` (what the work must do) or `non_functional` (what it must be: fast, safe, observable). | "Check requirements" starts a session that gives each requirement a verdict and the evidence for it. |
| Questions | What somebody wants to know about the ticket. | "Ask questions" starts a session that answers each question. |

A verdict is one of these:

| Verdict | Meaning |
|---|---|
| `satisfied` | The code does all of the requirement. |
| `partial` | The code does some of it. The evidence says what is missing. |
| `not_satisfied` | The code does none of it, or contradicts it. |
| `unknown` | Reading the checkout cannot decide it. The evidence says what can, for example a load test. |

The session runs in the ticket's working directory (see "Working directory"), or in the
`REPO_DIRS` checkout when the ticket has none. The tracker reads `git rev-parse HEAD`
there before it starts the session. The session judges the code as it is in that
directory, with uncommitted changes. It is read-only: it cannot write a file, change the
git state, or write to Linear or GitHub.

Each verdict and each answer is a new row. An earlier one is not replaced, because it is
about the code at an earlier commit. Each row stores:

- the session, so the page can show `cd <directory> && claude --resume <session_id>`
- the commit that the checkout was on (blank when the directory is not a git checkout)
- the time that the session started. The page shows it in US Eastern time.

The page shows the newest row of each requirement and question, and the earlier ones
below it.

A button press is an on-demand run (see "Running an automation on demand"): a `CronRun`
of kind `on_demand`, a detached worker, one run in flight for each ticket and list, and
the same "Running…" row with the run's problems. The run is refused with `400` when the
list is empty. If the session gives no verdict on a requirement, or no answer to a
question, the row beside the button says how many it left out.

Each run asks about the full list. To change the words of a requirement or a question,
remove it and add it again: a verdict is about the words that the session read. The
earlier verdicts go with the removed row.

## API reference

All paths are under `http://localhost:8000/api`. All bodies are JSON. The examples below
were run against a fresh database; ids, names, and timestamps will differ for you.

### Sessions

#### `PUT /api/sessions/{session_id}`

Register or update a session. Body: `directory` (required), `last_message`,
`last_message_at`, `ticket_id` (all optional, nullable). Returns `200` with the `Session`.
The path id `human` is reserved for the UI actor and is rejected with `422`.

`ticket_id` is the ticket the session is working on, as the session itself last reported
it. It is advisory, not a claim: nothing stops two sessions from naming the same ticket.
An id that names no ticket is rejected with `400 {"detail": "unknown ticket"}`. Like the
other optional keys, omitting it keeps the stored value and an explicit `null` clears it.
The sessions page links to the ticket from each row.

Six fields describe sessions the backend started itself (see "Crons") and cannot be set
through this endpoint:

| Field | Values | Notes |
|---|---|---|
| `purpose` | `manual`, `ticket_brief`, `pr_triage`, `diff_explanation`, `requirements_check`, `ticket_questions` | `manual` for every session registered through this endpoint. |
| `model` | e.g. `opus`, or `null` | The model the cron launched the session with. `null` on a manual session. |
| `effort` | e.g. `high`, or `null` | The reasoning effort it was launched with. `null` on a manual session. |
| `status` | `running`, `finished`, `failed`, or `null` | How the spawned process ended. `null` on a manual session: nothing here watches it. |
| `result_summary` | string or `null` | The run's own one-line verdict, from its structured output. |
| `finished_at` | timestamp or `null` | When the process ended. |

The session id of a cron-started session is generated before the process starts, so
`claude --resume <session_id>` opens its transcript like any other.

```bash
curl -s -X PUT http://localhost:8000/api/sessions/0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f \
  -H 'Content-Type: application/json' \
  -d '{"directory":"/home/me/code/avantos","last_message":"Fix the login redirect bug","last_message_at":"2026-09-12T10:00:00Z"}'
```

```json
{
  "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f",
  "name": "sunny-crane",
  "directory": "/home/me/code/avantos",
  "last_message": "Fix the login redirect bug",
  "last_message_at": "2026-09-12T10:00:00Z",
  "ticket_id": null,
  "purpose": "manual",
  "model": null,
  "effort": null,
  "status": null,
  "result_summary": null,
  "finished_at": null,
  "created_at": "2026-09-13T04:21:36.822Z"
}
```

Calling it again with `directory` and a new `last_message` keeps `name` and
`last_message_at`:

```bash
curl -s -X PUT http://localhost:8000/api/sessions/0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f \
  -H 'Content-Type: application/json' \
  -d '{"directory":"/home/me/code/avantos","last_message":"now run the linter"}'
```

```json
{
  "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f",
  "name": "sunny-crane",
  "last_message": "now run the linter",
  "last_message_at": "2026-09-12T10:00:00Z",
  "...": "..."
}
```

#### `GET /api/sessions`

All sessions, most recent `last_message_at` first (sessions with no `last_message_at`
come last, newest `created_at` first among them).

```bash
curl -s http://localhost:8000/api/sessions
```

```json
[
  {
    "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f",
    "name": "sunny-crane",
    "directory": "/home/me/code/avantos",
    "last_message": "now run the linter",
    "last_message_at": "2026-09-12T10:00:00Z",
    "ticket_id": 1,
    "purpose": "manual",
    "model": null,
    "effort": null,
    "status": null,
    "result_summary": null,
    "finished_at": null,
    "created_at": "2026-09-13T04:21:36.822Z"
  },
  {
    "session_id": "3a7f1d02-9c44-4a11-b0e6-2d5c8f31aa90",
    "name": "neat-finch",
    "directory": "/home/me/code/avantos",
    "last_message": "Wrote the brief for CON-7.",
    "last_message_at": "2026-09-13T04:26:02.104Z",
    "ticket_id": 3,
    "purpose": "ticket_brief",
    "model": "opus",
    "effort": "high",
    "status": "finished",
    "result_summary": "Bug in the handoff dispatcher; the task id is dropped before the retry.",
    "finished_at": "2026-09-13T04:26:02.104Z",
    "created_at": "2026-09-13T04:21:36.828Z"
  }
]
```

### Statuses

#### `GET /api/statuses`

Built-in statuses in canonical order, then custom statuses sorted by name.

```bash
curl -s http://localhost:8000/api/statuses
```

```json
[
  { "name": "blocked", "is_builtin": true },
  { "name": "needs-help", "is_builtin": true },
  { "name": "planning", "is_builtin": true },
  { "name": "implementing-plan", "is_builtin": true },
  { "name": "diagnosing-ticket", "is_builtin": true },
  { "name": "needs-clarification", "is_builtin": true },
  { "name": "ready-for-pr", "is_builtin": true },
  { "name": "merged", "is_builtin": true },
  { "name": "tested-in-cloud", "is_builtin": true },
  { "name": "done", "is_builtin": true },
  { "name": "waiting-on-vendor", "is_builtin": false }
]
```

### Tickets

Two response shapes are used. `TicketListItem` is one row of the list:

```
id, title, priority, status, needs_human_eyes, linear_url, linear_identifier,
linear_state_name, linear_state_type, automations, project, labels, parent_id, created_at,
updated_at
```

`automations` is `{pr_triage, explain_diff}`, one schedule for each automation that can
run on a clock (see "Scheduling automations per ticket"). Each schedule is
`{enabled, cron, next_runs}`. `enabled` is `false` until somebody turns it on. `cron` is
the five-field expression, read in `CRON_TIME_ZONE`; a schedule that nobody has set shows
its default. `next_runs` is the next three times the schedule fires, soonest first, in
UTC; it is `[]` while `enabled` is `false`. A brief has no schedule, so it is not in
`automations`.

`linear_identifier` is the Linear key (`CON-7`), stored uppercase and unique. It is set by
the ticket import, or by the import adopting a ticket somebody raised by hand; the API
never accepts one in a request body, so it is `null` on a ticket that was only ever
created here.

`TicketDetail` is `TicketListItem` plus `description`, `parent`, `children`, `tasks`,
`timeline`, `brief`, `pull_requests`, `automation_runs`, `latest_explanation`,
`requirements`, `questions` and `check_runs`. `parent` is `{id, title}` or `null`; `children` is
a `TicketListItem[]`, oldest first; `tasks` is a `Task[]`, oldest first (see "Tasks").
`brief` is `{md_path, html_path}` or `null` — where a brief session wrote its two files;
the HTML itself comes from `GET /api/tickets/{id}/brief`. `pull_requests` is the PRs linked
to this ticket, each `{id, number, url, state}`, grouped by repo with the highest number
first (see "Pull requests").

`automation_runs` is `{ticket_brief, pr_triage, explain_diff}`: the newest on-demand run
of each automation on this ticket, or `null` if nobody ran it by hand. A run is
`{id, status, summary, error, problems, started_at, finished_at}`. `status` is `running`,
`finished` or `failed`. `problems` is the message of each `cron_error` alert the run
wrote, oldest first; a run can be `finished` and still have problems.

`latest_explanation` is the newest diff explanation of the ticket's PRs, or `null`:
`{pull_request_id, pull_request_number, pull_request_url, head_sha, explained_at}`.
`head_sha` is the commit it explains. The HTML comes from
`GET /api/tickets/{id}/explanation`.

`requirements` is the ticket's requirements, oldest first (see "Requirements and
questions"). Each is `{id, kind, text, created_at, checks}`. `kind` is `functional` or
`non_functional`. `checks` is the verdicts on it, newest first, each
`{id, verdict, evidence, commit_sha, checked_at, session}`; an empty list means nobody
checked it. `verdict` is `satisfied`, `partial`, `not_satisfied` or `unknown`.

`questions` is the ticket's questions, oldest first. Each is
`{id, text, created_at, answers}`. `answers` is newest first, each
`{id, answer, commit_sha, asked_at, session}`.

In a check and in an answer, `session` is `{session_id, name, directory}` or `null` when
the session row is gone. `commit_sha` is the commit the session's checkout was on, or
`""` when the directory was not a git checkout. `checked_at` and `asked_at` are when the
session started.

`check_runs` is `{requirements, questions}`: the newest run of each list's button, or
`null`. A run has the same shape as one in `automation_runs`.

Every timeline entry has the same flat shape:

```
id, kind, actor {session_id, name, directory}, body, created_at, from_status, to_status, reason
```

`kind` is one of `comment`, `status_change`, `flag_change`, `field_change`. Fields that do
not apply to a kind are `null`. `priority` is one of `urgent`, `high`, `medium`, `low`,
`none` (default `none`). `status` is `null` until the first status change. `labels` are
always de-duplicated and sorted. The `timeline` is ordered oldest first.

#### `POST /api/tickets`

Create a ticket. Body: `title` (required), `description` (default `""`), `priority`,
`linear_url`, `project`, `labels`, `parent_id`, `actor_session_id` (required). Returns `201` with
`TicketDetail`. Status and the needs-human-eyes flag cannot be set here; use the
endpoints below (`status` and `needs_human_eyes` keys in this body are silently
ignored). `title` is stripped and must be non-empty; blank `linear_url`/`project`
become `null`; `labels` are stripped, de-duplicated, and sorted with blanks dropped.

```bash
curl -s -X POST http://localhost:8000/api/tickets -H 'Content-Type: application/json' \
  -d '{"title":"Fix login redirect","description":"Users get a 500 after token refresh.","priority":"high","linear_url":"https://linear.app/avantos/issue/AVA-123/fix-login","project":"avantos","labels":["infra","ai"],"actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 1,
  "title": "Fix login redirect",
  "priority": "high",
  "status": null,
  "needs_human_eyes": false,
  "linear_url": "https://linear.app/avantos/issue/AVA-123/fix-login",
  "project": "avantos",
  "labels": ["ai", "infra"],
  "created_at": "2026-09-13T04:21:36.835Z",
  "updated_at": "2026-09-13T04:21:36.835Z",
  "description": "Users get a 500 after token refresh.",
  "timeline": []
}
```

With an unregistered actor:

```bash
curl -s -i -X POST http://localhost:8000/api/tickets -H 'Content-Type: application/json' \
  -d '{"title":"Nope","actor_session_id":"not-registered"}'
```

```
HTTP/1.1 400 Bad Request
{"detail": "unknown actor"}
```

#### `GET /api/tickets`

List tickets as `TicketListItem[]` (a plain array). Query parameters:

| Param | Values | Notes |
|---|---|---|
| `status` | any status name, repeatable | `?status=blocked&status=needs-help` returns tickets in either status (OR). Unknown names match nothing. |
| `needs_human_eyes` | `true` / `false` | Omit to return both. |
| `parent` | a ticket id | Returns the sub-tickets of that ticket. An unknown id matches nothing. |
| `backlog` | `true` / `false` | Filters on the Linear state type `backlog`. `false` removes backlog tickets, `true` returns only backlog tickets. Omit to return both. A ticket with no Linear state is not backlog. The ticket list page sends `false` until you select "Show backlog". |
| `sort` | `created_at` (default), `updated_at`, `priority` | `priority` orders `urgent > high > medium > low > none`. `updated_at` bumps on every non-no-op mutation, including comments, so it means "recent activity". |
| `order` | `desc` (default), `asc` | Ties break on `created_at`, then `id`, in the same direction. |

```bash
curl -s 'http://localhost:8000/api/tickets?status=blocked&status=needs-help'
```

```json
[
  {
    "id": 1,
    "title": "Fix login redirect",
    "priority": "urgent",
    "status": "blocked",
    "needs_human_eyes": false,
    "linear_url": null,
    "linear_identifier": null,
    "linear_state_name": "",
    "linear_state_type": "",
    "automations": {
      "pr_triage": { "enabled": false, "cron": "*/10 * * * *", "next_runs": [] },
      "explain_diff": { "enabled": false, "cron": "0 * * * *", "next_runs": [] }
    },
    "project": "avantos",
    "labels": ["ai", "docs"],
    "created_at": "2026-09-13T04:21:36.835Z",
    "updated_at": "2026-09-13T04:21:36.886Z"
  }
]
```

```bash
curl -s 'http://localhost:8000/api/tickets?needs_human_eyes=true'
curl -s 'http://localhost:8000/api/tickets?sort=priority&order=desc'
curl -s 'http://localhost:8000/api/tickets?sort=updated_at&order=desc'
```

#### `GET /api/tickets/summary`

Count of tickets with `needs_human_eyes: true`. The sidebar badge reads this.

```bash
curl -s http://localhost:8000/api/tickets/summary
```

```json
{ "needs_human_eyes_count": 1 }
```

#### `GET /api/tickets/{id}`

One ticket as `TicketDetail`. Unknown id returns `404`.

```bash
curl -s http://localhost:8000/api/tickets/1
```

```json
{
  "id": 1,
  "title": "Fix login redirect",
  "priority": "urgent",
  "status": "blocked",
  "needs_human_eyes": true,
  "linear_url": null,
  "project": "avantos",
  "labels": ["ai", "docs"],
  "created_at": "2026-09-13T04:21:36.835Z",
  "updated_at": "2026-09-13T04:21:36.877Z",
  "description": "Users get a 500 after token refresh.",
  "timeline": [
    {
      "id": 4,
      "kind": "status_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane set status to planning",
      "created_at": "2026-09-13T04:21:36.861Z",
      "from_status": null,
      "to_status": "planning",
      "reason": "Reading the auth code first"
    },
    {
      "id": 5,
      "kind": "status_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane changed status from planning to blocked",
      "created_at": "2026-09-13T04:21:36.868Z",
      "from_status": "planning",
      "to_status": "blocked",
      "reason": "Need the staging credentials"
    },
    {
      "id": 6,
      "kind": "comment",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "Root cause is a stale refresh token in the cookie.",
      "created_at": "2026-09-13T04:21:36.872Z",
      "from_status": null,
      "to_status": null,
      "reason": null
    },
    {
      "id": 7,
      "kind": "flag_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane flagged needs human eyes",
      "created_at": "2026-09-13T04:21:36.878Z",
      "from_status": null,
      "to_status": null,
      "reason": "Need a decision on cookie lifetime"
    }
  ]
}
```

```
HTTP/1.1 404 Not Found
{"detail": "Not Found: No Ticket matches the given query."}
```

(That is the `DEBUG=True` body; with `DEBUG=False` it is `{"detail": "Not Found"}`.)

#### `PATCH /api/tickets/{id}`

Edit fields. Body: any of `title`, `description`, `priority`, `linear_url`, `project`,
`labels`, `parent_id`, plus `actor_session_id` (required). Semantics:

- Per-key replace. Keys you omit are untouched.
- `labels` replaces the whole list. `[]` clears it.
- An explicit `null` clears `project`, `linear_url`, or `parent_id`. `null` on `title`, `description`,
  `priority`, or `labels` is rejected with `422`.
- One `field_change` timeline entry is written per field whose value actually changed,
  with body `<name> changed <field> from <old> to <new>`. Empty values render as `(none)`;
  lists render as `a, b`. A description edit writes `<name> changed description` with no
  values. A PATCH that changes nothing writes nothing.

```bash
curl -s -X PATCH http://localhost:8000/api/tickets/1 -H 'Content-Type: application/json' \
  -d '{"priority":"urgent","labels":["ai","docs"],"linear_url":null,"actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 1,
  "priority": "urgent",
  "linear_url": null,
  "labels": ["ai", "docs"],
  "timeline": [
    { "id": 1, "kind": "field_change", "body": "sunny-crane changed priority from high to urgent", "...": "..." },
    { "id": 2, "kind": "field_change", "body": "sunny-crane changed linear_url from https://linear.app/avantos/issue/AVA-123/fix-login to (none)", "...": "..." },
    { "id": 3, "kind": "field_change", "body": "sunny-crane changed labels from ai, infra to ai, docs", "...": "..." }
  ],
  "...": "..."
}
```

#### Sub-tickets

A ticket can have one parent, set with `parent_id` on create or PATCH. The hierarchy is
**one level deep**: a sub-ticket cannot have sub-tickets of its own. `GET /api/tickets/{id}`
returns `parent` (`{id, title}` or `null`) and `children` (`TicketListItem[]`, oldest first);
`GET /api/tickets?parent={id}` lists the same children as a flat list.

Setting or clearing `parent_id` through PATCH writes one `field_change` entry, for example
`sunny-crane changed parent_id from (none) to 3`. Setting the parent a ticket already has is
a no-op. Nothing is rolled up: a parent's `status`, `priority` and `needs_human_eyes` are its
own, and the sidebar badge counts flagged tickets one by one, parents and sub-tickets alike.

```bash
curl -s -X POST http://localhost:8000/api/tickets -H 'Content-Type: application/json' \
  -d '{"title":"Write the migration","parent_id":3,"actor_session_id":"human"}'

curl -s 'http://localhost:8000/api/tickets?parent=3'
```

Four requests are rejected with `400`, after the actor and ticket checks:

| Body | When |
|---|---|
| `{"detail": "unknown parent"}` | No ticket has that `parent_id`. |
| `{"detail": "a ticket cannot be its own parent"}` | `parent_id` is the ticket's own id. |
| `{"detail": "a sub-ticket cannot have sub-tickets"}` | The requested parent already has a parent. |
| `{"detail": "a ticket with sub-tickets cannot become one"}` | The ticket being patched already has children. |

#### `POST /api/tickets/{id}/status`

Set the current status. Body: `status` (required, non-empty; surrounding whitespace is
stripped; case-sensitive), `reason` (required, non-empty), `actor_session_id` (required).
The server records the previous status as `from_status`. A status name that does not
exist yet is created as a custom status. Setting the status a ticket already has returns
`200` and writes nothing.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/status -H 'Content-Type: application/json' \
  -d '{"status":"planning","reason":"Reading the auth code first","actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 1,
  "status": "planning",
  "timeline": [
    {
      "id": 4,
      "kind": "status_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane set status to planning",
      "created_at": "2026-09-13T04:21:36.861Z",
      "from_status": null,
      "to_status": "planning",
      "reason": "Reading the auth code first"
    }
  ],
  "...": "..."
}
```

A second change writes `sunny-crane changed status from planning to blocked` with
`from_status: "planning"`, `to_status: "blocked"`.

Without `reason`:

```
HTTP/1.1 422 Unprocessable Entity
{"detail": [{"type": "missing", "loc": ["body", "payload", "reason"], "msg": "Field required"}]}
```

#### `POST /api/tickets/{id}/comments`

Add a comment. Body: `body` (required, non-empty after stripping surrounding
whitespace), `actor_session_id` (required). The body is otherwise stored verbatim.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/comments -H 'Content-Type: application/json' \
  -d '{"body":"Looks right, go ahead.","actor_session_id":"human"}'
```

```json
{
  "id": 1,
  "timeline": [
    {
      "id": 8,
      "kind": "comment",
      "actor": { "session_id": "human", "name": "human", "directory": null },
      "body": "Looks right, go ahead.",
      "created_at": "2026-09-13T04:21:36.882Z",
      "from_status": null,
      "to_status": null,
      "reason": null
    }
  ],
  "...": "..."
}
```

#### `POST /api/tickets/{id}/needs-human-eyes`

Set or clear the flag. Body: `value` (boolean, required), `reason` (optional),
`actor_session_id` (required). Writes a `flag_change` entry with body
`<name> flagged needs human eyes` or `<name> cleared needs human eyes`. Setting the flag
to the value it already has returns `200` and writes nothing.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/needs-human-eyes -H 'Content-Type: application/json' \
  -d '{"value":true,"reason":"Need a decision on cookie lifetime","actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 1,
  "needs_human_eyes": true,
  "timeline": [
    {
      "id": 7,
      "kind": "flag_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane flagged needs human eyes",
      "created_at": "2026-09-13T04:21:36.878Z",
      "from_status": null,
      "to_status": null,
      "reason": "Need a decision on cookie lifetime"
    }
  ],
  "...": "..."
}
```

Clearing it from the UI (`actor_session_id: "human"`, `value: false`) appends
`human cleared needs human eyes`.

#### `PATCH /api/tickets/{id}/automations`

Set the ticket's automation schedules (see "Scheduling automations per ticket"). Body:
`pr_triage` and `explain_diff` (each optional) and `actor_session_id` (required). Each of
the two is `{enabled?, cron?}`: `enabled` is a boolean, and `cron` is a cron expression
with five fields. A key you leave out is not changed, at either level. Extra spaces in
`cron` are removed before it is stored. Returns the `TicketDetail`, whose `automations`
shows each schedule with its `next_runs`.

When a schedule is on after the request and something about it changed, its next slot is
counted again from now. The schedule waits for that slot; it does not run in this minute.

Each change writes one `field_change` entry:

| Change | Body |
|---|---|
| `enabled` goes from `false` to `true` | `<name> turned on <job> (<cron>)` |
| `enabled` goes from `true` to `false` | `<name> turned off <job>` |
| `cron` changes | `<name> changed the schedule of <job> from <old> to <new>` |

`<job>` is `PR comment triage` or `diff explanations`. A request that changes `cron` and
turns the schedule on writes two entries, the `cron` change first. A value that the
schedule already has writes nothing.

`422` when `cron` cannot be scheduled: it does not have five fields, or a field is out of
range (`61 * * * *`). The error message says why. `422` also when a key is `null`, or when
`enabled` is not a boolean.

```bash
curl -s -X PATCH http://localhost:8000/api/tickets/1/automations -H 'Content-Type: application/json' \
  -d '{"pr_triage":{"enabled":true},"actor_session_id":"human"}'
```

```json
{
  "id": 1,
  "automations": {
    "pr_triage": {
      "enabled": true,
      "cron": "*/10 * * * *",
      "next_runs": ["2026-12-01T15:10:00Z", "2026-12-01T15:20:00Z", "2026-12-01T15:30:00Z"]
    },
    "explain_diff": { "enabled": false, "cron": "0 * * * *", "next_runs": [] }
  },
  "timeline": [
    {
      "id": 8,
      "kind": "field_change",
      "actor": { "session_id": "human", "name": "human", "directory": null },
      "body": "human turned on PR comment triage (*/10 * * * *)",
      "created_at": "2026-12-01T15:03:12.440Z",
      "from_status": null,
      "to_status": null,
      "reason": null
    }
  ],
  "...": "..."
}
```

To explain the ticket's PRs at nine in the morning on weekdays, in `CRON_TIME_ZONE`:

```bash
curl -s -X PATCH http://localhost:8000/api/tickets/1/automations -H 'Content-Type: application/json' \
  -d '{"explain_diff":{"enabled":true,"cron":"0 9 * * 1-5"},"actor_session_id":"human"}'
```

To turn triage off again:

```bash
curl -s -X PATCH http://localhost:8000/api/tickets/1/automations -H 'Content-Type: application/json' \
  -d '{"pr_triage":{"enabled":false},"actor_session_id":"human"}'
```

#### `POST /api/tickets/{id}/automations/{automation}/run`

Run one automation on the ticket now (see "Running an automation on demand").
`automation` is `ticket_brief`, `pr_triage` or `explain_diff`. No body, no actor, and no
timeline entry. The ticket's schedule for the automation is not checked, and the run does
not move it. `ticket_brief` has no schedule; this endpoint is the only way to write a
brief.

Returns the `TicketDetail`: `202` when this call started the run, `200` when a run of that
automation was already in flight for the ticket and the call joined it. In both cases
`automation_runs.<automation>.status` is `running`. Read the ticket again to follow it.

`400` with the reason as `detail` when there is nothing to run on: no Linear issue for a
brief, no open pull request for a triage or an explanation. `404` for an unknown ticket,
`422` for an unknown automation.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/automations/explain_diff/run
```

```json
{
  "id": 1,
  "automation_runs": {
    "ticket_brief": null,
    "pr_triage": null,
    "explain_diff": {
      "id": 31,
      "status": "running",
      "summary": "",
      "error": "",
      "problems": [],
      "started_at": "2026-11-26T17:40:02.118Z",
      "finished_at": null
    }
  },
  "...": "..."
}
```

#### `POST /api/tickets/{id}/requirements`

Add a requirement to the ticket. Body: `kind` (`functional` or `non_functional`), `text`
and `actor_session_id`. Writes one `field_change` timeline entry. Returns `201` with the
`TicketDetail`.

`422` for an unknown `kind` or a blank `text`. `404` for an unknown ticket, then `400` for
an unknown actor.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/requirements \
  -H 'Content-Type: application/json' \
  -d '{"kind": "functional", "text": "Users can sign in with SSO",
       "actor_session_id": "human"}'
```

#### `DELETE /api/tickets/{id}/requirements/{requirement_id}`

Remove a requirement and each verdict on it. The actor is a query parameter:
`?actor_session_id=human`. Writes one `field_change` timeline entry that quotes the text.
Returns the `TicketDetail`.

`404` when the requirement is not on this ticket. `400` for an unknown actor. `422` when
`actor_session_id` is missing. There is no endpoint to edit a requirement.

```bash
curl -s -X DELETE 'http://localhost:8000/api/tickets/1/requirements/4?actor_session_id=human'
```

#### `POST /api/tickets/{id}/questions`

Add a question to the ticket. Body: `text` and `actor_session_id`. The question is not
asked until the questions run starts. The responses are the same as for a requirement.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/questions \
  -H 'Content-Type: application/json' \
  -d '{"text": "Why is the retry capped at three?", "actor_session_id": "human"}'
```

#### `DELETE /api/tickets/{id}/questions/{question_id}`

Remove a question and each answer to it. The actor is a query parameter, and the
responses are the same as for a requirement.

#### `POST /api/tickets/{id}/requirements/{requirement_id}/check` and `POST /api/tickets/{id}/questions/{question_id}/ask`

Start a session that works through one requirement or one question only. It is the
same as `checks/{check}/run`, but the prompt contains only that item. The verdict or
answer is added to the history of that item, with the session, the commit and the time.

The run is shown as `last_run` on that requirement or question, not in `check_runs`.
Each item has its own single flight: a second request while the item's run is in
flight joins it (`200`). A run for one item does not block the run for the whole
list, and the whole list does not block it. `202` when this call started the run.
`404` when the ticket does not have that item.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/questions/3/ask
```

#### `POST /api/tickets/{id}/checks/{check}/run`

Start a session that works through one list of the ticket (see "Requirements and
questions"). `check` is `requirements` or `questions`. No body, no actor, and no timeline
entry.

Returns the `TicketDetail`: `202` when this call started the run, `200` when a run of
that check was already in flight for the ticket and the call joined it. In both cases
`check_runs.<check>.status` is `running`. Read the ticket again to follow it. When the
run is done, each requirement has a new first item in `checks`, or each question a new
first item in `answers`.

`400` with the reason as `detail` when the list is empty. `404` for an unknown ticket,
`422` for an unknown check.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/checks/requirements/run
```

After the run:

```json
{
  "id": 1,
  "requirements": [
    {
      "id": 4,
      "kind": "functional",
      "text": "Users can sign in with SSO",
      "created_at": "2026-11-29T19:02:11.004Z",
      "checks": [
        {
          "id": 9,
          "verdict": "partial",
          "evidence": "auth/sso.py:41 handles the redirect. No test covers a denied login.",
          "commit_sha": "9f2c1e7ab04d5c6b8a31f0e2d4c5b6a798e0f1a2",
          "checked_at": "2026-11-29T20:42:07.512Z",
          "session": {
            "session_id": "0b6f4c1e-93a7-4d52-8e10-7c2a5d9f3b64",
            "name": "cool-willow",
            "directory": "/home/me/worktrees/3_sso"
          }
        }
      ]
    }
  ],
  "check_runs": {
    "requirements": {
      "id": 44,
      "status": "finished",
      "summary": "1 requirement",
      "error": "",
      "problems": [],
      "started_at": "2026-11-29T20:42:07.101Z",
      "finished_at": "2026-11-29T20:45:51.870Z"
    },
    "questions": null
  },
  "...": "..."
}
```

#### `GET /api/tickets/{id}/explanation`

The newest diff explanation among the ticket's pull requests, served as
`text/html; charset=utf-8`. It is the same page as
`GET /api/pull-requests/{id}/explanation` for the PR that was explained last. Like the
brief, it is left out of the OpenAPI document. `404` when none of the ticket's PRs has an
explanation, and when the file is no longer there.

```bash
curl -s http://localhost:8000/api/tickets/1/explanation -o explanation.html
```

#### `GET /api/tickets/{id}/brief`

The HTML brief a `ticket_brief` session wrote for this ticket, served as
`text/html; charset=utf-8` with the file's bytes as the body. This endpoint
answers with a document instead of JSON, so it is deliberately left out of the
OpenAPI document (`include_in_schema=False`) and out of the generated frontend client,
which describe the JSON contract alone. The ticket page links to it; open it in a browser.

`404` when the ticket has no brief, and also when the row points at a file that is no
longer there — `BRIEFS_DIR` is an ordinary directory that can be emptied, and a brief with
no document behind it is the same to a reader as never having been briefed.

```bash
curl -s http://localhost:8000/api/tickets/1/brief -o brief.html
```

#### `POST /api/tickets/import`

Imports the Linear issues that a list of URLs points to. Use it for issues the header's
import does not take: issues in triage, issues that are completed or canceled, or issues
assigned to another person. The issue's state and assignee are not checked. The rules are
the same as for the header's import: a new ticket gets tags and a `new_ticket` alert, and
a hand-made ticket with the same identifier is adopted.

Body: `{"urls": ["https://linear.app/avantos/issue/CON-9/...", ...]}`. Three more keys are
optional. The first two go together:

- `automations` turns on schedules for the tickets that this call makes. It is
  `{pr_triage?, explain_diff?}`, each a boolean (see "Scheduling automations per
  ticket"). `true` makes the ticket with that schedule on, at its default `cron`. A key
  that is `false`, or that you do not give, stays off. There is no `ticket_brief` key,
  because a brief has no schedule. The schedules are set in the same transaction as the
  ticket. Each schedule that is turned on writes a `field_change` entry on the timeline of
  the new ticket, for example `human turned on PR comment triage (*/10 * * * *)`. A ticket
  that is `adopted` or that `exists` keeps the schedules it has.
- `actor_session_id` is the actor for those timeline entries. It is necessary when
  `automations` gives a key (`422` without it, `400 unknown actor` for a session that is
  not registered).
- `working_directory` is the directory where the sessions for the new tickets run (see
  "Working directory"). It must be an absolute path to a directory on this machine. A
  leading `~` is expanded. If the path is not a directory, the call answers `400` and
  Linear is not asked. If you give no path, or a blank one, the sessions run in the
  `REPO_DIRS` checkout. A ticket that is `adopted` or that `exists` keeps the directory it
  has. No timeline entry is written.

The response has one result for each different URL, in the order you sent them. A URL that you send two times
gets one result. Each result is `{url, outcome, ticket_id, message}`, and `outcome` is one
of:

| `outcome` | Meaning | `ticket_id` |
|---|---|---|
| `imported` | A new ticket was made. | The new ticket. |
| `adopted` | A hand-made ticket for this issue got its Linear link. | That ticket. |
| `exists` | A ticket for this issue already exists. Nothing changed. | That ticket. |
| `invalid_url` | The URL has no `/issue/<IDENTIFIER>` in it. Linear was not asked. | `null` |
| `not_found` | Linear has no issue with that identifier. | `null` |

`400` when `LINEAR_API_KEY` is not set, or when `working_directory` is not a directory.
`502` when Linear cannot be reached or rejects the request. The call then imports nothing, also for the URLs before the failure, so you can
send the same list again.

```bash
curl -s -X POST http://localhost:8000/api/tickets/import -H 'Content-Type: application/json' \
  -d '{"urls": ["https://linear.app/avantos/issue/CON-9/retry-the-webhook"]}'
```

To import one issue with its comment triage on from the start:

```bash
curl -s -X POST http://localhost:8000/api/tickets/import -H 'Content-Type: application/json' \
  -d '{"urls": ["https://linear.app/avantos/issue/CON-9/retry-the-webhook"],
       "automations": {"pr_triage": true}, "actor_session_id": "human"}'
```

To import one issue and run its sessions in a worktree:

```bash
curl -s -X POST http://localhost:8000/api/tickets/import -H 'Content-Type: application/json' \
  -d '{"urls": ["https://linear.app/avantos/issue/CON-9/retry-the-webhook"],
       "working_directory": "~/Documents/work/Jobs/avantos/code/worktrees/1_lint"}'
```

#### `GET /api/worktrees`

Lists the directories that "Import ticket" offers for a working directory. The list is
read from disk on each call, so a new worktree or a branch change shows immediately.

```json
{
  "default_directory": "/home/brendon/Documents/work/Jobs/avantos/code/worktrees/0_main",
  "worktrees": [
    {"name": "0_main", "path": "/home/brendon/Documents/work/Jobs/avantos/code/worktrees/0_main", "branch": "main"},
    {"name": "1_lint", "path": "/home/brendon/Documents/work/Jobs/avantos/code/worktrees/1_lint", "branch": "con-2825-lint"}
  ]
}
```

`worktrees` has each subdirectory of `WORKTREES_DIR` with a name that starts with a
number, sorted by that number. `branch` is `null` when `HEAD` is detached or when the
directory is not a git checkout. `default_directory` is `DEFAULT_WORKING_DIRECTORY`.

### Tasks

A task is one small piece of a ticket's work: "write the migration", "expose the endpoint".
A ticket has any number of tasks; a task belongs to exactly one ticket and is deleted with
it. Tasks are not tickets: they have no status, priority, tags or flag, only a `state`.

Two response shapes. `Task` is what `TicketDetail.tasks` and `GET /api/tickets/{id}/tasks`
carry:

```
id, ticket_id, title, description, state, depends_on, blocked_by, created_at, updated_at
```

`TaskDetail` is `Task` plus `history`, and is what every task mutation returns. Each history
entry has the same flat shape as a timeline entry, with states instead of statuses:

```
id, kind, actor {session_id, name, directory}, body, created_at, from_state, to_state, reason
```

`kind` is `state_change` or `field_change`; fields that do not apply are `null`. `state` is
one of `todo` (default), `in_progress`, `done`, `cancelled`.

**Dependencies.** `depends_on` is the list of task ids this task waits on, always sorted and
de-duplicated. `blocked_by` is the subset of `depends_on` whose state is not `done` or
`cancelled`; a `todo` task with an empty `blocked_by` is ready to start. Dependencies are
advisory: the server does not stop you finishing a task whose dependencies are still open.
What it does enforce is that the tasks on a ticket form a DAG:

| Body | When |
|---|---|
| `{"detail": "unknown dependency"}` | An id in `depends_on` is not a task on this ticket (including a task on another ticket). |
| `{"detail": "a task cannot depend on itself"}` | `depends_on` contains the task's own id. |
| `{"detail": "dependencies would form a cycle"}` | Some task in `depends_on` already depends, directly or through others, on this task. |

All three are `400`, checked after the actor check. `PATCH` replaces the whole list, so to
reverse an edge `b -> a` into `a -> b`, clear `b` first and then point `a` at `b`.

Every task mutation bumps the ticket's `updated_at` (A8: task activity is ticket activity)
but writes nothing to the ticket's `timeline`; the record lives in the task's `history`.

#### `POST /api/tickets/{id}/tasks`

Create a task on the ticket. Body: `title` (required, stripped, non-empty), `description`
(default `""`), `depends_on` (default `[]`), `actor_session_id` (required). Returns `201` with
`TaskDetail`. The state cannot be set here; use the state endpoint.

```bash
curl -s -X POST http://localhost:8000/api/tickets/1/tasks -H 'Content-Type: application/json' \
  -d '{"title":"Write the migration","actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'

curl -s -X POST http://localhost:8000/api/tickets/1/tasks -H 'Content-Type: application/json' \
  -d '{"title":"Expose the endpoint","depends_on":[1],"actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 2,
  "ticket_id": 1,
  "title": "Expose the endpoint",
  "description": "",
  "state": "todo",
  "depends_on": [1],
  "blocked_by": [1],
  "created_at": "2026-09-16T03:10:12.418Z",
  "updated_at": "2026-09-16T03:10:12.418Z",
  "history": []
}
```

#### `GET /api/tickets/{id}/tasks`

The ticket's tasks as `Task[]`, oldest first. The same rows as `TicketDetail.tasks`. Unknown
ticket returns `404`.

#### `GET /api/tasks/{task_id}`

One task as `TaskDetail`. Unknown id returns `404`.

#### `PATCH /api/tasks/{task_id}`

Edit fields. Body: any of `title`, `description`, `depends_on`, plus `actor_session_id`
(required). Same rules as the ticket PATCH: per-key replace, omitted keys untouched,
`depends_on` replaces the whole list (`[]` clears it). No task field is nullable, so `null`
on any of them is `422`. One `field_change` history entry is written per field that actually
changed, with the ticket's body copy (`<name> changed depends_on from 1 to 1, 3`,
`<name> changed description`). A PATCH that changes nothing writes nothing.

```bash
curl -s -X PATCH http://localhost:8000/api/tasks/2 -H 'Content-Type: application/json' \
  -d '{"depends_on":[1,3],"actor_session_id":"human"}'
```

#### `POST /api/tasks/{task_id}/state`

Set the state. Body: `state` (one of the four names; anything else is `422`), `reason`
(optional; blank becomes `null`), `actor_session_id` (required). Writes a `state_change`
entry with body `<name> changed state from <old> to <new>`. Setting the state a task already
has returns `200` and writes nothing.

```bash
curl -s -X POST http://localhost:8000/api/tasks/1/state -H 'Content-Type: application/json' \
  -d '{"state":"done","reason":"Migration applied on staging","actor_session_id":"0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f"}'
```

```json
{
  "id": 1,
  "ticket_id": 1,
  "title": "Write the migration",
  "state": "done",
  "depends_on": [],
  "blocked_by": [],
  "history": [
    {
      "id": 1,
      "kind": "state_change",
      "actor": { "session_id": "0f2c7e1a-3b4d-4c5e-9f60-7a8b9c0d1e2f", "name": "sunny-crane", "directory": "/home/me/code/avantos" },
      "body": "sunny-crane changed state from todo to done",
      "created_at": "2026-09-16T03:12:40.902Z",
      "from_state": "todo",
      "to_state": "done",
      "reason": "Migration applied on staging"
    }
  ],
  "...": "..."
}
```

After this, `GET /api/tasks/2` shows `"blocked_by": []` while `depends_on` still lists `1`.

The detail page lists a ticket's tasks under "Tasks" with a state chip, a `blocked` badge, and
a per-task state select. Clicking a task's title shows its history. The "New task" form takes
a title and, once the ticket has tasks, a multi-select of dependencies.

### Crons

One `CronRun` row is one run (see "Crons"). The `CronRun` shape:

```
id, status, trigger, kind, ticket_id, automation, summary, error, pid, started_at,
created_at, finished_at
```

`status` is `running`, `finished`, or `failed`. `trigger` is `api` or `command`. `kind` is
`scheduled`, `import` or `on_demand`. A scheduled run's `summary` reads like
`1 explanation, 1 triage`, and an import's like `2 tickets, 3 pull requests`. `ticket_id`
and `automation` say what an `on_demand` run was asked to do, and are `null` for the other
kinds. `automation` is an automation (`ticket_brief`, `pr_triage`, `explain_diff`) or a
ticket check (`requirements`, `questions`). `summary` and `error` are `""` until there is
something to say; `pid` is the detached worker's process id, `null` for a run started by
the command in the foreground. `finished_at` is `null` while the run is in flight.

#### `POST /api/crons/tick`

The clock. A system cron line calls it every minute (see "Scheduling it"). No body. The
answer is one of these, checked in this order:

- `200` with the scheduled run already in flight, when there is one. No second worker
  starts. What fell due in the meantime stays due for the next tick.
- `204` with no body, and no run recorded, when no schedule is due and no commit range is
  pending.
- `202` with a new `CronRun` (`kind: "scheduled"`) that is already `running` and whose
  worker has been started.

The same tick also starts the nightly rebase when its global schedule is due (see
"Rebasing open PRs onto main"). That run is a different kind, so it starts next to a
scheduled run. When the tick did nothing for the scheduled kind, the answer is the
rebase run instead (`202` when started, `200` when one was already in flight), and only
when neither has anything is it `204`. A rebase slot more than two hours old is not run;
the schedule moves to its next slot.

An import in flight does not stop it.

```bash
curl -s -X POST http://localhost:8000/api/crons/tick
```

```json
{
  "id": 1,
  "status": "running",
  "trigger": "api",
  "kind": "scheduled",
  "ticket_id": null,
  "automation": null,
  "summary": "",
  "error": "",
  "pid": 48213,
  "started_at": "2026-09-17T09:15:00.412Z",
  "created_at": "2026-09-17T09:15:00.412Z",
  "finished_at": null
}
```

Once the worker is done the run reads:

```json
{
  "id": 1,
  "status": "finished",
  "summary": "1 triage",
  "finished_at": "2026-09-17T09:18:44.905Z",
  "...": "..."
}
```

#### `POST /api/crons/import`

Start an import (see "Crons"). The "Import" button in the header calls it. No body.
Returns `202` with a `CronRun` (`kind: "import"`) that is already `running` and whose
worker has been started, or `200` with the import already in flight when there is one.
The `200` is not an error: the caller joins that run, and no second worker is launched. A
scheduled run in flight does not stop it.

```bash
curl -s -X POST http://localhost:8000/api/crons/import
```

```json
{
  "id": 2,
  "status": "running",
  "trigger": "api",
  "kind": "import",
  "ticket_id": null,
  "automation": null,
  "summary": "",
  "error": "",
  "pid": 48390,
  "started_at": "2026-09-17T09:20:03.118Z",
  "created_at": "2026-09-17T09:20:03.118Z",
  "finished_at": null
}
```

A second call while that run is in flight answers `200` with the same row. Once the worker
is done the run reads:

```json
{
  "id": 2,
  "status": "finished",
  "summary": "2 tickets, 3 pull requests",
  "finished_at": "2026-09-17T09:20:41.502Z",
  "...": "..."
}
```

#### `GET /api/crons/summary`

Whether an import is running, and the latest import whatever its state. The header reads
this. Scheduled and on-demand runs are not counted here: a scheduled run starts whenever a
schedule falls due, and would hide the import.

```bash
curl -s http://localhost:8000/api/crons/summary
```

```json
{
  "running": false,
  "last_run": {
    "id": 2,
    "status": "finished",
    "trigger": "api",
    "kind": "import",
    "ticket_id": null,
    "automation": null,
    "summary": "2 tickets, 3 pull requests",
    "error": "",
    "pid": 48390,
    "started_at": "2026-09-17T09:20:03.118Z",
    "created_at": "2026-09-17T09:20:03.118Z",
    "finished_at": "2026-09-17T09:20:41.502Z"
  }
}
```

`last_run` is `null` before the first import.

#### `GET /api/crons/runs`

Every run of every kind as `CronRun[]`, newest first.

#### `GET /api/crons/runs/{id}`

One run as `CronRun`. Unknown id returns `404`.

### Automations

Global automations are about all your work, not one ticket. Today there is one,
`rebase_prs` (see "Rebasing open PRs onto main").

#### `GET /api/automations`

A list of `GlobalAutomation`. `next_runs` is the next three slots (UTC), empty while
`enabled` is false. `last_run` is the newest `CronRun` of kind `rebase_prs`, whoever
started it; `running` says whether one is in flight.

```json
[
  {
    "automation": "rebase_prs",
    "label": "Rebase open PRs onto main",
    "description": "Rebases each of your open pull requests onto the newest main, ...",
    "enabled": true,
    "cron": "0 3 * * *",
    "next_runs": ["2026-12-02T08:00:00Z", "2026-12-03T08:00:00Z", "2026-12-04T08:00:00Z"],
    "last_run": null,
    "running": false
  }
]
```

#### `PATCH /api/automations/{automation}`

Body `GlobalAutomationIn`: `{"enabled": true}`, `{"cron": "0 4 * * 1-5"}`, or both. A key
left out is kept; `null` is refused with `422`. A `cron` that cannot be scheduled answers
`422` with the reason, as on a ticket's schedule. Turning it on, or changing `cron`, makes
it wait for its next slot from now; turning it off clears the slot. The answer is the
`GlobalAutomation`.

#### `POST /api/automations/{automation}/run`

Runs it now, also when it is off, and does not move the schedule. `202` with the new
`CronRun` (`kind: "rebase_prs"`), or `200` with the run already in flight. A detached
worker does the work, as for an import.

### Alerts

An alert is something that happened while nobody was watching and wants a person to look
at it. The `Alert` shape:

```
id, kind, message, ticket, session, pull_request, cron_run_id, viewed_at, hidden_at, created_at
```

`kind` is one of:

| Kind | Raised when |
|---|---|
| `new_ticket` | The import created a ticket from a Linear issue. |
| `pr_triaged` | A triage session judged a PR's comments; its ticket is now blocked and flagged. |
| `pr_unlinked` | A PR names no ticket this app knows. Raised once, not again until it is hidden. |
| `cron_error` | A step was skipped for missing config, a step raised, a spawned session failed, or a run was abandoned by its worker. |
| `pr_rebase_failed` | The nightly rebase could not bring a PR up to date with `main`: the session failed or timed out, or the branch on GitHub still does not contain `main` afterwards. Quotes the session's note, and links the PR row when there is one. |

Every link is nullable, because an alert is about the event and not about any one row.
`ticket` is `{id, title}`; `pull_request` is `{id, number}`; `session` is the full `Actor`
(`{session_id, name, directory}`), so the alerts page can offer to resume the transcript
that produced the alert.

#### `GET /api/alerts`

Alerts newest first. By default the visible ones, viewed or not, so the page is also a log
of recent notifications. `?hidden=true` returns only the hidden ones instead. Nothing is
ever deleted.

```bash
curl -s http://localhost:8000/api/alerts
curl -s 'http://localhost:8000/api/alerts?hidden=true'
```

```json
[
  {
    "id": 4,
    "kind": "pr_triaged",
    "message": "PR #123 triaged: 3 comments judged, waiting on a human review",
    "ticket": { "id": 1, "title": "Fix login redirect" },
    "session": {
      "session_id": "3a7f1d02-9c44-4a11-b0e6-2d5c8f31aa90",
      "name": "neat-finch",
      "directory": "/home/me/code/avantos"
    },
    "pull_request": { "id": 2, "number": 123 },
    "cron_run_id": 1,
    "viewed_at": null,
    "hidden_at": null,
    "created_at": "2026-09-17T09:18:41.377Z"
  },
  {
    "id": 3,
    "kind": "cron_error",
    "message": "Skipped write ticket briefs: set BRIEFS_DIR.",
    "ticket": null,
    "session": null,
    "pull_request": null,
    "cron_run_id": 3,
    "viewed_at": null,
    "hidden_at": null,
    "created_at": "2026-09-17T09:15:02.008Z"
  }
]
```

#### `GET /api/alerts/summary`

How many visible alerts nobody has viewed yet. The sidebar badge reads this.

```bash
curl -s http://localhost:8000/api/alerts/summary
```

```json
{ "unviewed_count": 2 }
```

#### `POST /api/alerts/view-all`

Mark every unviewed alert as viewed: the page's "Mark all viewed" button. The alerts stay
in the list; only the badge clears. `?up_to_id=` is the newest alert on screen, so an alert
a cron raised after the page loaded stays unviewed. Already viewed alerts keep their first
`viewed_at`. Returns `{ "viewed_count": n }`.

```bash
curl -s -X POST 'http://localhost:8000/api/alerts/view-all?up_to_id=4'
```

#### `POST /api/alerts/{id}/hide`

Move an alert to the hidden list. Hiding also marks it viewed. No body. Returns `200` with
the `Alert`. Hiding an alert that is already hidden is a no-op: still `200`, and
`hidden_at` keeps the moment the first call wrote. Unknown id returns `404`.

```bash
curl -s -X POST http://localhost:8000/api/alerts/4/hide
```

### Pull requests

A `PullRequest` row is a cache of what GitHub last said, keyed by the identity GitHub
itself uses, `(repo, number)`. The `PullRequestItem` shape:

```
id, repo, number, url, title, branch, head_sha, state, author, ticket_id, comment_count,
last_triage_session, last_pushed_at, explanation
```

`state` is lower-cased on the way in (`open`, `merged`, `closed`), so it reads like every
other state in this API. `ticket_id` is `null` until an import or a human links the PR.
`comment_count` is how much has been said across GitHub's three comment feeds.
`last_triage_session` is the full `Actor` of the session that last triaged the comments, or
`null`, so the row can name it and offer to resume it. `last_pushed_at` is the newest
committer date on the branch, which stands in for the push time GitHub no longer reports
(see "Explaining PR diffs"); `null` until an import read the commits.
`explanation` is `{head_sha, updated_at, session}` for the latest explanation, or
`null`: `head_sha` is the commit it explains, so an explanation whose `head_sha` is not the
PR's own is out of date, and `session` is the full `Actor` that wrote it (`null` once that
session row is gone).

A PR has no schedule of its own. Its ticket's `pr_triage` and `explain_diff` schedules
decide when the clock triages and explains it (see "Scheduling automations per ticket"). A
PR with no ticket is never triaged or explained by the clock.

#### `GET /api/pull-requests`

Every PR as `PullRequestItem[]`, grouped by repo, highest number first.

```bash
curl -s http://localhost:8000/api/pull-requests
```

```json
[
  {
    "id": 2,
    "repo": "mosaic-avantos/avantos",
    "number": 123,
    "url": "https://github.com/mosaic-avantos/avantos/pull/123",
    "title": "[CON-7] Keep the task id on handoff dispatch",
    "branch": "brendonkeirle/con-7-handoff",
    "head_sha": "9f1c2ae6d3b74c0f8ab21d5e7c4a90b3d6e81f42",
    "state": "open",
    "author": "Brendonk13",
    "ticket_id": 1,
    "comment_count": 6,
    "last_triage_session": {
      "session_id": "3a7f1d02-9c44-4a11-b0e6-2d5c8f31aa90",
      "name": "neat-finch",
      "directory": "/home/me/code/avantos"
    },
    "last_pushed_at": "2026-09-17T08:52:10Z",
    "explanation": {
      "head_sha": "9f1c2ae6d3b74c0f8ab21d5e7c4a90b3d6e81f42",
      "updated_at": "2026-09-17T09:04:31.220Z",
      "session": {
        "session_id": "b81e40c7-2f5a-4d9e-8c13-6a0f27d9e5b4",
        "name": "quiet-heron",
        "directory": "/home/me/code/avantos"
      }
    }
  }
]
```

#### `GET /api/pull-requests/{id}`

One PR as `PullRequestItem`. Unknown id returns `404`.

#### `PATCH /api/pull-requests/{id}`

Say which ticket a PR is work on, when the identifier match could not. Body: `ticket_id`
(required) and `actor_session_id` (required). Returns `200` with the `PullRequestItem`.

The match only fires when a branch, title, or body names a ticket this app already holds,
so a branch cut before its ticket existed arrives unlinked and stays that way until
somebody finishes the job here. Linking writes one `field_change` entry on the ticket's
timeline — the same entry an import writes, only with your actor on it. Asking for the link
the PR already has writes nothing.

Checks run `404` (no such PR) → `400` (unknown actor) → `400 {"detail": "unknown ticket"}`.

```bash
curl -s -X PATCH http://localhost:8000/api/pull-requests/2 -H 'Content-Type: application/json' \
  -d '{"ticket_id":1,"actor_session_id":"human"}'
```

#### `GET /api/pull-requests/{id}/explanation`

The HTML explanation a `diff_explanation` session wrote for this PR, served as
`text/html; charset=utf-8`. Like `GET /api/tickets/{id}/brief`, it is left out of the
OpenAPI document and the generated client. `404` when the PR has no explanation, and also
when the row points at a file that is no longer there.

```bash
curl -s http://localhost:8000/api/pull-requests/2/explanation -o explanation.html
```

### Errors

| Code | When | Body |
|---|---|---|
| `422` | Body fails validation (missing field; empty or whitespace-only `title`/`reason`/`body`/`status`; `status` over 100 chars; `null` on a non-nullable PATCH field; bad `priority`, `state`, `sort`, or `order`; a `cron` on `PATCH /api/tickets/{id}/automations` that cannot be scheduled). | `{"detail": [ ...pydantic errors... ]}` (a list) |
| `422` | `PUT /api/sessions/{id}` with a reserved id: `human` or `cron`. No session may claim either name. | `{"detail": "session_id 'cron' is reserved"}` (a string) |
| `404` | Ticket id does not exist. | `{"detail": "Not Found: No Ticket matches the given query."}` (`DEBUG=True` form) |
| `404` | Task id does not exist. | `{"detail": "Not Found: No Task matches the given query."}` (`DEBUG=True` form) |
| `404` | Cron run, alert, or pull request id does not exist. | `{"detail": "Not Found: No CronRun matches the given query."}` (`DEBUG=True` form) |
| `404` | The ticket has no brief. | `{"detail": "Not Found: No TicketBrief matches the given query."}` (`DEBUG=True` form) |
| `404` | The ticket has a brief but the file it points at cannot be read. | `{"detail": "no brief for this ticket"}` |
| `404` | The PR has no explanation. | `{"detail": "Not Found: No DiffExplanation matches the given query."}` (`DEBUG=True` form) |
| `404` | The PR has an explanation but the file it points at cannot be read. | `{"detail": "no explanation for this pull request"}` |
| `400` | `actor_session_id` is not a registered session and not `human` or `cron`. | `{"detail": "unknown actor"}` |
| `400` | `ticket_id` on `PATCH /api/pull-requests/{id}` names no ticket. | `{"detail": "unknown ticket"}` |
| `400` | `parent_id` names no ticket, or breaks the one-level rule (see "Sub-tickets"). | `{"detail": "unknown parent"}` and three others |
| `400` | `depends_on` names a task off this ticket, the task itself, or would close a cycle (see "Tasks"). | `{"detail": "unknown dependency"}` and two others |

The checks run in that order, so a bad body on a missing ticket is `422`, and an unknown
actor on a missing ticket is `404`.

## Project layout

```
task-tracking/
  Makefile                      # install, dev, test, gen-api, check-contract, e2e
  PLAN.md                       # the TDD build plan
  docs/ARCHITECT_MEMO.md        # binding amendments A1-A26 to the plan
  .github/workflows/ci.yml      # backend, frontend, contract, e2e jobs
  backend/                      # Django 6 + django-ninja + SQLite, managed by uv
    manage.py
    .env.example                # copy to .env; every cron setting lives here
    var/                        # gitignored: worker logs, triage analyses, diff explanations, rebase worktrees (CRON_WORK_DIR)
    config/settings.py, urls.py # api mounted at /api
    tracker/
      models.py                 # Ticket, AutomationSchedule, Tag, Status, Session, TimelineEntry,
                                # Task, TaskDependency, TaskHistoryEntry, CronRun, Alert,
                                # TicketBrief, PullRequest,
                                # DiffExplanation, PRComment, Requirement, RequirementCheck,
                                # Question, QuestionAnswer
      schemas.py                # request/response schemas (the OpenAPI source of truth)
      api/tickets.py, sessions.py, statuses.py, tasks.py, crons.py, alerts.py, pull_requests.py,
        automations.py (the global automations)
      services/actors.py, tags.py, names.py, tasks.py (DAG checks), changes.py,
        tickets.py, sessions.py, crons.py, briefs.py, pull_requests.py, triage.py,
        diff_explanations.py, automations.py (the per-ticket schedules and what is due),
        ticket_checks.py (requirements, questions and the sessions asked about them),
        global_automations.py (the global schedules), rebase_prs.py (the nightly rebase)
      integrations/             # the wire: linear.py, github.py, git.py, claude_runner.py, processes.py
      management/commands/run_cron.py
      migrations/               # 0007 seeds the ten built-in statuses; 0016 adds the cron models;
                                # 0017 adds run kinds, PR last push and diff explanations;
                                # 0020 adds the per-ticket automation switches;
                                # 0024 adds requirements, questions and their history;
                                # 0025 replaces the switches and the PR explain interval with
                                # per-ticket schedules, and renames the run kinds
      tests/                    # pytest, HTTP through ninja's TestClient
  frontend/                     # Vite + React 19 + TypeScript + Tailwind + shadcn, managed by pnpm
    openapi.json                # exported from the backend by make gen-api (gitignored)
    e2e/                        # Playwright smoke test
    src/
      api/schema.d.ts           # GENERATED from openapi.json, never hand-edited
      api/client.ts             # openapi-fetch client typed by schema.d.ts
      api/hooks/                # react-query hooks, one file per resource
      components/layout/        # AppShell, Sidebar (badges from /api/tickets/summary and /api/alerts/summary)
      components/tickets/       # TicketBadges, StatusFilter, TaskList, PullRequestList,
                                # PullRequestCommits, TicketAutomations, AutomationCheckboxes,
                                # ImportTicket, TicketRequirements, TicketQuestions,
                                # TicketCheckRun (their run button and meta line), RunStatus
      components/crons/         # ImportButton
      components/sessions/      # ResumeSessionButton
      pages/                    # TicketListPage, TicketDetailPage, SessionsPage, AlertsPage
      test/                     # Vitest setup, MSW server and handlers
```

### Type flow

The backend schemas are the single source of truth for API types. Nothing on the frontend
is typed by hand.

```
backend/tracker/schemas.py
  -> make gen-api
     1. uv run python manage.py export_openapi_schema --api tracker.api.api
          --output ../frontend/openapi.json          (no server needed)
     2. pnpm gen:api  ==  openapi-typescript openapi.json -o src/api/schema.d.ts
  -> frontend/src/api/schema.d.ts   (committed; generated; never hand-edited)
  -> frontend/src/api/client.ts     (openapi-fetch, fully typed)
  -> frontend/src/api/hooks/*.ts    (react-query)
```

`frontend/openapi.json` is gitignored. `frontend/src/api/schema.d.ts` is committed.
After any backend change that touches a schema or endpoint, run `make gen-api` and commit
the regenerated `schema.d.ts`. `make check-contract` does the same generation and then
`git diff --exit-code frontend/src/api/schema.d.ts`; CI runs it and fails the build if
the committed file is stale.
