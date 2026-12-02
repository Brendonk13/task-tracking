import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, errorDetail, unwrap, validationMessage } from "@/api/client"
import type { components } from "@/api/schema.d.ts"
import type { CronRun } from "@/api/hooks/crons"

export type GlobalAutomation = components["schemas"]["GlobalAutomation"]
export type GlobalAutomationIn = components["schemas"]["GlobalAutomationIn"]
/** The name a global automation goes by in its URL, e.g. "rebase_prs". */
export type GlobalAutomationKey = GlobalAutomation["automation"]

export const globalAutomationsQueryKey = ["automations", "list"] as const

/** How often the list is re-read while one of its automations is running. */
const RUNNING_POLL_MS = 5000

/**
 * The automations that apply to every repo rather than to one ticket. A run is done by a
 * detached worker and finishes on its own, so while any of them is running the list is
 * polled; once none is, there is nothing to wait for and the polling stops.
 */
export function useGlobalAutomations() {
  return useQuery({
    queryKey: globalAutomationsQueryKey,
    queryFn: async (): Promise<GlobalAutomation[]> => {
      return unwrap(await api.GET("/api/automations"), "Failed to load automations")
    },
    refetchInterval: (query) =>
      query.state.data?.some((automation) => automation.running) === true ? RUNNING_POLL_MS : false,
  })
}

/** Puts one automation, as the backend answered with it, in place in the cached list. */
function replaceInList(
  list: GlobalAutomation[] | undefined,
  updated: GlobalAutomation,
): GlobalAutomation[] | undefined {
  return list?.map((item) => (item.automation === updated.automation ? updated : item))
}

/**
 * Sends only what is being changed — `enabled`, or `cron` — and the answer is the automation
 * with its `next_runs` worked out afresh, which replaces it in the cached list.
 *
 * An expression the backend cannot schedule is refused with 422, and the error is its reason
 * ("bad minute"), as on a ticket's schedules.
 */
export function useSetGlobalAutomation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (vars: {
      automation: GlobalAutomationKey
      changes: GlobalAutomationIn
    }): Promise<GlobalAutomation> => {
      const response = await api.PATCH("/api/automations/{automation}", {
        params: { path: { automation: vars.automation } },
        body: vars.changes,
      })
      // Widened to `unknown`: the OpenAPI document declares no error response for this route,
      // so the generated type says there can be none, but a refused expression answers 422.
      const error: unknown = response.error
      if (error !== undefined) {
        throw new Error(validationMessage(error) ?? errorDetail(error) ?? "Could not save the automation.")
      }
      return unwrap(response, "Could not save the automation.")
    },
    onSuccess: (updated) => {
      queryClient.setQueryData<GlobalAutomation[]>(globalAutomationsQueryKey, (list) =>
        replaceInList(list, updated),
      )
    },
  })
}

/**
 * Runs one global automation now, whether or not it is switched on. The answer is the run
 * (started, or the one already going, which a second press joins); the list is re-read at
 * once so it reads `running` and `useGlobalAutomations` starts polling.
 */
export function useRunGlobalAutomation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (automation: GlobalAutomationKey): Promise<CronRun> => {
      const response = await api.POST("/api/automations/{automation}/run", {
        params: { path: { automation } },
      })
      return unwrap(response, errorDetail(response.error) ?? "Could not start the run.")
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: globalAutomationsQueryKey })
    },
  })
}
