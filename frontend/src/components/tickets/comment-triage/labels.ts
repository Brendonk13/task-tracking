import type { TriageComment, TriagePullRequest } from "@/api/hooks/comment-triage"

/** What each kind of GitHub comment is called on a card. */
export const KIND_LABEL: Record<string, string> = {
  review_comment: "Inline",
  issue_comment: "Conversation",
  review: "Review",
}

export function kindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind
}

/** A verdict's badge colours; one the triage skill made up falls back to plain outline. */
const VERDICT_CLASS_NAME: Record<string, string> = {
  valid: "bg-emerald-500/15 text-emerald-700 border-emerald-500/30 dark:text-emerald-300",
  "partially-valid": "bg-amber-500/15 text-amber-700 border-amber-500/30 dark:text-amber-300",
  invalid: "bg-destructive/15 text-destructive border-destructive/30",
  "needs-clarification": "bg-sky-500/15 text-sky-700 border-sky-500/30 dark:text-sky-300",
}

/** The skill writes verdicts loosely ("Partially valid", "partially_valid"); read them as one. */
export function normalizeVerdict(verdict: string): string {
  return verdict.trim().toLowerCase().replace(/[\s_]+/g, "-")
}

export function verdictClassName(verdict: string): string {
  return VERDICT_CLASS_NAME[normalizeVerdict(verdict)] ?? "text-foreground"
}

/** The verdict as a person reads it: "partially-valid" → "Partially valid". */
export function verdictLabel(verdict: string): string {
  const words = normalizeVerdict(verdict).replace(/-/g, " ")
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/** Where the line a comment is about reads, e.g. `api/views.py:42`; empty for a PR-wide one. */
export function commentLocation(comment: TriageComment): string {
  if (comment.path === "") return ""
  return comment.line === null ? comment.path : `${comment.path}:${comment.line}`
}

/** The page on GitHub that shows one commit of a pull request. */
export function commitUrl(pullRequest: TriagePullRequest, sha: string): string {
  return `${pullRequest.url}/commits/${sha}`
}

export const SHORT_SHA_LENGTH = 7
