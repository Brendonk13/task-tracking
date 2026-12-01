import { useEffect, useRef } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { ExternalLink, Play } from "lucide-react"
import { alertsListQueryKey, alertsSummaryQueryKey } from "@/api/hooks/alerts"
import { pullRequestsQueryKey } from "@/api/hooks/pull-requests"
import {
  hasAutomationRunInFlight,
  ticketsListQueryKey,
  ticketsSummaryQueryKey,
  useRunTicketAutomation,
  useSetTicketAutomations,
  type TicketDetail,
} from "@/api/hooks/tickets"
import { AutomationCheckboxes } from "@/components/tickets/AutomationCheckboxes"
import { LastRun, RelativeTime, RunSessions } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
import { AUTOMATIONS, type Automation } from "@/lib/automations"

/**
 * The newest explanation of any of the ticket's pull requests: a button that opens it, when
 * it was written, and the commit it explains — so a push since then is visible at a glance.
 */
function LatestExplanation({ ticket }: { ticket: TicketDetail }) {
  const latest = ticket.latest_explanation
  if (latest === null) return null
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button asChild variant="outline" size="xs">
        <a
          href={`/api/tickets/${ticket.id}/explanation`}
          target="_blank"
          rel="noopener noreferrer"
        >
          View latest explanation
          <ExternalLink aria-hidden="true" />
        </a>
      </Button>
      <span data-slot="latest-explanation" className="text-muted-foreground">
        Ran <RelativeTime iso={latest.explained_at} /> on commit{" "}
        <a
          href={`${latest.pull_request_url}/commits/${latest.head_sha}`}
          target="_blank"
          rel="noopener noreferrer"
          title={latest.head_sha}
          className="font-mono text-foreground underline-offset-4 hover:underline"
        >
          {latest.head_sha.slice(0, 7)}
        </a>{" "}
        of PR #{latest.pull_request_number}
      </span>
    </div>
  )
}

/**
 * Runs one automation on this ticket now. It works whether or not the box beside it is
 * ticked: the box is what the cron does unasked, and pressing this is asking.
 */
function RunControls({ ticket, automation }: { ticket: TicketDetail; automation: Automation }) {
  const runAutomation = useRunTicketAutomation(ticket.id)
  const last = ticket.automation_runs[automation]
  const running = last?.status === "running"

  return (
    <div className="mt-1 flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-label={`Run ${AUTOMATIONS[automation].label} now`}
          disabled={running || runAutomation.isPending}
          onClick={() => runAutomation.mutate(automation)}
        >
          <Play aria-hidden="true" />
          {running ? "Running…" : "Run now"}
        </Button>
        {last !== null && <LastRun run={last} />}
        {runAutomation.isError && (
          <span role="alert" className="basis-full text-destructive">
            {runAutomation.error.message}
          </span>
        )}
      </div>
      {last !== null && <RunSessions run={last} />}
      {automation === "explain_diff" && <LatestExplanation ticket={ticket} />}
    </div>
  )
}

/**
 * A run changes more than the ticket: a triage flags it and raises an alert, an explanation
 * lands on a pull request row, and a requirements or questions check that fails leaves an
 * alert. So when the last run in flight ends, what those pages read is refetched too.
 */
function useRefreshWhenRunsEnd(ticket: TicketDetail) {
  const queryClient = useQueryClient()
  const inFlight = hasAutomationRunInFlight(ticket)
  const wasInFlight = useRef(inFlight)

  useEffect(() => {
    if (wasInFlight.current && !inFlight) {
      for (const queryKey of [
        pullRequestsQueryKey,
        ticketsListQueryKey,
        ticketsSummaryQueryKey,
        alertsListQueryKey,
        alertsSummaryQueryKey,
      ]) {
        void queryClient.invalidateQueries({ queryKey })
      }
    }
    wasInFlight.current = inFlight
  }, [inFlight, queryClient])
}

export function TicketAutomations({ ticket }: { ticket: TicketDetail }) {
  const setAutomations = useSetTicketAutomations(ticket.id)
  useRefreshWhenRunsEnd(ticket)

  return (
    <section aria-labelledby="automations-heading" className="flex flex-col gap-2">
      <h2 id="automations-heading" className="text-lg font-medium">
        Automations
      </h2>
      <p className="text-sm text-muted-foreground">
        What the cron does to this ticket on its own. Uncheck one to exclude this ticket from it;
        Run now does it once, right away, ticked or not.
      </p>
      <AutomationCheckboxes
        value={ticket.automations}
        disabled={setAutomations.isPending}
        onChange={(key, checked) => setAutomations.mutate({ [key]: checked })}
        renderExtra={(key) => <RunControls ticket={ticket} automation={key} />}
      />
      {setAutomations.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not change automations.
        </p>
      )}
    </section>
  )
}
