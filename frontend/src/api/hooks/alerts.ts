import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap } from "@/api/client"
import type { components } from "@/api/schema.d.ts"

export type AlertsSummary = components["schemas"]["AlertsSummary"]

export const alertsSummaryQueryKey = ["alerts", "summary"] as const

export function useAlertsSummary() {
  return useQuery({
    queryKey: alertsSummaryQueryKey,
    queryFn: async (): Promise<AlertsSummary> => {
      return unwrap(await api.GET("/api/alerts/summary"), "Failed to load alerts summary")
    },
  })
}

export type Alert = components["schemas"]["Alert"]

/** Prefix shared by both lists (visible and hidden), so one invalidation refreshes both. */
export const alertsListQueryKey = ["alerts", "list"] as const

export function alertsQueryKey(hidden: boolean) {
  return [...alertsListQueryKey, { hidden }] as const
}

/**
 * The visible alerts (viewed or not), or with `hidden` the hidden log. The backend does the
 * filtering and the newest-first sort.
 */
export function useAlerts(hidden = false) {
  return useQuery({
    queryKey: alertsQueryKey(hidden),
    queryFn: async (): Promise<Alert[]> => {
      return unwrap(
        await api.GET("/api/alerts", { params: { query: { hidden } } }),
        "Failed to load alerts",
      )
    },
  })
}

function useInvalidateAlerts() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: alertsListQueryKey })
    void queryClient.invalidateQueries({ queryKey: alertsSummaryQueryKey })
  }
}

/**
 * Hides one alert: it moves from the main list to the hidden log. Both lists are refetched
 * rather than patched here; the summary follows, since hiding also counts as viewing.
 */
export function useHideAlert() {
  const invalidate = useInvalidateAlerts()
  return useMutation({
    mutationFn: async (alertId: number): Promise<Alert> => {
      return unwrap(
        await api.POST("/api/alerts/{alert_id}/hide", {
          params: { path: { alert_id: alertId } },
        }),
        "Failed to hide alert",
      )
    },
    onSuccess: invalidate,
  })
}

export type ViewAllAlerts = components["schemas"]["ViewAllAlerts"]

/**
 * Marks every unviewed alert up to `upToId`, the newest one on screen, as viewed. The
 * alerts stay listed; only the badge clears. An alert a cron raised after the page loaded
 * has a higher id, so it stays unviewed until someone sees it.
 */
export function useViewAllAlerts() {
  const invalidate = useInvalidateAlerts()
  return useMutation({
    mutationFn: async (upToId: number): Promise<ViewAllAlerts> => {
      return unwrap(
        await api.POST("/api/alerts/view-all", {
          params: { query: { up_to_id: upToId } },
        }),
        "Failed to mark alerts viewed",
      )
    },
    onSuccess: invalidate,
  })
}
