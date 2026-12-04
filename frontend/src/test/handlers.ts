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
type AutomationRun = components["schemas"]["AutomationRun"]
type Automation = components["schemas"]["Automation"]
type TicketAutomationSchedule = components["schemas"]["TicketAutomationSchedule"]
type TicketImportIn = components["schemas"]["TicketImportIn"]
type TicketImportResult = components["schemas"]["TicketImportResult"]
type Task = components["schemas"]["Task"]
type TaskDetail = components["schemas"]["TaskDetail"]
type TaskHistoryEntry = components["schemas"]["TaskHistoryEntry"]
type TaskCreate = components["schemas"]["TaskCreate"]
type TaskStateIn = components["schemas"]["TaskStateIn"]
type Alert = components["schemas"]["Alert"]
type CronRun = components["schemas"]["CronRun"]
type CronsSummary = components["schemas"]["CronsSummary"]
type PullRequestItem = components["schemas"]["PullRequestItem"]
type PullRequestCommitItem = components["schemas"]["PullRequestCommitItem"]
type CommitRangeExplanation = components["schemas"]["CommitRangeExplanation"]
type CommitRangeExplanationIn = components["schemas"]["CommitRangeExplanationIn"]
type Worktrees = components["schemas"]["Worktrees"]
type Requirement = components["schemas"]["Requirement"]
type RequirementCheck = components["schemas"]["RequirementCheck"]
type RequirementIn = components["schemas"]["RequirementIn"]
type Question = components["schemas"]["Question"]
type QuestionAnswer = components["schemas"]["QuestionAnswer"]
type QuestionIn = components["schemas"]["QuestionIn"]
type TicketCheck = components["schemas"]["TicketCheck"]
type BriefSection = components["schemas"]["BriefSection"]
type PromptRun = components["schemas"]["PromptRun"]
type TicketPromptIn = components["schemas"]["TicketPromptIn"]
type TicketCommentTriage = components["schemas"]["TicketCommentTriage"]
type TriagePullRequest = components["schemas"]["TriagePullRequest"]
type TriageComment = components["schemas"]["TriageComment"]
type CommentTriageJudgement = components["schemas"]["CommentTriageJudgement"]
type CommentFixOut = components["schemas"]["CommentFixOut"]
type CommentFixIn = components["schemas"]["CommentFixIn"]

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

/** The expression each schedule starts with on the backend, on or off. */
export const DEFAULT_CRON: Record<keyof TicketAutomations, string> = {
  pr_triage: "*/10 * * * *",
  explain_diff: "0 * * * *",
}

/**
 * Builds one schedule. Off by default, like every schedule on a new ticket, with the default
 * expression and no next runs; a test about one that is on passes `enabled: true` and the
 * `next_runs` it wants shown (the backend works those out, so nothing here does).
 */
export function makeSchedule(
  automation: keyof TicketAutomations,
  overrides: Partial<TicketAutomationSchedule> = {},
): TicketAutomationSchedule {
  return { enabled: false, cron: DEFAULT_CRON[automation], next_runs: [], ...overrides }
}

/** Every schedule off at its default expression: what a ticket nobody has touched reads as. */
export function makeAutomations(
  overrides: Partial<Record<keyof TicketAutomations, Partial<TicketAutomationSchedule>>> = {},
): TicketAutomations {
  return {
    pr_triage: makeSchedule("pr_triage", overrides.pr_triage),
    explain_diff: makeSchedule("explain_diff", overrides.explain_diff),
  }
}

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
    automations: makeAutomations(),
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
 * timeline and task list, no requirements or questions, and no parent or sub-tickets.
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
    working_directory = "",
    automation_runs = { ticket_brief: null, pr_triage: null, explain_diff: null },
    latest_explanation = null,
    requirements = [],
    questions = [],
    check_runs = { requirements: null, questions: null },
    brief_section_runs = {
      brief_background: null,
      brief_bug_report: null,
      brief_api_calls: null,
      brief_next_steps: null,
    },
    brief_sections = {
      brief_background: null,
      brief_bug_report: null,
      brief_api_calls: null,
      brief_next_steps: null,
    },
    prompt_runs = [],
    ...listOverrides
  } = overrides
  return {
    ...makeTicket(listOverrides),
    description,
    working_directory,
    timeline,
    parent,
    children,
    tasks,
    brief,
    pull_requests,
    automation_runs,
    latest_explanation,
    requirements,
    questions,
    check_runs,
    brief_section_runs,
    brief_sections,
    prompt_runs,
  }
}

let nextRequirementId = 1

/**
 * Builds a `Requirement`; ids auto-increment per test file. Defaults to a functional
 * requirement nobody has checked yet (no `checks`).
 */
export function makeRequirement(overrides: Partial<Requirement> = {}): Requirement {
  const id = overrides.id ?? nextRequirementId++
  return {
    id,
    kind: "functional",
    text: `Requirement ${id}`,
    created_at: "2026-09-12T10:00:00Z",
    checks: [],
    last_run: null,
    ...overrides,
  }
}

let nextRequirementCheckId = 1

/**
 * Builds a `RequirementCheck`; ids auto-increment per test file. Defaults to a satisfied
 * verdict reached by the session `calm-heron` in `/home/dev/app` at a known commit.
 */
export function makeRequirementCheck(overrides: Partial<RequirementCheck> = {}): RequirementCheck {
  const id = overrides.id ?? nextRequirementCheckId++
  return {
    id,
    verdict: "satisfied",
    evidence: `Evidence ${id}`,
    commit_sha: "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c",
    checked_at: "2026-09-13T12:00:00Z",
    session: { session_id: "sess-check-1", name: "calm-heron", directory: "/home/dev/app" },
    ...overrides,
  }
}

let nextQuestionId = 1

/** Builds a `Question`; ids auto-increment per test file. Defaults to one never asked. */
export function makeQuestion(overrides: Partial<Question> = {}): Question {
  const id = overrides.id ?? nextQuestionId++
  return {
    id,
    text: `Question ${id}?`,
    created_at: "2026-09-12T10:00:00Z",
    answers: [],
    last_run: null,
    ...overrides,
  }
}

let nextQuestionAnswerId = 1

/**
 * Builds a `QuestionAnswer`; ids auto-increment per test file. Defaults to an answer from the
 * session `calm-heron` in `/home/dev/app` at a known commit.
 */
export function makeQuestionAnswer(overrides: Partial<QuestionAnswer> = {}): QuestionAnswer {
  const id = overrides.id ?? nextQuestionAnswerId++
  return {
    id,
    answer: `Answer ${id}`,
    commit_sha: "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c",
    asked_at: "2026-09-13T12:00:00Z",
    session: { session_id: "sess-ask-1", name: "calm-heron", directory: "/home/dev/app" },
    ...overrides,
  }
}

let nextAutomationRunId = 1

/**
 * Builds an `AutomationRun`; ids auto-increment per test file. Defaults to a run still in
 * flight that has not started a session yet — a test about one that ended overrides
 * `status`, `finished_at` and what it reports, and one about its sessions sets `sessions`.
 */
export function makeAutomationRun(overrides: Partial<AutomationRun> = {}): AutomationRun {
  const id = overrides.id ?? nextAutomationRunId++
  return {
    id,
    status: "running",
    summary: "",
    error: "",
    problems: [],
    sessions: [],
    started_at: "2026-09-13T12:00:00Z",
    finished_at: null,
    ...overrides,
  }
}

/**
 * Builds a `PromptRun`: an `AutomationRun` for a custom prompt, with what was typed. Defaults to
 * one in flight with no session yet, like `makeAutomationRun`.
 */
export function makePromptRun(overrides: Partial<PromptRun> = {}): PromptRun {
  const { prompt = "Fix the lint.", sessions = [], ...runOverrides } = overrides
  return { ...makeAutomationRun(runOverrides), prompt, sessions }
}

/** What each schedule is called in a timeline sentence, the way the backend words it. */
const AUTOMATION_SENTENCE_LABEL: Record<keyof TicketAutomations, string> = {
  pr_triage: "PR comment triage",
  explain_diff: "diff explanations",
}

/**
 * How `statefulTicketDetail` answers a `PATCH .../automations` that set a `cron`: a reason to
 * refuse it with 422 the way django-ninja does, or the `next_runs` the backend would now work
 * out for the schedule. Schedules are not parsed here, any more than in the page.
 */
export type CronAnswer = { refuse: string } | { next_runs: string[] }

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
export function statefulTicketDetail(
  initial: TicketDetail,
  {
    refuseRun = () => undefined,
    refusePrompt = () => undefined,
    nextRuns,
    answerCron = () => undefined,
  }: {
    /** A reason to answer `POST .../prompts` with a 400 instead of a run. */
    refusePrompt?: (prompt: string) => string | undefined
    /** A reason to answer `POST .../automations/:automation/run` with a 400 instead of a run. */
    refuseRun?: (automation: Automation) => string | undefined
    /**
     * The `next_runs` a schedule has once it is on: on the PATCH that turns it on, and on
     * every later GET while it stays on (the test can change what this returns between
     * reads, the way the backend's answer moves on as the clock passes a run). Defaults to
     * none, for a test that does not look at them.
     */
    nextRuns?: (automation: keyof TicketAutomations, cron: string) => string[]
    /** How to answer a PATCH that sets `cron`; by default it is accepted. */
    answerCron?: (automation: keyof TicketAutomations, cron: string) => CronAnswer | undefined
  } = {},
) {
  let detail = initial
  let clock = 0
  const runRequests: Automation[] = []
  let detailReads = 0
  /**
   * The detail with each schedule that is on given its `next_runs` as of this read, when the
   * test said what those are; otherwise as it stands.
   */
  const withNextRuns = (current: TicketDetail): TicketDetail => {
    if (nextRuns === undefined) return current
    const automations = { ...current.automations }
    for (const key of Object.keys(AUTOMATION_SENTENCE_LABEL) as (keyof TicketAutomations)[]) {
      const schedule = automations[key]
      if (schedule.enabled) automations[key] = { ...schedule, next_runs: nextRuns(key, schedule.cron) }
    }
    return { ...current, automations }
  }
  const checkRunRequests: TicketCheck[] = []
  const briefSectionRequests: BriefSection[] = []
  const promptRequests: TicketPromptIn[] = []
  const itemRunRequests: { check: TicketCheck; itemId: number }[] = []
  const requirementRequests: RequirementIn[] = []
  const questionRequests: QuestionIn[] = []
  const requirementRemovals: { requirementId: number; actor: string | null }[] = []
  const questionRemovals: { questionId: number; actor: string | null }[] = []
  let nextListId = Math.max(0, ...initial.requirements.map((r) => r.id), ...initial.questions.map((q) => q.id)) + 1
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
  /** The detail with a human `field_change` entry, the one every list add or removal leaves. */
  const withListEntry = (body: string): TicketDetail => {
    const entry = makeTimelineEntry({
      kind: "field_change",
      actor: HUMAN_ACTOR,
      body,
      created_at: nextCreatedAt(),
    })
    return { ...detail, timeline: [...detail.timeline, entry], updated_at: entry.created_at }
  }

  const handlers = [
    http.get(`/api/tickets/${initial.id}`, () => {
      detailReads += 1
      detail = withNextRuns(detail)
      return HttpResponse.json(detail)
    }),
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
      const keys = Object.keys(AUTOMATION_SENTENCE_LABEL) as (keyof TicketAutomations)[]
      // A cron the backend cannot schedule refuses the whole request before anything moves.
      for (const key of keys) {
        const cron = body[key]?.cron
        if (cron === undefined || cron === null) continue
        const answer = answerCron(key, cron)
        if (answer !== undefined && "refuse" in answer) {
          return HttpResponse.json(
            {
              detail: [
                {
                  type: "value_error",
                  loc: ["body", "payload", key, "cron"],
                  msg: `Value error, ${answer.refuse}`,
                },
              ],
            },
            { status: 422 },
          )
        }
      }
      // One field_change per thing that actually moved; asking for what is already so is a no-op.
      for (const key of keys) {
        const change = body[key]
        if (change === undefined || change === null) continue
        const schedule = detail.automations[key]
        const label = AUTOMATION_SENTENCE_LABEL[key]
        const said: string[] = []
        let next = schedule
        if (change.cron != null && change.cron !== schedule.cron) {
          said.push(`changed the schedule of ${label} from ${schedule.cron} to ${change.cron}`)
          next = { ...next, cron: change.cron }
        }
        if (change.enabled != null && change.enabled !== schedule.enabled) {
          said.push(change.enabled ? `turned on ${label} (${next.cron})` : `turned off ${label}`)
          next = { ...next, enabled: change.enabled, next_runs: [] }
        }
        if (said.length === 0) continue
        const entries = said.map((sentence) =>
          makeTimelineEntry({
            kind: "field_change",
            actor: HUMAN_ACTOR,
            body: `human ${sentence}`,
            created_at: nextCreatedAt(),
          }),
        )
        detail = {
          ...detail,
          automations: { ...detail.automations, [key]: next },
          timeline: [...detail.timeline, ...entries],
          updated_at: entries[entries.length - 1]!.created_at,
        }
      }
      detail = withNextRuns(detail)
      return HttpResponse.json(detail)
    }),
    http.post(`/api/tickets/${initial.id}/automations/:automation/run`, ({ params }) => {
      const automation = params.automation as Automation
      runRequests.push(automation)
      const refused = refuseRun(automation)
      if (refused !== undefined) return HttpResponse.json({ detail: refused }, { status: 400 })
      // A run already going is joined with 200; otherwise one is started and answered 202,
      // with no sessions yet — the worker creates those after the answer (`startRunSession`).
      if (detail.automation_runs[automation]?.status === "running") {
        return HttpResponse.json(detail)
      }
      detail = {
        ...detail,
        automation_runs: {
          ...detail.automation_runs,
          [automation]: makeAutomationRun({ started_at: nextCreatedAt() }),
        },
      }
      return HttpResponse.json(detail, { status: 202 })
    }),
    http.post(`/api/tickets/${initial.id}/brief-sections/:section/run`, ({ params }) => {
      const section = params.section as BriefSection
      briefSectionRequests.push(section)
      // Refused in the backend's words for a ticket Linear never knew.
      if (detail.linear_identifier === null) {
        return HttpResponse.json(
          { detail: "This ticket has no Linear issue to write a brief section about." },
          { status: 400 },
        )
      }
      // Joined with 200 when one is already going, else started and answered 202 — as a run.
      if (detail.brief_section_runs[section]?.status === "running") return HttpResponse.json(detail)
      detail = {
        ...detail,
        brief_section_runs: {
          ...detail.brief_section_runs,
          [section]: makeAutomationRun({ started_at: nextCreatedAt() }),
        },
      }
      return HttpResponse.json(detail, { status: 202 })
    }),
    http.post(`/api/tickets/${initial.id}/prompts`, async ({ request }) => {
      const body = (await request.json()) as TicketPromptIn
      promptRequests.push(body)
      const refused = refusePrompt(body.prompt)
      if (refused !== undefined) return HttpResponse.json({ detail: refused }, { status: 400 })
      // Never joined: every prompt is a new run, listed first.
      const run = makePromptRun({ prompt: body.prompt, started_at: nextCreatedAt() })
      detail = { ...detail, prompt_runs: [run, ...detail.prompt_runs] }
      return HttpResponse.json(detail, { status: 202 })
    }),
    http.post(`/api/tickets/${initial.id}/requirements`, async ({ request }) => {
      const body = (await request.json()) as RequirementIn
      requirementRequests.push(body)
      const requirement = makeRequirement({
        id: nextListId++,
        kind: body.kind,
        text: body.text,
        created_at: nextCreatedAt(),
      })
      const kindLabel = body.kind === "functional" ? "functional" : "non-functional"
      detail = {
        ...withListEntry(`human added a ${kindLabel} requirement: ${body.text}`),
        requirements: [...detail.requirements, requirement],
      }
      return HttpResponse.json(detail, { status: 201 })
    }),
    http.delete(`/api/tickets/${initial.id}/requirements/:requirementId`, ({ params, request }) => {
      const requirementId = Number(params.requirementId)
      const actor = new URL(request.url).searchParams.get("actor_session_id")
      requirementRemovals.push({ requirementId, actor })
      // The actor is a required query parameter; the backend answers 422 without it.
      if (actor === null) return HttpResponse.json({ detail: "actor_session_id" }, { status: 422 })
      const requirement = detail.requirements.find((r) => r.id === requirementId)
      if (requirement === undefined) {
        return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      }
      const kindLabel = requirement.kind === "functional" ? "functional" : "non-functional"
      detail = {
        ...withListEntry(`human removed a ${kindLabel} requirement: ${requirement.text}`),
        requirements: detail.requirements.filter((r) => r.id !== requirementId),
      }
      return HttpResponse.json(detail)
    }),
    http.post(`/api/tickets/${initial.id}/questions`, async ({ request }) => {
      const body = (await request.json()) as QuestionIn
      questionRequests.push(body)
      const question = makeQuestion({ id: nextListId++, text: body.text, created_at: nextCreatedAt() })
      detail = {
        ...withListEntry(`human added a question: ${body.text}`),
        questions: [...detail.questions, question],
      }
      return HttpResponse.json(detail, { status: 201 })
    }),
    http.delete(`/api/tickets/${initial.id}/questions/:questionId`, ({ params, request }) => {
      const questionId = Number(params.questionId)
      const actor = new URL(request.url).searchParams.get("actor_session_id")
      questionRemovals.push({ questionId, actor })
      if (actor === null) return HttpResponse.json({ detail: "actor_session_id" }, { status: 422 })
      const question = detail.questions.find((q) => q.id === questionId)
      if (question === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      detail = {
        ...withListEntry(`human removed a question: ${question.text}`),
        questions: detail.questions.filter((q) => q.id !== questionId),
      }
      return HttpResponse.json(detail)
    }),
    http.post(`/api/tickets/${initial.id}/checks/:check/run`, ({ params }) => {
      const check = params.check as TicketCheck
      checkRunRequests.push(check)
      // Refused before anything is recorded, in the backend's words, when the list is empty.
      if (check === "requirements" && detail.requirements.length === 0) {
        return HttpResponse.json(
          { detail: "This ticket has no requirements to check." },
          { status: 400 },
        )
      }
      if (check === "questions" && detail.questions.length === 0) {
        return HttpResponse.json({ detail: "This ticket has no questions to ask." }, { status: 400 })
      }
      // Joined with 200 when one is already going, else started and answered 202 — as a run.
      if (detail.check_runs[check]?.status === "running") return HttpResponse.json(detail)
      detail = {
        ...detail,
        check_runs: { ...detail.check_runs, [check]: makeAutomationRun({ started_at: nextCreatedAt() }) },
      }
      return HttpResponse.json(detail, { status: 202 })
    }),
    // One row put to a session of its own: its run is the row's `last_run`.
    ...(["requirements", "questions"] as const).map((check) =>
      http.post(
        `/api/tickets/${initial.id}/${check}/:itemId/${check === "requirements" ? "check" : "ask"}`,
        ({ params }) => {
          const itemId = Number(params.itemId)
          itemRunRequests.push({ check, itemId })
          const rows: (Requirement | Question)[] = detail[check]
          const target = rows.find((row) => row.id === itemId)
          if (target === undefined) {
            return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
          }
          if (target.last_run?.status === "running") return HttpResponse.json(detail)
          const run = makeAutomationRun({ started_at: nextCreatedAt() })
          detail = {
            ...detail,
            [check]: rows.map((row) => (row.id === itemId ? { ...row, last_run: run } : row)),
          }
          return HttpResponse.json(detail, { status: 202 })
        },
      ),
    ),
  ]

  return {
    handlers,
    /** The automation named by every `POST .../automations/:automation/run` seen, in order. */
    runRequests,
    /**
     * Plays the detached worker starting a Claude Code session for the run of `automation`
     * that is in flight: the session is added to the run's `sessions`, so the next poll sees it.
     */
    startRunSession(automation: Automation, session: Actor) {
      const run = detail.automation_runs[automation]
      if (run === null) throw new Error(`no ${automation} run to start a session for`)
      detail = {
        ...detail,
        automation_runs: {
          ...detail.automation_runs,
          [automation]: { ...run, sessions: [...run.sessions, session] },
        },
      }
    },
    /**
     * Plays the detached worker: ends the run in flight for `automation` as `finished` (or as
     * the `patch` says), and applies `ticketPatch` to the ticket — what the run produced — so
     * the next poll sees both.
     */
    finishRun(
      automation: Automation,
      patch: Partial<AutomationRun> = {},
      ticketPatch: Partial<TicketDetail> = {},
    ) {
      const run = detail.automation_runs[automation]
      if (run === null) throw new Error(`no ${automation} run to finish`)
      detail = {
        ...detail,
        ...ticketPatch,
        automation_runs: {
          ...detail.automation_runs,
          [automation]: { ...run, status: "finished", finished_at: nextCreatedAt(), ...patch },
        },
      }
    },
    /** The list named by every `POST .../checks/:check/run` seen, in order. */
    checkRunRequests,
    /** Every one-row run asked for (`POST .../requirements/:id/check`, `.../questions/:id/ask`). */
    itemRunRequests,
    /** Parsed bodies of every `POST .../requirements` seen, in order. */
    requirementRequests,
    /** Every `DELETE .../requirements/:id` seen, in order, with its `actor_session_id`. */
    requirementRemovals,
    /** Parsed bodies of every `POST .../questions` seen, in order. */
    questionRequests,
    /** Every `DELETE .../questions/:id` seen, in order, with its `actor_session_id`. */
    questionRemovals,
    /** Plays the worker starting the session for the `check` run in flight, as `startRunSession`. */
    startCheckSession(check: TicketCheck, session: Actor) {
      const run = detail.check_runs[check]
      if (run === null) throw new Error(`no ${check} run to start a session for`)
      detail = {
        ...detail,
        check_runs: { ...detail.check_runs, [check]: { ...run, sessions: [...run.sessions, session] } },
      }
    },
    /**
     * Plays the worker ending the `check` run in flight, as `finishRun` does: `patch` says how it
     * ended, and `ticketPatch` is what it wrote (the verdicts or answers).
     */
    finishCheck(
      check: TicketCheck,
      patch: Partial<AutomationRun> = {},
      ticketPatch: Partial<TicketDetail> = {},
    ) {
      const run = detail.check_runs[check]
      if (run === null) throw new Error(`no ${check} run to finish`)
      detail = {
        ...detail,
        ...ticketPatch,
        check_runs: {
          ...detail.check_runs,
          [check]: { ...run, status: "finished", finished_at: nextCreatedAt(), ...patch },
        },
      }
    },
    /** The section named by every `POST .../brief-sections/:section/run` seen, in order. */
    briefSectionRequests,
    /**
     * Plays the worker ending the `section` run in flight, as `finishRun` does; `ticketPatch` is
     * what it wrote (typically `brief_sections`).
     */
    finishBriefSection(
      section: BriefSection,
      patch: Partial<AutomationRun> = {},
      ticketPatch: Partial<TicketDetail> = {},
    ) {
      const run = detail.brief_section_runs[section]
      if (run === null) throw new Error(`no ${section} run to finish`)
      detail = {
        ...detail,
        ...ticketPatch,
        brief_section_runs: {
          ...detail.brief_section_runs,
          [section]: { ...run, status: "finished", finished_at: nextCreatedAt(), ...patch },
        },
      }
    },
    /** Parsed bodies of every `POST .../prompts` seen, in order. */
    promptRequests,
    /** Plays the worker ending the newest prompt run, with `patch` saying how (and its sessions). */
    finishNewestPrompt(patch: Partial<PromptRun> = {}) {
      const [newest, ...rest] = detail.prompt_runs
      if (newest === undefined) throw new Error("no prompt run to finish")
      detail = {
        ...detail,
        prompt_runs: [
          { ...newest, status: "finished", finished_at: nextCreatedAt(), ...patch },
          ...rest,
        ],
      }
    },
    /** Parsed bodies of every `POST .../comments` seen, in order. */
    commentRequests,
    /** Parsed bodies of every `POST .../status` seen, in order. */
    statusRequests,
    /** Parsed bodies of every `POST .../needs-human-eyes` seen, in order. */
    flagRequests,
    /** Parsed bodies of every `PATCH .../automations` seen, in order. */
    automationRequests,
    /** How many times `GET /api/tickets/:id` has been answered. */
    detailReads: () => detailReads,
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
    viewed_at: null,
    hidden_at: null,
    created_at: "2026-09-12T10:00:00Z",
    ...overrides,
  }
}

/**
 * MSW handler for `GET /api/alerts` returning the given rows verbatim, in the given order.
 * The server already sorts (newest first) and already splits visible from hidden, so the
 * page must neither re-sort nor re-filter.
 */
export function alertsHandler(rows: Alert[]) {
  return http.get("/api/alerts", () => HttpResponse.json(rows))
}

/**
 * Stateful handlers for the alerts page: `GET /api/alerts` (honouring `?hidden=`),
 * `POST /api/alerts/:id/hide` and `POST /api/alerts/view-all`, behaving the way the real
 * backend does: hiding moves an alert to the hidden list and marks it viewed; viewing all
 * stamps `viewed_at` and leaves every alert listed. So the page may either use the
 * mutation response or invalidate and refetch — both see the same state.
 *
 * Usage: `const alerts = statefulAlerts([a, b]); server.use(...alerts.handlers)`.
 */
export function statefulAlerts(initial: Alert[]) {
  let rows = initial
  const hideRequests: number[] = []
  const viewAllRequests: (number | null)[] = []
  const NOW = "2026-09-13T12:00:00Z"

  const handlers = [
    http.get("/api/alerts", ({ request }) => {
      const hidden = new URL(request.url).searchParams.get("hidden") === "true"
      return HttpResponse.json(rows.filter((a) => (a.hidden_at !== null) === hidden))
    }),
    http.post("/api/alerts/view-all", ({ request }) => {
      const raw = new URL(request.url).searchParams.get("up_to_id")
      const upToId = raw === null ? null : Number(raw)
      viewAllRequests.push(upToId)
      let viewed_count = 0
      rows = rows.map((a) => {
        if (a.viewed_at !== null || (upToId !== null && a.id > upToId)) return a
        viewed_count++
        return { ...a, viewed_at: NOW }
      })
      return HttpResponse.json({ viewed_count })
    }),
    http.post("/api/alerts/:id/hide", ({ params }) => {
      const id = Number(params.id)
      hideRequests.push(id)
      const alert = rows.find((a) => a.id === id)
      if (alert === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      const hidden = { ...alert, viewed_at: alert.viewed_at ?? NOW, hidden_at: alert.hidden_at ?? NOW }
      rows = rows.map((a) => (a.id === id ? hidden : a))
      return HttpResponse.json(hidden)
    }),
  ]

  return {
    handlers,
    /** The id of every `POST /api/alerts/:id/hide` seen, in order. */
    hideRequests,
    /** The `up_to_id` of every `POST /api/alerts/view-all` seen (null when omitted). */
    viewAllRequests,
    /** Every row the "server" holds now, hidden or not. */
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
    kind: "import",
    ticket_id: null,
    automation: null,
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
 * session, no known push and no explanation — override what the test is about.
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
    explanation: null,
    ...overrides,
  }
}

/**
 * Handlers for the pull request listing, `GET /api/pull-requests`, answering with the rows as
 * the test has them now.
 *
 * Usage: `const prs = statefulPullRequests([pr]); server.use(...prs.handlers)`.
 */
export function statefulPullRequests(initial: PullRequestItem[]) {
  const rows = initial

  const handlers = [http.get("/api/pull-requests", () => HttpResponse.json(rows))]

  return {
    handlers,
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
export function alertsSummaryHandler(unviewed_count: number) {
  return http.get("/api/alerts/summary", () => {
    const body: AlertsSummary = { unviewed_count }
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

/** What `statefulTicketImport` answers one request with: a result per URL, or a refusal. */
export type TicketImportAnswer =
  | Pick<TicketImportResult, "outcome" | "ticket_id" | "message">
  | { status: number; detail: string }

/**
 * Stateful handler for `POST /api/tickets/import`. Each request's parsed body is recorded, then
 * `answer` (fixed, or a function of the body — which may also change what the test's other
 * handlers return, the way a real import adds a row to the list) decides the reply: an outcome
 * becomes one `TicketImportResult` per URL sent, and a `{status, detail}` becomes that error
 * response, the way the backend refuses with 400 (no API key) or 502 (Linear unreachable).
 *
 * Usage: `const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 });
 * server.use(...imports.handlers)`.
 */
export function statefulTicketImport(
  answer: TicketImportAnswer | ((body: TicketImportIn) => TicketImportAnswer),
) {
  const requests: TicketImportIn[] = []

  const handlers = [
    http.post("/api/tickets/import", async ({ request }) => {
      const body = (await request.json()) as TicketImportIn
      requests.push(body)
      const answered = typeof answer === "function" ? answer(body) : answer
      if ("status" in answered) {
        return HttpResponse.json({ detail: answered.detail }, { status: answered.status })
      }
      const results: TicketImportResult[] = body.urls.map((url) => ({
        url,
        outcome: answered.outcome,
        ticket_id: answered.ticket_id ?? null,
        message: answered.message ?? null,
      }))
      return HttpResponse.json(results)
    }),
  ]

  return {
    handlers,
    /** Parsed bodies of every `POST /api/tickets/import` seen, in order. */
    requests,
  }
}

/** Where the import form starts when nothing else is said: the numbered worktree `0_main`. */
export const DEFAULT_WORKTREE_DIRECTORY = "/home/dev/worktrees/0_main"

/** Two worktrees, the default first, the way `GET /api/worktrees` sorts them. */
export const WORKTREES: Worktrees = {
  default_directory: DEFAULT_WORKTREE_DIRECTORY,
  worktrees: [
    { name: "0_main", path: DEFAULT_WORKTREE_DIRECTORY, branch: "main" },
    { name: "1_lint", path: "/home/dev/worktrees/1_lint", branch: null },
  ],
}

/**
 * MSW handler for `GET /api/worktrees`; defaults to `WORKTREES`. Pass `{status, detail}` to
 * answer with that error instead, the way the backend fails when the worktrees cannot be read.
 */
export function worktreesHandler(body: Worktrees | { status: number; detail: string } = WORKTREES) {
  return http.get("/api/worktrees", () =>
    "status" in body
      ? HttpResponse.json({ detail: body.detail }, { status: body.status })
      : HttpResponse.json(body),
  )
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

type GlobalAutomation = components["schemas"]["GlobalAutomation"]
type GlobalAutomationIn = components["schemas"]["GlobalAutomationIn"]
type GlobalAutomationKey = GlobalAutomation["automation"]

/** The three slots "0 3 * * *" fires at after the test's notional now, in UTC. */
export const REBASE_NEXT_RUNS = [
  "2026-12-02T08:00:00Z",
  "2026-12-03T08:00:00Z",
  "2026-12-04T08:00:00Z",
]

/**
 * Builds a `GlobalAutomation`. Defaults to the nightly rebase, switched on at 3am Eastern, with
 * its next three slots, never run and not running.
 */
export function makeGlobalAutomation(overrides: Partial<GlobalAutomation> = {}): GlobalAutomation {
  return {
    automation: "rebase_prs",
    label: "Rebase open PRs onto main",
    description:
      "Every night a Claude session per open pull request rebases it onto the newest main, " +
      "resolves any merge conflicts and force-pushes with lease.",
    enabled: true,
    cron: "0 3 * * *",
    next_runs: REBASE_NEXT_RUNS,
    last_run: null,
    running: false,
    ...overrides,
  }
}

/**
 * Stateful handlers for the Automations page: `GET /api/automations`,
 * `PATCH /api/automations/:automation` and `POST /api/automations/:automation/run`, behaving the
 * way the backend does: a PATCH changes only what it names and answers with the automation, a
 * bad cron is refused with 422 the way django-ninja words it, and a run marks the automation
 * `running` until the test calls `finishRun` (a second press joins the run with 200).
 *
 * Usage: `const automations = statefulGlobalAutomations([a]); server.use(...automations.handlers)`.
 */
export function statefulGlobalAutomations(
  initial: GlobalAutomation[],
  {
    answerCron = () => undefined,
    nextRuns = () => REBASE_NEXT_RUNS,
  }: {
    /** How to answer a PATCH that sets `cron`; by default it is accepted. */
    answerCron?: (automation: GlobalAutomationKey, cron: string) => CronAnswer | undefined
    /** The `next_runs` an automation that is on has for its cron. */
    nextRuns?: (automation: GlobalAutomationKey, cron: string) => string[]
  } = {},
) {
  let rows = initial
  const patchRequests: { automation: string; body: GlobalAutomationIn }[] = []
  const runRequests: string[] = []

  const find = (key: string) => rows.find((row) => row.automation === key)
  const put = (updated: GlobalAutomation) => {
    rows = rows.map((row) => (row.automation === updated.automation ? updated : row))
  }

  const handlers = [
    http.get("/api/automations", () => HttpResponse.json(rows)),
    http.patch("/api/automations/:automation", async ({ params, request }) => {
      const key = String(params.automation)
      const body = (await request.json()) as GlobalAutomationIn
      patchRequests.push({ automation: key, body })
      const current = find(key)
      if (current === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      if (body.cron != null) {
        const answer = answerCron(current.automation, body.cron)
        if (answer !== undefined && "refuse" in answer) {
          return HttpResponse.json(
            {
              detail: [
                { type: "value_error", loc: ["body", "payload", "cron"], msg: `Value error, ${answer.refuse}` },
              ],
            },
            { status: 422 },
          )
        }
      }
      const enabled = body.enabled ?? current.enabled
      const cron = body.cron ?? current.cron
      const updated: GlobalAutomation = {
        ...current,
        enabled,
        cron,
        next_runs: enabled ? nextRuns(current.automation, cron) : [],
      }
      put(updated)
      return HttpResponse.json(updated)
    }),
    http.post("/api/automations/:automation/run", ({ params }) => {
      const key = String(params.automation)
      runRequests.push(key)
      const current = find(key)
      if (current === undefined) return HttpResponse.json({ detail: "Not Found" }, { status: 404 })
      if (current.running && current.last_run !== null) {
        return HttpResponse.json(current.last_run, { status: 200 })
      }
      const run = makeCronRun({
        kind: "rebase_prs",
        status: "running",
        started_at: new Date().toISOString(),
        finished_at: null,
      })
      put({ ...current, running: true, last_run: run })
      return HttpResponse.json(run, { status: 202 })
    }),
  ]

  return {
    handlers,
    /** Every PATCH seen, in order, with its parsed body. */
    patchRequests,
    /** The automation of every `POST .../run` seen, in order. */
    runRequests,
    /** Ends the run in flight, the way the worker does; later GETs show it finished. */
    finishRun(key: GlobalAutomationKey, overrides: Partial<CronRun> = {}) {
      const current = find(key)
      if (current?.last_run == null) throw new Error(`no run of ${key} to finish`)
      put({
        ...current,
        running: false,
        last_run: {
          ...current.last_run,
          status: "finished",
          finished_at: new Date().toISOString(),
          ...overrides,
        },
      })
    },
    current: () => rows,
  }
}

/** A hunk the way GitHub hands one over: header, then lines marked ` `, `+` or `-`. */
export const DIFF_HUNK = [
  "@@ -10,4 +10,5 @@ def handler(request):",
  "     user = request.user",
  "-    data = load(user)",
  "+    data = load(user, strict=True)",
  "+    log(data)",
  "     return data",
].join("\n")

/**
 * Builds a `CommentTriageJudgement`: a valid comment that needs a code change, with a two-step
 * plan, no background, evidence or suggested reply. Override what the test is about.
 */
export function makeCommentTriageJudgement(
  overrides: Partial<CommentTriageJudgement> = {},
): CommentTriageJudgement {
  return {
    verdict: "valid",
    verdict_reason: "The loader ignores strict mode.",
    needs_code_change: true,
    plan: ["Pass strict=True to load", "Add a test"],
    confidence: 80,
    confidence_reason: "The call site is the only one.",
    background: "",
    suggested_comment: "",
    evidence: [],
    session_id: "sess-triage-1",
    session_name: "keen-lynx",
    triaged_at: "2026-09-13T11:00:00Z",
    ...overrides,
  }
}

let nextCommentFixId = 1

/** Builds a `CommentFixOut`; defaults to one still running on opus, with no session yet. */
export function makeCommentFix(overrides: Partial<CommentFixOut> = {}): CommentFixOut {
  const id = overrides.id ?? nextCommentFixId++
  return {
    id,
    run_id: id,
    status: "running",
    model: "opus",
    commit_sha: "",
    reply_url: "",
    note: "",
    session: null,
    problems: [],
    created_at: "2026-09-13T12:00:00Z",
    updated_at: "2026-09-13T12:00:00Z",
    ...overrides,
  }
}

let nextTriageCommentId = 1

/**
 * Builds a `TriageComment`: an unanswered inline comment by a reviewer on `api/views.py:13`,
 * with `DIFF_HUNK`, no replies, not triaged and never fixed; ids auto-increment per test file.
 */
export function makeTriageComment(overrides: Partial<TriageComment> = {}): TriageComment {
  const id = overrides.id ?? nextTriageCommentId++
  return {
    id,
    github_id: 9000 + id,
    kind: "review_comment",
    author: "reviewer",
    is_bot: false,
    body: `Comment ${id}`,
    path: "api/views.py",
    line: 13,
    url: `https://github.com/mosaic-avantos/avantos/pull/12#discussion_r${9000 + id}`,
    diff_hunk: DIFF_HUNK,
    answered: false,
    replies: [],
    triage: null,
    fix: null,
    ...overrides,
  }
}

/** Builds a `TriagePullRequest`: open PR #`number` with no comments. */
export function makeTriagePullRequest(
  overrides: Partial<TriagePullRequest> & { id: number; number: number },
): TriagePullRequest {
  return {
    repo: "mosaic-avantos/avantos",
    url: `https://github.com/mosaic-avantos/avantos/pull/${overrides.number}`,
    title: `Pull request ${overrides.number}`,
    branch: `brendonkeirle/con-${overrides.number}`,
    state: "open",
    comments: [],
    ...overrides,
  }
}

/**
 * Builds a `TicketCommentTriage`: no pull requests, three models with opus the default, a
 * working directory, and no fix running.
 */
export function makeCommentTriage(overrides: Partial<TicketCommentTriage> = {}): TicketCommentTriage {
  return {
    github_user: "Brendonk13",
    models: ["opus", "sonnet", "haiku"],
    default_model: "opus",
    working_directory: "/home/dev/worktrees/3_lint",
    fix_running: false,
    pull_requests: [],
    ...overrides,
  }
}

/** MSW handler for `GET /api/tickets/:id/comment-triage`; defaults to a ticket with no PRs. */
export function commentTriageHandler(ticketId: number, body: TicketCommentTriage = makeCommentTriage()) {
  return http.get(`/api/tickets/${ticketId}/comment-triage`, () => HttpResponse.json(body))
}

/**
 * Stateful handlers for one ticket's comment triage tab: the GET, `POST .../comment-fixes`
 * and `POST .../comment-triage/refresh`. A fix request is recorded and, unless `refuseFix`
 * gives a `{status, detail}` to answer with instead, marks each named comment's fix
 * `running` with the chosen model and sets `fix_running`, answering 202 with the tab. A
 * refresh answers with the tab, or with `refuseRefresh`'s 502.
 *
 * Usage: `const triage = statefulCommentTriage(7, makeCommentTriage({...})); server.use(...triage.handlers)`.
 */
export function statefulCommentTriage(
  ticketId: number,
  initial: TicketCommentTriage,
  {
    refuseFix = () => undefined,
    refuseRefresh = () => undefined,
  }: {
    refuseFix?: (body: CommentFixIn) => { status: number; detail: string } | undefined
    refuseRefresh?: () => string | undefined
  } = {},
) {
  let triage = initial
  const fixRequests: CommentFixIn[] = []
  let refreshes = 0

  const handlers = [
    http.get(`/api/tickets/${ticketId}/comment-triage`, () => HttpResponse.json(triage)),
    http.post(`/api/tickets/${ticketId}/comment-triage/refresh`, () => {
      refreshes += 1
      const detail = refuseRefresh()
      if (detail !== undefined) return HttpResponse.json({ detail }, { status: 502 })
      return HttpResponse.json(triage)
    }),
    http.post(`/api/tickets/${ticketId}/comment-fixes`, async ({ request }) => {
      const body = (await request.json()) as CommentFixIn
      fixRequests.push(body)
      const refused = refuseFix(body)
      if (refused !== undefined) {
        return HttpResponse.json({ detail: refused.detail }, { status: refused.status })
      }
      triage = {
        ...triage,
        fix_running: true,
        pull_requests: triage.pull_requests.map((pr) => ({
          ...pr,
          comments: pr.comments.map((comment) =>
            body.comment_ids.includes(comment.id)
              ? { ...comment, fix: makeCommentFix({ model: body.model }) }
              : comment,
          ),
        })),
      }
      return HttpResponse.json(triage, { status: 202 })
    }),
  ]

  return {
    handlers,
    /** Parsed bodies of every `POST .../comment-fixes` seen, in order. */
    fixRequests,
    /** How many `POST .../comment-triage/refresh` were seen. */
    refreshCount: () => refreshes,
    /** Replaces what the "server" has, the way GitHub or a finished fix would change it. */
    set(next: TicketCommentTriage) {
      triage = next
    },
    current: () => triage,
  }
}
