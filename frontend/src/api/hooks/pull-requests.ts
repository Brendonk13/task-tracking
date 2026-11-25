import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap } from "@/api/client"
import type { components } from "@/api/schema.d.ts"

export type PullRequest = components["schemas"]["PullRequestItem"]
export type ExplainDiffIn = components["schemas"]["ExplainDiffIn"]
export type PullRequestCommit = components["schemas"]["PullRequestCommitItem"]
export type PullRequestCommitsPage = components["schemas"]["PullRequestCommitsPage"]
export type CommitRangeExplanation = components["schemas"]["CommitRangeExplanation"]
export type CommitRangeExplanationIn = components["schemas"]["CommitRangeExplanationIn"]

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

/** How many commits one page asks for; the backend caps a page at 100. */
export const COMMITS_PAGE_SIZE = 20

/** How often a PR's range explanations are re-read while one is still pending or running. */
const EXPLANATION_POLL_MS = 5000

export const pullRequestCommitsQueryKey = (pullRequestId: number) =>
  ["pull-requests", pullRequestId, "commits"] as const

export const commitRangeExplanationsQueryKey = (pullRequestId: number) =>
  ["pull-requests", pullRequestId, "commit-explanations"] as const

/**
 * The `detail` the backend put on an error response, if it put one there. The 400s and 502s
 * of the commit endpoints say exactly what went wrong ("base is not an ancestor of head…",
 * what `gh` printed), and that sentence is worth more to a person than a generic failure.
 */
function errorDetail(error: unknown): string | undefined {
  if (typeof error === "object" && error !== null && "detail" in error) {
    const { detail } = error as { detail: unknown }
    if (typeof detail === "string" && detail !== "") return detail
  }
  return undefined
}

/**
 * A PR's commits, newest first, a page at a time. Every page is read live from GitHub by the
 * backend, so nothing here polls: a range's progress comes from
 * `useCommitRangeExplanations`, which is a database read.
 */
export function usePullRequestCommits(pullRequestId: number) {
  return useInfiniteQuery({
    queryKey: pullRequestCommitsQueryKey(pullRequestId),
    initialPageParam: 0,
    queryFn: async ({ pageParam }): Promise<PullRequestCommitsPage> => {
      const result = await api.GET("/api/pull-requests/{pull_request_id}/commits", {
        params: {
          path: { pull_request_id: pullRequestId },
          query: { offset: pageParam, limit: COMMITS_PAGE_SIZE },
        },
      })
      return unwrap(result, errorDetail(result.error) ?? "Failed to load commits")
    },
    getNextPageParam: (lastPage) => lastPage.next_offset ?? undefined,
  })
}

const isInFlight = (explanation: CommitRangeExplanation) =>
  explanation.status === "pending" || explanation.status === "running"

/**
 * Every range of a PR anyone asked to have explained. While any of them is still pending or
 * running the list is polled, since the cron finishes them on its own; once none is, there is
 * nothing to wait for and the polling stops.
 */
export function useCommitRangeExplanations(pullRequestId: number) {
  return useQuery({
    queryKey: commitRangeExplanationsQueryKey(pullRequestId),
    queryFn: async (): Promise<CommitRangeExplanation[]> => {
      return unwrap(
        await api.GET("/api/pull-requests/{pull_request_id}/commit-explanations", {
          params: { path: { pull_request_id: pullRequestId } },
        }),
        "Failed to load commit explanations",
      )
    },
    refetchInterval: (query) =>
      (query.state.data ?? []).some(isInFlight) ? EXPLANATION_POLL_MS : false,
  })
}

/**
 * Asks for the change from `base_sha` to `head_sha` to be explained, or retries a failed one.
 * The backend answers with the one row for that range whether it made it or already had it,
 * so pressing twice is harmless. A refused range throws with the backend's own reason.
 */
export function useExplainCommitRange(pullRequestId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (range: CommitRangeExplanationIn): Promise<CommitRangeExplanation> => {
      const result = await api.POST(
        "/api/pull-requests/{pull_request_id}/commit-explanations",
        { params: { path: { pull_request_id: pullRequestId } }, body: range },
      )
      return unwrap(result, errorDetail(result.error) ?? "Failed to ask for an explanation")
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: commitRangeExplanationsQueryKey(pullRequestId),
      })
      void queryClient.invalidateQueries({ queryKey: pullRequestCommitsQueryKey(pullRequestId) })
    },
  })
}
