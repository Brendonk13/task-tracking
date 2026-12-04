import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, errorDetail, unwrap } from "@/api/client"
import type { components } from "@/api/schema.d.ts"
import { ticketDetailQueryKey } from "@/api/hooks/tickets"

export type TicketCommentTriage = components["schemas"]["TicketCommentTriage"]
export type TriagePullRequest = components["schemas"]["TriagePullRequest"]
export type TriageComment = components["schemas"]["TriageComment"]
export type TriageCommentReply = components["schemas"]["TriageCommentReply"]
export type CommentTriageJudgement = components["schemas"]["CommentTriageJudgement"]
export type CommentFix = components["schemas"]["CommentFixOut"]
export type CommentFixSession = components["schemas"]["CommentFixSession"]
export type CommentFixIn = components["schemas"]["CommentFixIn"]

export const commentTriageQueryKey = (ticketId: number) =>
  ["tickets", "comment-triage", ticketId] as const

/** How often the tab is re-read while a fix session works. */
const FIX_POLL_MS = 5000

/** Whether a fix session is still working on this ticket, by the flag or by any card. */
export function hasFixInFlight(triage: TicketCommentTriage | undefined): boolean {
  if (triage === undefined) return false
  if (triage.fix_running) return true
  return triage.pull_requests.some((pr) =>
    pr.comments.some((comment) => comment.fix?.status === "running"),
  )
}

/**
 * The review comments on a ticket's pull requests, each with what the triage session judged
 * and its newest fix. A fix is finished by a detached worker, so while one runs the tab is
 * polled; once none is, there is nothing to wait for and it stops.
 */
export function useCommentTriage(ticketId: number, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: commentTriageQueryKey(ticketId),
    enabled,
    queryFn: async (): Promise<TicketCommentTriage> => {
      return unwrap(
        await api.GET("/api/tickets/{ticket_id}/comment-triage", {
          params: { path: { ticket_id: ticketId } },
        }),
        "Failed to load the review comments",
      )
    },
    refetchInterval: (query) => (hasFixInFlight(query.state.data) ? FIX_POLL_MS : false),
  })
}

/**
 * Re-reads the ticket's open pull requests from GitHub now, rather than waiting for the next
 * triage: new comments, and the code of comments stored before it was kept, show up. Nothing
 * is judged and no session starts. A PR GitHub would not give rejects with what `gh` said;
 * whatever the other PRs gave was stored anyway, so the tab is re-read on failure too.
 */
export function useRefreshCommentTriage(ticketId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (): Promise<TicketCommentTriage> => {
      const response = await api.POST("/api/tickets/{ticket_id}/comment-triage/refresh", {
        params: { path: { ticket_id: ticketId } },
      })
      // Widened to `unknown`: the OpenAPI document declares no error response for this route,
      // but a PR that could not be read answers 502 with a `detail`.
      const error: unknown = response.error
      return unwrap(response, errorDetail(error) ?? "Could not refresh from GitHub.")
    },
    onSuccess: (triage) => {
      queryClient.setQueryData(commentTriageQueryKey(ticketId), triage)
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: commentTriageQueryKey(ticketId) })
    },
  })
}

/**
 * Starts one session that fixes the given comments, all on one pull request, with `model`.
 * The answer is the tab afresh, with the new fixes `running`, so the cards say so at once and
 * polling starts. A fix that cannot start (no working directory, a comment on another PR, a
 * fix already running) rejects with the backend's own sentence.
 */
export function useStartCommentFix(ticketId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      commentIds,
      model,
    }: {
      commentIds: number[]
      model: string
    }): Promise<TicketCommentTriage> => {
      const response = await api.POST("/api/tickets/{ticket_id}/comment-fixes", {
        params: { path: { ticket_id: ticketId } },
        body: { comment_ids: commentIds, model } satisfies CommentFixIn,
      })
      // Widened to `unknown`: the OpenAPI document declares no error response for this route,
      // but a fix that cannot start answers 400 or 409 with a `detail`.
      const error: unknown = response.error
      return unwrap(response, errorDetail(error) ?? "Could not start the fix.")
    },
    onSuccess: (triage) => {
      queryClient.setQueryData(commentTriageQueryKey(ticketId), triage)
      // The fix run shows on the ticket too (its sessions, its timeline); refresh it.
      void queryClient.invalidateQueries({ queryKey: ticketDetailQueryKey(ticketId) })
    },
  })
}
