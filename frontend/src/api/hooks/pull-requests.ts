import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap } from "@/api/client"
import type { components } from "@/api/schema.d.ts"

export type PullRequest = components["schemas"]["PullRequestItem"]
export type ExplainDiffIn = components["schemas"]["ExplainDiffIn"]

export const pullRequestsQueryKey = ["pull-requests", "list"] as const

export function usePullRequests({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: pullRequestsQueryKey,
    enabled,
    queryFn: async (): Promise<PullRequest[]> => {
      return unwrap(await api.GET("/api/pull-requests"), "Failed to load pull requests")
    },
  })
}

/**
 * Sets how often, in minutes, the explain-diffs cron looks at one PR; `null` turns it off.
 * The setting lives on the PR row, so the listing is refetched to show it.
 */
export function useSetExplainDiffInterval() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      pullRequestId,
      intervalMinutes,
    }: {
      pullRequestId: number
      intervalMinutes: number | null
    }): Promise<PullRequest> => {
      return unwrap(
        await api.PUT("/api/pull-requests/{pull_request_id}/explain-diff", {
          params: { path: { pull_request_id: pullRequestId } },
          body: { interval_minutes: intervalMinutes } satisfies ExplainDiffIn,
        }),
        "Failed to save the explain-diff interval",
      )
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: pullRequestsQueryKey })
    },
  })
}
