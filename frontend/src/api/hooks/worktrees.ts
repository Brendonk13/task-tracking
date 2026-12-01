import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/api/client"
import type { components } from "@/api/schema.d.ts"

export type Worktree = components["schemas"]["Worktree"]
export type Worktrees = components["schemas"]["Worktrees"]

export const worktreesQueryKey = ["worktrees"] as const

/**
 * The worktrees a ticket's sessions can run in, and the directory a form starts on. No
 * `staleTime`: the backend reads them from disk on every call, so each new look should too —
 * a worktree made a minute ago is then on offer.
 *
 * `enabled` lets a caller hold off until the list is really wanted (the import form only asks
 * while its popover is open).
 */
export function useWorktrees({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: worktreesQueryKey,
    enabled,
    queryFn: async (): Promise<Worktrees> => {
      return unwrap(await api.GET("/api/worktrees"), "Failed to load worktrees")
    },
  })
}
