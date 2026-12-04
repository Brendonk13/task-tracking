import { ExternalLink } from "lucide-react"
import type { TicketDetail } from "@/api/hooks/tickets"

type TicketPullRequest = TicketDetail["pull_requests"][number]

// Open PRs first, so the live one is the first link; the rest keep the payload's order.
function openFirst(pullRequests: TicketPullRequest[]): TicketPullRequest[] {
  return [
    ...pullRequests.filter((pr) => pr.state === "open"),
    ...pullRequests.filter((pr) => pr.state !== "open"),
  ]
}

// One "PR #<number>" link per pull request on the ticket, for the page header. A PR that is
// not open says its state in the link text, so a merged or closed one is not mistaken for the
// live one. Renders nothing when the ticket has no PRs; the parent lays the links out.
export function PullRequestLinks({ pullRequests }: { pullRequests: TicketPullRequest[] }) {
  return openFirst(pullRequests).map((pullRequest) => (
    <a
      key={pullRequest.id}
      href={pullRequest.url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
    >
      PR #{pullRequest.number}
      {pullRequest.state !== "open" && (
        // The space is for the accessible name; the flex gap does the visual spacing.
        <>
          {" "}
          <span className="text-muted-foreground">({pullRequest.state})</span>
        </>
      )}
      <ExternalLink aria-hidden="true" className="size-3.5" />
    </a>
  ))
}
