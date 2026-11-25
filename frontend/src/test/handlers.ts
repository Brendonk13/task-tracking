import { http, HttpResponse } from "msw"
import type { components } from "@/api/schema.d.ts"
import { server } from "./msw"

type TicketsSummary = components["schemas"]["TicketsSummary"]
type AlertsSummary = components["schemas"]["AlertsSummary"]
type TicketListItem = components["schemas"]["TicketListItem"]
type StatusItem = components["schemas"]["StatusItem"]
type TicketDetail = components["schemas"]["TicketDetail"]
type TimelineEntry = components["schemas"]["TimelineEntry"]
type Actor = components["schemas"]["Actor"]
type CommentIn = components["schemas"]["CommentIn"]
type StatusChangeIn = components["schemas"]["StatusChangeIn"]
type NeedsHumanEyesIn = components["schemas"]["NeedsHumanEyesIn"]
type TicketAutomations = components["schemas"]["TicketAutomations"]
type TicketAutomationsIn = components["schemas"]["TicketAutomationsIn"]
type Task = components["schemas"]["Task"]
type TaskDetail = components["schemas"]["TaskDetail"]
type TaskHistoryEntry = components["schemas"]["TaskHistoryEntry"]
type TaskCreate = components["schemas"]["TaskCreate"]
type TaskStateIn = components["schemas"]["TaskStateIn"]
type Alert = components["schemas"]["Alert"]
type CronRun = components["schemas"]["CronRun"]
type CronsSummary = components["schemas"]["CronsSummary"]
type PullRequestItem = components["schemas"]["PullRequestItem"]
type ExplainDiffIn = components["schemas"]["ExplainDiffIn"]
type PullRequestCommitItem = components["schemas"]["PullRequestCommitItem"]
type CommitRangeExplanation = components["schemas"]["CommitRangeExplanation"]
type CommitRangeExplanationIn = components["schemas"]["CommitRangeExplanationIn"]

/** The ten built-in statuses, in the canonical order `GET /api/statuses` returns them. */
export const BUILT_IN_STATUSES: StatusItem[] = [
  "blocked",
  "needs-help",
  "planning",
  "implementing-plan",
  "diagnosing-ticket",
  "needs-clarification",
  "ready-for-pr",
  "merged",
  "tested-in-cloud",
  "done",
].map((name) => ({ name, is_builtin: true }))

let nextTicketId = 1

/** Builds a `TicketListItem` with sensible defaults; ids auto-increment per test file. */
export function makeTicket(overrides: Partial<TicketListItem> = {}): TicketListItem {
  const id = overrides.id ?? nextTicketId++
  return {
    id,
    title: `Ticket ${id}`,
    priority: "none",
    status: null,
    needs_human_eyes: false,
    project: null,
    labels: [],
    linear_url: null,
    linear_identifier: null,
    linear_state_name: "",
    linear_state_type: "",
    automations: { ticket_brief: true, pr_triage: true, explain_diff: true },
    parent_id: null,
    created_at: "2026-09-12T10:00:00Z",
    updated_at: "2026-09-12T10:00:00Z",
    ...overrides,
  }
}

let nextEntryId = 1

/**
 * Builds a `TimelineEntry` (A2: one flat schema, inapplicable fields `null`).
 * Defaults to a comment by the session `cool-willow`; ids auto-increment per test file.
 */
export function makeTimelineEntry(overrides: Partial<TimelineEntry> = {}): TimelineEntry {
  const id = overrides.id ?? nextEntryId++
  return {
    id,
    kind: "comment",
    actor: { session_id: "sess-1", name: "cool-willow", directory: "/home/dev/app" },
    body: `Comment ${id}`,
    created_at: "2026-09-12T10:00:00Z",
    from_status: null,
    to_status: null,
    reason: null,
    ...overrides,
  }
}

let nextTaskId = 1

/** Builds a `Task` in state `todo` with no dependencies; ids auto-increment per test file. */
export function makeTask(overrides: Partial<Task> = {}): Task {
  const id = overrides.id ?? nextTaskId++
  return {
    id,
    ticket_id: 1,
    title: `Task ${id}`,
    description: "",
    state: "todo",
    depends_on: [],
    blocked_by: [],
    created_at: "2026-09-12T10:00:00Z",
    updated_at: "2026-09-12T10:00:00Z",
    ...overrides,
  }
}

let nextTaskHistoryId = 1

/** Builds a `TaskHistoryEntry`; defaults to a state change by the session `cool-willow`. */
export function makeTaskHistoryEntry(overrides: Partial<TaskHistoryEntry> = {}): TaskHistoryEntry {
  const id = overrides.id ?? nextTaskHistoryId++
  return {
    id,
    kind: "state_change",
    actor: { session_id: "sess-1", name: "cool-willow", directory: "/home/dev/app" },
    body: "cool-willow changed state from todo to in_progress",
    created_at: "2026-09-12T10:00:00Z",
    from_state: "todo",
    to_state: "in_progress",
    reason: null,
    ...overrides,
  }
}

/** Builds a `TaskDetail` on top of `makeTask` defaults, with an empty history. */
export function makeTaskDetail(overrides: Partial<TaskDetail> = {}): TaskDetail {
  const { history = [], ...taskOverrides } = overrides
  return { ...makeTask(taskOverrides), history }
}

/**
 * Builds a `TicketDetail` on top of `makeTicket` defaults, with an empty description,
 * timeline and task list, and no parent or sub-tickets.
 */
export function makeTicketDetail(overrides: Partial<TicketDetail> = {}): TicketDetail {
  const {
    description = "",
    timeline = [],
    parent = null,
    children = [],
    tasks = [],
    brief = null,
    pull_requests = [],
    ...listOverrides
  } = overrides
  return {
    ...makeTicket(listOverrides),
    description,
    timeline,
    parent,
    children,
    tasks,
    brief,
    pull_requests,
  }
}

/** What each automation is called in a timeline sentence, the way the backend words it. */
const AUTOMATION_SENTENCE_LABEL: Record<keyof TicketAutomations, string> = {
  ticket_brief: "ticket briefs",
  pr_triage: "PR comment triage",
  explain_diff: "diff explanations",
}

/** The reserved human actor (memo A1). */
export const HUMAN_ACTOR: Actor = { session_id: "human", name: "human", directory: null }

/**
 * Stateful handlers for one ticket's detail page: `GET /api/tickets/:id` plus the
 * mutations the page can perform. Each mutation records its parsed JSON body, applies
 * the change to the in-memory detail, and returns the updated `TicketDetail` (A3);
 * later GETs return the same updated detail. So a page may either use the mutation
 * response or invalidate and refetch — both see the new state.
 *
 * Usage: `const ticket = statefulTicketDetail(detail); server.use(...ticket.handlers)`.
 */
export function statefulTicketDetail(initial: TicketDetail) {
  let detail = initial
  let clock = 0
  const commentRequests: CommentIn[] = []
  const statusRequests: StatusChangeIn[] = []
  const flagRequests: NeedsHumanEyesIn[] = []
  const automationRequests: TicketAutomationsIn[] = []
  const taskRequests: TaskCreate[] = []
  const taskStateRequests: { taskId: number; body: TaskStateIn }[] = []
  /** Per-task history, keyed by task id; `GET /api/tasks/:id` joins it onto the embedded task. */
  const taskHistory = new Map<number, TaskHistoryEntry[]>()
  /** Custom statuses this "server" has seen, in first-use order (A13 lists them sorted). */
  const customStatuses: string[] = []

  const rememberCustom = (name: string) => {
    if (!BUILT_IN_STATUSES.some((s) => s.name === name) && !customStatuses.includes(name)) {
      customStatuses.push(name)
    }
  }

  /** Applies a status change by `actor`; returns false when it is a no-op (same status). */
  const applyStatus = (status: string, reason: string, actor: Actor): boolean => {
    const from = detail.status
    if (from === status) return false
    rememberCustom(status)
    const entry = makeTimelineEntry({
      kind: "status_change",
      actor,
      body:
        from === null
          ? `${actor.name} set status to ${status}`
          : `${actor.name} changed status from ${from} to ${status}`,
      from_status: from,
      to_status: status,
      reason,
      created_at: nextCreatedAt(),
    })
    detail = { ...detail, status, timeline: [...detail.timeline, entry], updated_at: entry.created_at }
    return true
  }

  const nextCreatedAt = () => {
    clock += 1
    return `2026-09-13T12:${String(clock).padStart(2, "0")}:00Z`
  }

  const FINISHED: Task["state"][] = ["done", "cancelled"]
  /** Recomputes every task's `blocked_by` from the current states, like the backend does. */
  const withBlockedBy = (tasks: Task[]): Task[] => {
    const stateOf = new Map(tasks.map((t) => [t.id, t.state]))
    return tasks.map((t) => ({
      ...t,
      blocked_by: t.depends_on.filter((id) => !FINISHED.includes(stateOf.get(id) ?? "todo")),
    }))
  }
  const taskDetail = (task: Task): TaskDetail => ({ ...task, history: taskHistory.get(task.id) ?? [] })

  const handlers = [
    http.get(`/api/tickets/${initial.id}`, () => HttpResponse.json(detail)),
    http.post(`/api/tickets/${initial.id}/tasks`, async ({ request }) => {
      const body = (await request.json()) as TaskCreate
      taskRequests.push(body)
      const task = makeTask({
        ticket_id: initial.id,
        title: body.title,
        description: body.description ?? "",
        depends_on: [...(body.depends_on ?? [])].sort((a, b) => a - b),
        created_at: nextCreatedAt(),
      })
      const tasks = withBlockedBy([...detail.tasks, task])
      detail = { ...detail, tasks, updated_at: task.created_at }
      return HttpResponse.json(taskDetail(tasks[tasks.length - 1]!), { status: 201 })
    }),
    http.get("/api/tasks/:id", ({ params }) => {
      const task = detail.tasks.find((t) => t.id === Number(params.id))
      if (task === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      return HttpResponse.json(taskDetail(task))
    }),
    http.post("/api/tasks/:id/state", async ({ params, request }) => {
      const taskId = Number(params.id)
      const body = (await request.json()) as TaskStateIn
      taskStateRequests.push({ taskId, body })
      const task = detail.tasks.find((t) => t.id === taskId)
      if (task === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      if (task.state === body.state) return HttpResponse.json(taskDetail(task)) // no-op
      const entry = makeTaskHistoryEntry({
        kind: "state_change",
        actor: HUMAN_ACTOR,
        body: `human changed state from ${task.state} to ${body.state}`,
        from_state: task.state,
        to_state: body.state,
        reason: body.reason ?? null,
        created_at: nextCreatedAt(),
      })
      taskHistory.set(taskId, [...(taskHistory.get(taskId) ?? []), entry])
      const tasks = withBlockedBy(
        detail.tasks.map((t) => (t.id === taskId ? { ...t, state: body.state, updated_at: entry.created_at } : t)),
      )
      detail = { ...detail, tasks, updated_at: entry.created_at }
      return HttpResponse.json(taskDetail(tasks.find((t) => t.id === taskId)!))
    }),
    http.post(`/api/tickets/${initial.id}/comments`, async ({ request }) => {
      const body = (await request.json()) as CommentIn
      commentRequests.push(body)
      const entry = makeTimelineEntry({
        kind: "comment",
        actor: HUMAN_ACTOR,
        body: body.body,
        created_at: nextCreatedAt(),
      })
      detail = { ...detail, timeline: [...detail.timeline, entry], updated_at: entry.created_at }
      return HttpResponse.json(detail)
    }),
    http.post(`/api/tickets/${initial.id}/status`, async ({ request }) => {
      const body = (await request.json()) as StatusChangeIn
      statusRequests.push(body)
      applyStatus(body.status, body.reason, HUMAN_ACTOR) // same status → no-op (B3.7)
      return HttpResponse.json(detail)
    }),
    http.post(`/api/tickets/${initial.id}/needs-human-eyes`, async ({ request }) => {
      const body = (await request.json()) as NeedsHumanEyesIn
      flagRequests.push(body)
      if (detail.needs_human_eyes === body.value) return HttpResponse.json(detail) // no-op (A6)
      const entry = makeTimelineEntry({
        kind: "flag_change",
        actor: HUMAN_ACTOR,
        body: body.value ? "human flagged needs human eyes" : "human cleared needs human eyes",
        reason: body.reason ?? null,
        created_at: nextCreatedAt(),
      })
      detail = {
        ...detail,
        needs_human_eyes: body.value,
        timeline: [...detail.timeline, entry],
        updated_at: entry.created_at,
      }
      return HttpResponse.json(detail)
    }),
    http.patch(`/api/tickets/${initial.id}/automations`, async ({ request }) => {
      const body = (await request.json()) as TicketAutomationsIn
      automationRequests.push(body)
      // One field_change per switch that actually moved; asking for what is already so is a no-op.
      for (const key of Object.keys(AUTOMATION_SENTENCE_LABEL) as (keyof TicketAutomations)[]) {
        const value = body[key]
        if (value === undefined || value === null || detail.automations[key] === value) continue
        const entry = makeTimelineEntry({
          kind: "field_change",
          actor: HUMAN_ACTOR,
          body: `human turned ${value ? "on" : "off"} ${AUTOMATION_SENTENCE_LABEL[key]}`,
          created_at: nextCreatedAt(),
        })
        detail = {
          ...detail,
          automations: { ...detail.automations, [key]: value },
          timeline: [...detail.timeline, entry],
          updated_at: entry.created_at,
        }
      }
      return HttpResponse.json(detail)
    }),
  ]

  return {
    handlers,
    /** Parsed bodies of every `POST .../comments` seen, in order. */
    commentRequests,
    /** Parsed bodies of every `POST .../status` seen, in order. */
    statusRequests,
    /** Parsed bodies of every `POST .../needs-human-eyes` seen, in order. */
    flagRequests,
    /** Parsed bodies of every `PATCH .../automations` seen, in order. */
    automationRequests,
    /** Parsed bodies of every `POST /api/tickets/:id/tasks` seen, in order. */
    taskRequests,
    /** Every `POST /api/tasks/:id/state` seen, in order, with the task id it targeted. */
    taskStateRequests,
    /** Seeds the history `GET /api/tasks/:id` returns for one of the initial tasks. */
    seedTaskHistory: (taskId: number, entries: TaskHistoryEntry[]) => taskHistory.set(taskId, entries),
    /** The detail as the "server" currently has it. */
    current: () => detail,
    /**
     * Changes the status "from elsewhere" (a Claude session, not the UI under test), so the
     * next GET returns the new status plus its status_change entry. Use it to simulate
     * background activity the page must pick up on refetch.
     */
    setStatus: (status: string, reason = "changed elsewhere") =>
      applyStatus(status, reason, {
        session_id: "sess-1",
        name: "cool-willow",
        directory: "/home/dev/app",
      }),
    /**
     * `GET /api/statuses` that follows this "server": built-ins in canonical order, then every
     * custom status seen via the status POST or `setStatus`, sorted by name (A13).
     */
    statusesHandler: http.get("/api/statuses", () => {
      const customs: StatusItem[] = [...customStatuses]
        .sort()
        .map((name) => ({ name, is_builtin: false }))
      return HttpResponse.json([...BUILT_IN_STATUSES, ...customs])
    }),
    /**
     * `GET /api/tickets/summary` for a world containing only this ticket: the count is 1 while
     * it needs human eyes, else 0, and follows the flag mutation above.
     */
    summaryHandler: http.get("/api/tickets/summary", () => {
      const body: TicketsSummary = { needs_human_eyes_count: detail.needs_human_eyes ? 1 : 0 }
      return HttpResponse.json(body)
    }),
  }
}

/** MSW handler for `GET /api/tickets/:id` returning the given detail for its own id. */
export function ticketDetailHandler(detail: TicketDetail) {
  return http.get(`/api/tickets/${detail.id}`, () => HttpResponse.json(detail))
}

/** MSW handler for `GET /api/tickets/summary` returning the given badge count. */
export function summaryHandler(needs_human_eyes_count: number) {
  return http.get("/api/tickets/summary", () => {
    const body: TicketsSummary = { needs_human_eyes_count }
    return HttpResponse.json(body)
  })
}

let nextAlertId = 1

/**
 * Builds an `Alert`; ids auto-increment per test file. Defaults to a `new_ticket` alert with
 * nothing attached — every relation (`ticket`, `session`, `pull_request`, `cron_run_id`) is
 * null unless the test asks for it, the way the backend leaves the ones that do not apply.
 */
export function makeAlert(overrides: Partial<Alert> = {}): Alert {
  const id = overrides.id ?? nextAlertId++
  return {
    id,
    kind: "new_ticket",
    message: `Alert ${id}`,
    ticket: null,
    session: null,
    pull_request: null,
    cron_run_id: null,
    dismissed_at: null,
    created_at: "2026-09-12T10:00:00Z",
    ...overrides,
  }
}

/**
 * MSW handler for `GET /api/alerts` returning the given rows verbatim, in the given order.
 * The server already sorts (newest first) and already hides dismissed alerts, so the page
 * must neither re-sort nor re-filter.
 */
export function alertsHandler(rows: Alert[]) {
  return http.get("/api/alerts", () => HttpResponse.json(rows))
}

/**
 * Stateful handlers for the alerts page: `GET /api/alerts` plus
 * `POST /api/alerts/:id/dismiss`. Dismissing records the alert id and drops that alert from
 * what later GETs return, the way the real backend hides dismissed alerts (C5.6). So the page
 * may either use the mutation response or invalidate and refetch — both see the alert gone.
 *
 * Usage: `const alerts = statefulAlerts([a, b]); server.use(...alerts.handlers)`.
 */
export function statefulAlerts(initial: Alert[]) {
  let rows = initial
  const dismissRequests: number[] = []

  const handlers = [
    http.get("/api/alerts", () => HttpResponse.json(rows)),
    http.post("/api/alerts/:id/dismiss", ({ params }) => {
      const id = Number(params.id)
      dismissRequests.push(id)
      const alert = rows.find((a) => a.id === id)
      if (alert === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      const dismissed = { ...alert, dismissed_at: "2026-09-13T12:00:00Z" }
      rows = rows.filter((a) => a.id !== id)
      return HttpResponse.json(dismissed)
    }),
  ]

  return {
    handlers,
    /** The id of every `POST /api/alerts/:id/dismiss` seen, in order. */
    dismissRequests,
    /** The rows the "server" would return now. */
    current: () => rows,
  }
}

let nextCronRunId = 1

/**
 * Builds a `CronRun`; ids auto-increment per test file. Defaults to a finished run triggered
 * from the API that started and finished at the same instant, with nothing to report — a test
 * that cares about a run in flight overrides `status`, `started_at` and `finished_at: null`.
 */
export function makeCronRun(overrides: Partial<CronRun> = {}): CronRun {
  const id = overrides.id ?? nextCronRunId++
  return {
    id,
    status: "finished",
    trigger: "api",
    kind: "pass",
    summary: "",
    error: "",
    pid: null,
    started_at: "2026-09-12T10:00:00Z",
    created_at: "2026-09-12T10:00:00Z",
    finished_at: "2026-09-12T10:00:00Z",
    ...overrides,
  }
}

/**
 * Builds a `PullRequestItem` in `mosaic-avantos/avantos`; `id` and `number` are required so a
 * test always says which PR it means. Defaults to an open PR with no comments, no triage
 * session, no known push, explain-diff off and no explanation — override what the test is about.
 */
export function makePullRequest(
  overrides: Partial<PullRequestItem> & { id: number; number: number },
): PullRequestItem {
  return {
    repo: "mosaic-avantos/avantos",
    url: `https://github.com/mosaic-avantos/avantos/pull/${overrides.number}`,
    title: `Pull request ${overrides.number}`,
    branch: `brendonkeirle/con-${overrides.number}`,
    head_sha: "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c",
    state: "open",
    author: "Brendonk13",
    ticket_id: null,
    comment_count: 0,
    last_triage_session: null,
    last_pushed_at: null,
    explain_diff_interval_minutes: null,
    explanation: null,
    ...overrides,
  }
}

/**
 * Stateful handlers for the pull request listing: `GET /api/pull-requests` plus
 * `PUT /api/pull-requests/:id/explain-diff`. Each PUT records its parsed body with the PR id it
 * targeted, applies the interval to the in-memory row, and returns that row, so later GETs see
 * the new setting the way the real backend's do.
 *
 * Usage: `const prs = statefulPullRequests([pr]); server.use(...prs.handlers)`.
 */
export function statefulPullRequests(initial: PullRequestItem[]) {
  let rows = initial
  const intervalRequests: { pullRequestId: number; body: ExplainDiffIn }[] = []

  const handlers = [
    http.get("/api/pull-requests", () => HttpResponse.json(rows)),
    http.put("/api/pull-requests/:id/explain-diff", async ({ params, request }) => {
      const pullRequestId = Number(params.id)
      const body = (await request.json()) as ExplainDiffIn
      intervalRequests.push({ pullRequestId, body })
      const row = rows.find((pr) => pr.id === pullRequestId)
      if (row === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      const updated = { ...row, explain_diff_interval_minutes: body.interval_minutes }
      rows = rows.map((pr) => (pr.id === pullRequestId ? updated : pr))
      return HttpResponse.json(updated)
    }),
  ]

  return {
    handlers,
    /** Every `PUT /api/pull-requests/:id/explain-diff` seen, in order, with the PR it targeted. */
    intervalRequests,
    /** The rows the "server" would return now. */
    current: () => rows,
  }
}

/** A distinct, full-length hex commit id for the `index`-th commit of a test branch. */
export function commitSha(index: number): string {
  return (index + 1).toString(16).padStart(4, "0") + "a".repeat(36)
}

/** The fork point every test branch in `statefulCommits` grew from. */
export const PR_BASE_SHA = "c0ffee" + "0".repeat(34)

/**
 * Builds a `CommitRangeExplanation` for `base..head`; defaults to a pending row nobody has
 * started yet. `id` is required so a test always says which row it means.
 */
export function makeCommitRangeExplanation(
  overrides: Partial<CommitRangeExplanation> & { id: number; base_sha: string; head_sha: string },
): CommitRangeExplanation {
  return {
    status: "pending",
    error: "",
    session: null,
    created_at: "2026-09-21T12:00:00Z",
    updated_at: "2026-09-21T12:00:00Z",
    ...overrides,
  }
}

/**
 * Stateful handlers for one PR's commits and its range explanations, the way the backend
 * answers them: `GET .../commits` pages `count` commits newest first (each measured from the one
 * before it, the oldest from `PR_BASE_SHA`); `GET .../commit-explanations` lists the rows; and
 * `POST .../commit-explanations` answers 201 with a new pending row, 200 with the row that
 * already covers the range (putting a failed one back to pending), or — when `refuse` returns a
 * message for the range — a 400 carrying it as `detail`, the way the real endpoint says why.
 *
 * `update(id, patch)` plays the cron: it moves a row on so the next poll sees it.
 */
export function statefulCommits(
  pullRequestId: number,
  {
    count,
    explanations = [],
    refuse = () => undefined,
  }: {
    count: number
    explanations?: CommitRangeExplanation[]
    refuse?: (range: CommitRangeExplanationIn) => string | undefined
  },
) {
  const oldestFirst: PullRequestCommitItem[] = Array.from({ length: count }, (_, index) => {
    const sha = commitSha(index)
    const base = index === 0 ? PR_BASE_SHA : commitSha(index - 1)
    return {
      sha,
      short_sha: sha.slice(0, 7),
      headline: `Commit number ${index}`,
      committed_at: new Date(Date.now() - (count - index) * 60 * 60 * 1000).toISOString(),
      author: "Brendonk13",
      base_sha: base,
      compare_url: `https://github.com/mosaic-avantos/avantos/compare/${base}...${sha}`,
      explanation: null,
    }
  })
  const newestFirst = [...oldestFirst].reverse()
  let rows = explanations
  let nextId = Math.max(0, ...rows.map((row) => row.id)) + 1
  const requests: CommitRangeExplanationIn[] = []
  const pageRequests: { offset: number; limit: number }[] = []
  const prefix = `/api/pull-requests/${pullRequestId}`

  const handlers = [
    http.get(`${prefix}/commits`, ({ request }) => {
      const url = new URL(request.url)
      const offset = Number(url.searchParams.get("offset") ?? 0)
      const limit = Number(url.searchParams.get("limit") ?? 20)
      pageRequests.push({ offset, limit })
      const items = newestFirst.slice(offset, offset + limit).map((commit) => ({
        ...commit,
        explanation:
          rows.find((row) => row.base_sha === commit.base_sha && row.head_sha === commit.sha) ??
          null,
      }))
      const following = offset + items.length
      return HttpResponse.json({
        items,
        total: newestFirst.length,
        offset,
        next_offset: following < newestFirst.length ? following : null,
        base_sha: PR_BASE_SHA,
      })
    }),
    http.get(`${prefix}/commit-explanations`, () => HttpResponse.json(rows)),
    http.post(`${prefix}/commit-explanations`, async ({ request }) => {
      const body = (await request.json()) as CommitRangeExplanationIn
      requests.push(body)
      const refused = refuse(body)
      if (refused !== undefined) return HttpResponse.json({ detail: refused }, { status: 400 })
      const existing = rows.find(
        (row) => row.base_sha === body.base_sha && row.head_sha === body.head_sha,
      )
      if (existing !== undefined) {
        const answered =
          existing.status === "failed" ? { ...existing, status: "pending" as const, error: "" } : existing
        rows = rows.map((row) => (row.id === existing.id ? answered : row))
        return HttpResponse.json(answered)
      }
      const created = makeCommitRangeExplanation({ id: nextId++, ...body })
      rows = [...rows, created]
      return HttpResponse.json(created, { status: 201 })
    }),
  ]

  return {
    handlers,
    /** Every POST body seen, in order. */
    requests,
    /** Every page asked for, in order. */
    pageRequests,
    /** The explanation rows the "server" holds now. */
    current: () => rows,
    update(id: number, patch: Partial<CommitRangeExplanation>) {
      rows = rows.map((row) => (row.id === id ? { ...row, ...patch } : row))
    },
  }
}

/**
 * MSW handler for `GET /api/crons/summary`. Pass a fixed summary, or a function returning the
 * summary as the test's own state currently has it — the page polls this endpoint while a run
 * is in flight, so every poll must see the state as it is now, not as it was at setup.
 */
export function cronsSummaryHandler(summary: CronsSummary | (() => CronsSummary)) {
  return http.get("/api/crons/summary", () =>
    HttpResponse.json(typeof summary === "function" ? summary() : summary),
  )
}

/** MSW handler for `GET /api/alerts/summary` returning the given badge count. */
export function alertsSummaryHandler(undismissed_count: number) {
  return http.get("/api/alerts/summary", () => {
    const body: AlertsSummary = { undismissed_count }
    return HttpResponse.json(body)
  })
}

/**
 * MSW handler for `GET /api/tickets` (any query string). Pass either a fixed array of rows,
 * or a resolver that receives the request URL and returns the rows for that query.
 */
export function ticketsHandler(rows: TicketListItem[] | ((url: URL) => TicketListItem[])) {
  return http.get("/api/tickets", ({ request }) => {
    const url = new URL(request.url)
    return HttpResponse.json(typeof rows === "function" ? rows(url) : rows)
  })
}

/**
 * Resolver for `ticketsHandler` that mimics the backend's list filters:
 * repeated `status=` params are OR-ed (none → no status filter), and
 * `needs_human_eyes=true|false` keeps only matching rows, and `backlog=true|false` keeps
 * only rows whose `linear_state_type` is (or is not) `backlog`. Sorting is not mimicked.
 */
export function filterTickets(rows: TicketListItem[]) {
  return (url: URL) => {
    const statuses = url.searchParams.getAll("status")
    const flag = url.searchParams.get("needs_human_eyes")
    const backlog = url.searchParams.get("backlog")
    return rows.filter((t) => {
      if (statuses.length > 0 && (t.status === null || !statuses.includes(t.status))) return false
      if (flag !== null && t.needs_human_eyes !== (flag === "true")) return false
      if (backlog !== null && (t.linear_state_type === "backlog") !== (backlog === "true")) {
        return false
      }
      return true
    })
  }
}

/** MSW handler for `GET /api/statuses`; defaults to the ten built-ins. */
export function statusesHandler(items: StatusItem[] = BUILT_IN_STATUSES) {
  return http.get("/api/statuses", () => HttpResponse.json(items))
}

/**
 * Records the pathname of every request MSW sees for the rest of the current test.
 * Listeners are removed in ./setup.ts after each test.
 */
export function recordRequests(): string[] {
  const paths: string[] = []
  server.events.on("request:start", ({ request }) => {
    paths.push(new URL(request.url).pathname)
  })
  return paths
}

/**
 * Records the query string of every request to `pathname` for the rest of the current test,
 * in order. Listeners are removed in ./setup.ts after each test.
 */
export function recordSearchParams(pathname = "/api/tickets"): URLSearchParams[] {
  const seen: URLSearchParams[] = []
  server.events.on("request:start", ({ request }) => {
    const url = new URL(request.url)
    if (url.pathname === pathname) seen.push(url.searchParams)
  })
  return seen
}
