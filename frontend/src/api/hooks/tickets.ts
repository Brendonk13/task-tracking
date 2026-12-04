import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, errorDetail, unwrap, validationMessage } from "@/api/client"
import type { components, paths } from "@/api/schema.d.ts"
import { alertsListQueryKey, alertsSummaryQueryKey } from "@/api/hooks/alerts"
import { statusesQueryKey } from "@/api/hooks/statuses"

export type TicketsSummary = components["schemas"]["TicketsSummary"]

export const ticketsSummaryQueryKey = ["tickets", "summary"] as const

export function useTicketsSummary() {
  return useQuery({
    queryKey: ticketsSummaryQueryKey,
    queryFn: async (): Promise<TicketsSummary> => {
      return unwrap(await api.GET("/api/tickets/summary"), "Failed to load tickets summary")
    },
  })
}

export type TicketListItem = components["schemas"]["TicketListItem"]
export type TicketListQuery = NonNullable<
  paths["/api/tickets"]["get"]["parameters"]["query"]
>

export const ticketsListQueryKey = ["tickets", "list"] as const

export function useTickets(query: TicketListQuery) {
  return useQuery({
    queryKey: [...ticketsListQueryKey, query] as const,
    placeholderData: keepPreviousData,
    queryFn: async (): Promise<TicketListItem[]> => {
      return unwrap(await api.GET("/api/tickets", { params: { query } }), "Failed to load tickets")
    },
  })
}

export type TicketDetail = components["schemas"]["TicketDetail"]
export type TimelineEntry = components["schemas"]["TimelineEntry"]

export const ticketDetailQueryKey = (id: number) => ["tickets", "detail", id] as const

/** How often a ticket is re-read while one of its on-demand runs is in flight. */
const AUTOMATION_RUN_POLL_MS = 5000

/**
 * Whether anything a person ran on this ticket by hand is still running: an automation, a
 * requirements or questions check, a section of the brief, or a custom prompt, which all go
 * through the same on-demand machinery.
 */
export function hasAutomationRunInFlight(ticket: TicketDetail | undefined): boolean {
  if (ticket === undefined) return false
  return [
    ...Object.values(ticket.automation_runs),
    ...Object.values(ticket.check_runs),
    ...Object.values(ticket.brief_section_runs),
    // A run asked about one requirement or question is shown on that row.
    ...ticket.requirements.map((requirement) => requirement.last_run),
    ...ticket.questions.map((question) => question.last_run),
    ...ticket.prompt_runs,
  ].some((run) => run?.status === "running")
}

/**
 * One ticket. A detached worker finishes an on-demand run on its own, so while one is running
 * the ticket is polled; once none is, there is nothing to wait for and it stops.
 */
export function useTicket(id: number) {
  return useQuery({
    queryKey: ticketDetailQueryKey(id),
    queryFn: async (): Promise<TicketDetail> => {
      return unwrap(await api.GET("/api/tickets/{ticket_id}", {
        params: { path: { ticket_id: id } },
      }), "Failed to load ticket")
    },
    refetchInterval: (query) =>
      hasAutomationRunInFlight(query.state.data) ? AUTOMATION_RUN_POLL_MS : false,
  })
}

export type CommentIn = components["schemas"]["CommentIn"]
export type StatusChangeIn = components["schemas"]["StatusChangeIn"]
export type NeedsHumanEyesIn = components["schemas"]["NeedsHumanEyesIn"]

const HUMAN = "human"

type ApiResult = { data?: TicketDetail; error?: unknown }

/**
 * A human-actor mutation on one ticket. Every mutating endpoint returns the updated
 * `TicketDetail` (A3), which replaces the cached detail so the page re-renders at once.
 */
function useTicketMutation<TVars>(
  id: number,
  request: (vars: TVars) => Promise<ApiResult>,
  /** Extra query keys to invalidate on success, beyond the list and summary. */
  alsoInvalidate: readonly (readonly unknown[])[] = [],
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (vars: TVars): Promise<TicketDetail> => {
      return unwrap(await request(vars), "Ticket update failed")
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
      // The list rows and the sidebar badge derive from the same ticket; refresh them.
      void queryClient.invalidateQueries({ queryKey: ticketsListQueryKey })
      void queryClient.invalidateQueries({ queryKey: ticketsSummaryQueryKey })
      for (const queryKey of alsoInvalidate) void queryClient.invalidateQueries({ queryKey })
    },
  })
}

export function useAddComment(id: number) {
  return useTicketMutation(
    id,
    (body: string) =>
      api.POST("/api/tickets/{ticket_id}/comments", {
        params: { path: { ticket_id: id } },
        body: { body, actor_session_id: HUMAN } satisfies CommentIn,
      }),
  )
}

export function useChangeStatus(id: number) {
  return useTicketMutation(
    id,
    (vars: { status: string; reason: string }) =>
      api.POST("/api/tickets/{ticket_id}/status", {
        params: { path: { ticket_id: id } },
        body: { ...vars, actor_session_id: HUMAN } satisfies StatusChangeIn,
      }),
    // A brand-new custom status must show up in the select's options.
    [statusesQueryKey],
  )
}

export function useSetNeedsHumanEyes(id: number) {
  return useTicketMutation(
    id,
    (value: boolean) =>
      api.POST("/api/tickets/{ticket_id}/needs-human-eyes", {
        params: { path: { ticket_id: id } },
        body: { value, actor_session_id: HUMAN } satisfies NeedsHumanEyesIn,
      }),
  )
}

export type TicketPatch = components["schemas"]["TicketPatch"]

/**
 * Points the ticket's sessions at another checkout; blank means the backend's default one. A
 * path that is not a directory on the backend's machine is refused with 400, and the error is
 * the backend's reason, so the person can fix what they typed.
 */
export function useSetWorkingDirectory(id: number) {
  return useTicketMutation(id, async (workingDirectory: string) => {
    const response = await api.PATCH("/api/tickets/{ticket_id}", {
      params: { path: { ticket_id: id } },
      body: { working_directory: workingDirectory, actor_session_id: HUMAN } satisfies TicketPatch,
    })
    // Widened to `unknown`: the OpenAPI document declares no error response for this route.
    const error: unknown = response.error
    if (error !== undefined) {
      throw new Error(
        errorDetail(error) ?? validationMessage(error) ?? "Could not change the working directory.",
      )
    }
    return response
  })
}

export type TicketAutomations = components["schemas"]["TicketAutomations"]
export type TicketAutomationSchedule = components["schemas"]["TicketAutomationSchedule"]
export type TicketAutomationsIn = components["schemas"]["TicketAutomationsIn"]
/** What one save changes: per schedule, an `enabled` and/or a `cron`. */
export type TicketScheduleChanges = Omit<TicketAutomationsIn, "actor_session_id">

/**
 * Sends only what is being changed — one schedule's `enabled`, or its `cron` — and the backend
 * leaves everything else as it is. The answer carries each schedule's `next_runs` worked out
 * afresh, so the page shows when a schedule just turned on will first fire without asking.
 *
 * An expression the backend cannot schedule is refused with 422, and the error is its reason
 * ("bad minute"): the person who typed it is still looking at the field and can fix it.
 */
export function useSetTicketAutomations(id: number) {
  return useTicketMutation(id, async (changes: TicketScheduleChanges) => {
    const response = await api.PATCH("/api/tickets/{ticket_id}/automations", {
      params: { path: { ticket_id: id } },
      body: { ...changes, actor_session_id: HUMAN } satisfies TicketAutomationsIn,
    })
    // Widened to `unknown`: the OpenAPI document declares no error response for this route,
    // so the generated type says there can be none, but a refused expression answers 422.
    const error: unknown = response.error
    if (error !== undefined) {
      throw new Error(validationMessage(error) ?? errorDetail(error) ?? "Could not save the schedule.")
    }
    return response
  })
}

export type AutomationRun = components["schemas"]["AutomationRun"]
export type Automation = components["schemas"]["Automation"]

/**
 * Runs one automation on a ticket now, whatever its schedule says (a brief has none). The
 * backend answers with the ticket, whose `automation_runs` already shows the run in flight (or
 * the one that was already going, which a second press joins), so the page reads "Running…"
 * at once and `useTicket` starts polling. A run that cannot be made — no Linear issue to brief, no open pull request —
 * rejects with the backend's own sentence.
 */
export function useRunTicketAutomation(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (automation: Automation): Promise<TicketDetail> => {
      const response = await api.POST("/api/tickets/{ticket_id}/automations/{automation}/run", {
        params: { path: { ticket_id: id, automation } },
      })
      return unwrap(response, errorDetail(response.error) ?? "Could not start the run.")
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
    },
  })
}

export type BriefSection = components["schemas"]["BriefSection"]

/**
 * Writes one tab of the ticket's brief now, in a session of its own. It behaves as
 * `useRunTicketAutomation` does: the answer is the ticket, with `brief_section_runs` showing the
 * run in flight (or the one already going, which a second press joins), and a ticket with no
 * Linear issue rejects with the backend's own sentence.
 */
export function useRunBriefSection(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (section: BriefSection): Promise<TicketDetail> => {
      const response = await api.POST("/api/tickets/{ticket_id}/brief-sections/{section}/run", {
        params: { path: { ticket_id: id, section } },
      })
      return unwrap(response, errorDetail(response.error) ?? "Could not start the run.")
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
    },
  })
}

export type PromptRun = components["schemas"]["PromptRun"]
export type TicketPromptIn = components["schemas"]["TicketPromptIn"]

/**
 * Starts a Claude Code session on the ticket with what a person typed, in the ticket's own
 * working directory. Nothing is joined: every press is a new run, listed first in the answer's
 * `prompt_runs`. A blank prompt, or a ticket with no working directory, rejects with the
 * backend's own sentence.
 */
export function useStartTicketPrompt(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (prompt: string): Promise<TicketDetail> => {
      const response = await api.POST("/api/tickets/{ticket_id}/prompts", {
        params: { path: { ticket_id: id } },
        body: { prompt } satisfies TicketPromptIn,
      })
      return unwrap(response, errorDetail(response.error) ?? "Could not start the session.")
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
    },
  })
}

export type Requirement = components["schemas"]["Requirement"]
export type RequirementKind = components["schemas"]["RequirementKind"]
export type RequirementVerdict = components["schemas"]["RequirementVerdict"]
export type RequirementCheck = components["schemas"]["RequirementCheck"]
export type RequirementIn = components["schemas"]["RequirementIn"]
export type Question = components["schemas"]["Question"]
export type QuestionAnswer = components["schemas"]["QuestionAnswer"]
export type QuestionIn = components["schemas"]["QuestionIn"]
export type TicketCheck = components["schemas"]["TicketCheck"]

/**
 * There is no edit: a verdict is about the exact words it was given, so new wording is a
 * removal and an addition, and the old verdicts go with the old words.
 */
export function useAddRequirement(id: number) {
  return useTicketMutation(
    id,
    (vars: { kind: RequirementKind; text: string }) =>
      api.POST("/api/tickets/{ticket_id}/requirements", {
        params: { path: { ticket_id: id } },
        body: { ...vars, actor_session_id: HUMAN } satisfies RequirementIn,
      }),
  )
}

/** A DELETE carries no body, so the actor goes in the query string. */
export function useRemoveRequirement(id: number) {
  return useTicketMutation(
    id,
    (requirementId: number) =>
      api.DELETE("/api/tickets/{ticket_id}/requirements/{requirement_id}", {
        params: {
          path: { ticket_id: id, requirement_id: requirementId },
          query: { actor_session_id: HUMAN },
        },
      }),
  )
}

export function useAddQuestion(id: number) {
  return useTicketMutation(
    id,
    (text: string) =>
      api.POST("/api/tickets/{ticket_id}/questions", {
        params: { path: { ticket_id: id } },
        body: { text, actor_session_id: HUMAN } satisfies QuestionIn,
      }),
  )
}

export function useRemoveQuestion(id: number) {
  return useTicketMutation(
    id,
    (questionId: number) =>
      api.DELETE("/api/tickets/{ticket_id}/questions/{question_id}", {
        params: {
          path: { ticket_id: id, question_id: questionId },
          query: { actor_session_id: HUMAN },
        },
      }),
  )
}

/**
 * Starts the session that works through one of the ticket's lists: says whether each
 * requirement is satisfied, or answers each question. It behaves as `useRunTicketAutomation`
 * does — the answer is the ticket with `check_runs` showing the run in flight (or the one
 * already going, which a second press joins) — and a list with nothing on it rejects with the
 * backend's own sentence.
 */
export function useRunTicketCheck(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (check: TicketCheck): Promise<TicketDetail> => {
      const response = await api.POST("/api/tickets/{ticket_id}/checks/{check}/run", {
        params: { path: { ticket_id: id, check } },
      })
      return unwrap(response, errorDetail(response.error) ?? "Could not start the run.")
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
    },
  })
}

/**
 * Puts one requirement or question to a session of its own: the whole-list run narrowed to that
 * row. Its state comes back as the row's `last_run`; like the list's button, a second press
 * while it runs joins it.
 */
export function useRunTicketCheckItem(id: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      check,
      itemId,
    }: {
      check: TicketCheck
      itemId: number
    }): Promise<TicketDetail> => {
      const fallback = "Could not start the run."
      if (check === "requirements") {
        const response = await api.POST(
          "/api/tickets/{ticket_id}/requirements/{requirement_id}/check",
          { params: { path: { ticket_id: id, requirement_id: itemId } } },
        )
        return unwrap(response, errorDetail(response.error) ?? fallback)
      }
      const response = await api.POST("/api/tickets/{ticket_id}/questions/{question_id}/ask", {
        params: { path: { ticket_id: id, question_id: itemId } },
      })
      return unwrap(response, errorDetail(response.error) ?? fallback)
    },
    onSuccess: (detail) => {
      queryClient.setQueryData(ticketDetailQueryKey(id), detail)
    },
  })
}

export type TicketImportIn = components["schemas"]["TicketImportIn"]
export type TicketImportResult = components["schemas"]["TicketImportResult"]

export type TicketAutomationSwitches = components["schemas"]["TicketAutomationSwitches"]

/**
 * Imports one Linear issue by URL, with the schedules it should start with switched on. Those
 * go in the same request as the import, not in a PATCH afterwards, so a person importing a
 * ticket they are about to work on does not have to open it to start its triage. Only the
 * switches that are on are named: one left out is off, as on every new ticket.
 *
 * `workingDirectory` is where the new ticket's sessions run; left out (or blank) the backend
 * uses its default checkout. Like the switches, it only applies to a ticket this call makes.
 *
 * The answer is the one result for that URL; `outcome` says whether a ticket was made, and a
 * URL the backend could not use is an answer (`invalid_url`, `not_found`), not an error. Only
 * a refused request rejects, with the backend's own sentence when it sent one.
 */
export function useImportTicket() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (vars: {
      url: string
      automations: Record<keyof TicketAutomations, boolean>
      workingDirectory?: string
    }): Promise<TicketImportResult> => {
      const fallback = "Could not import the ticket."
      const switchedOn: TicketAutomationSwitches = Object.fromEntries(
        Object.entries(vars.automations).filter(([, on]) => on),
      )
      const response = await api.POST("/api/tickets/import", {
        body: {
          urls: [vars.url],
          // No key at all when nothing is switched on: the new ticket starts like any other.
          ...(Object.keys(switchedOn).length > 0 ? { automations: switchedOn } : {}),
          // No key at all rather than "": the request reads as the backend default, plainly.
          ...(vars.workingDirectory ? { working_directory: vars.workingDirectory } : {}),
          actor_session_id: HUMAN,
        } satisfies TicketImportIn,
      })
      const [result] = unwrap(response, errorDetail(response.error) ?? fallback)
      if (result === undefined) throw new Error(fallback)
      return result
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ticketsListQueryKey })
      void queryClient.invalidateQueries({ queryKey: ticketsSummaryQueryKey })
      // A new ticket raises a `new_ticket` alert, so the alerts page and its badge moved too.
      void queryClient.invalidateQueries({ queryKey: alertsListQueryKey })
      void queryClient.invalidateQueries({ queryKey: alertsSummaryQueryKey })
    },
  })
}
