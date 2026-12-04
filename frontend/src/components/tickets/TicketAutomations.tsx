import { useEffect, useRef } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { ExternalLink, Play } from "lucide-react"
import { alertsListQueryKey, alertsSummaryQueryKey } from "@/api/hooks/alerts"
import { pullRequestsQueryKey } from "@/api/hooks/pull-requests"
import {
  hasAutomationRunInFlight,
  ticketDetailQueryKey,
  ticketsListQueryKey,
  ticketsSummaryQueryKey,
  useRunBriefSection,
  useRunTicketAutomation,
  useSetTicketAutomations,
  type BriefSection,
  type TicketDetail,
} from "@/api/hooks/tickets"
import { CronField, NextRuns } from "@/components/automations/ScheduleFields"
import { AutomationCheckbox } from "@/components/tickets/AutomationCheckboxes"
import { LastRun, RelativeTime, RunSessions } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
import {
  AUTOMATIONS,
  BRIEF_SECTION_KEYS,
  BRIEF_SECTIONS,
  SCHEDULED_AUTOMATION_KEYS,
  type Automation,
  type ScheduledAutomation,
} from "@/lib/automations"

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
 * Runs one automation on this ticket now. It works whether or not the automation's schedule
 * is on: the schedule is what the clock does unasked, and pressing this is asking.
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

/**
 * One automation with a schedule: the checkbox that turns it on or off, its cron expression,
 * when it runs next, and Run now. Both kinds of change go through one mutation, and the box
 * and Save wait while it is in flight, so two saves never race over which answer the page
 * shows last. What a failed save was about (`variables`) decides whether its reason belongs
 * under the checkbox or under the field.
 */
function ScheduleRow({ ticket, automation }: { ticket: TicketDetail; automation: ScheduledAutomation }) {
  const schedule = ticket.automations[automation]
  const setAutomations = useSetTicketAutomations(ticket.id)
  const failed = setAutomations.isError ? setAutomations.error.message : undefined
  const failedOnCron = setAutomations.variables?.[automation]?.cron != null

  return (
    <AutomationCheckbox
      automation={automation}
      checked={schedule.enabled}
      disabled={setAutomations.isPending}
      onChange={(enabled) => setAutomations.mutate({ [automation]: { enabled } })}
    >
      {failed !== undefined && !failedOnCron && (
        <span role="alert" className="text-destructive">
          Could not turn {AUTOMATIONS[automation].label} {schedule.enabled ? "off" : "on"}: {failed}
        </span>
      )}
      <CronField
        label={AUTOMATIONS[automation].label}
        saved={schedule.cron}
        saving={setAutomations.isPending}
        error={failedOnCron ? failed : undefined}
        onSave={(cron, onSaved) =>
          setAutomations.mutate({ [automation]: { cron } }, { onSuccess: onSaved })
        }
      />
      <NextRuns
        label={AUTOMATIONS[automation].label}
        enabled={schedule.enabled}
        nextRuns={schedule.next_runs}
      />
      <RunControls ticket={ticket} automation={automation} />
    </AutomationCheckbox>
  )
}

/**
 * One tab of the brief, written by a session of its own: Run, how the last run went, its
 * session, and View once a page has been written. One mutation per row, so a refused press
 * shows on the row that was pressed.
 */
function BriefSectionRow({ ticket, section }: { ticket: TicketDetail; section: BriefSection }) {
  const runSection = useRunBriefSection(ticket.id)
  const last = ticket.brief_section_runs[section]
  const running = last?.status === "running"
  const label = BRIEF_SECTIONS[section]

  return (
    <li className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-24">{label}</span>
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-label={`Run ${label} brief now`}
          disabled={running || runSection.isPending}
          onClick={() => runSection.mutate(section)}
        >
          <Play aria-hidden="true" />
          {running ? "Running…" : "Run"}
        </Button>
        {ticket.brief_sections[section] !== null && (
          <Button asChild variant="outline" size="xs">
            <a
              href={`/api/tickets/${ticket.id}/brief-sections/${section}`}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`View ${label}`}
            >
              View
              <ExternalLink aria-hidden="true" />
            </a>
          </Button>
        )}
        {last !== null && <LastRun run={last} />}
        {runSection.isError && (
          <span role="alert" className="basis-full text-destructive">
            {runSection.error.message}
          </span>
        )}
      </div>
      {last !== null && <RunSessions run={last} />}
    </li>
  )
}

/**
 * A brief has no schedule, so its row is its name, what it does, and Run now — then one row
 * per tab, for a person who only wants that one and should not wait for the rest.
 */
function BriefRow({ ticket }: { ticket: TicketDetail }) {
  return (
    // Indented by a checkbox's width and gap, so the three names line up.
    <div className="flex flex-col pl-6 text-sm">
      <span className="font-medium">{AUTOMATIONS.ticket_brief.label}</span>
      <span className="text-muted-foreground">{AUTOMATIONS.ticket_brief.description}</span>
      <RunControls ticket={ticket} automation="ticket_brief" />
      <div className="mt-2 flex flex-col gap-1">
        <span id="brief-sections-heading" className="text-xs font-medium text-muted-foreground">
          Sections
        </span>
        <ul aria-labelledby="brief-sections-heading" className="flex flex-col gap-1.5 border-l pl-3">
          {BRIEF_SECTION_KEYS.map((section) => (
            <BriefSectionRow key={section} ticket={ticket} section={section} />
          ))}
        </ul>
      </div>
    </div>
  )
}

/** How long after a schedule's next run the ticket is re-read, so the run is safely past. */
const NEXT_RUN_REFETCH_DELAY_MS = 2000

/** The longest delay `setTimeout` honours; a longer one fires at once. */
const MAX_TIMEOUT_MS = 2 ** 31 - 1

/**
 * `next_runs` is worked out by the backend when the ticket is read, so it goes stale as soon
 * as the clock passes the first of them: the list would go on promising a run that has
 * happened. So the ticket is re-read a moment after the soonest next run of either schedule,
 * which hands back the list worked out from then. Keyed on that instant, so a new answer
 * replaces the timer and an unchanged one keeps it.
 */
function useRefetchWhenNextRunPasses(ticket: TicketDetail) {
  const queryClient = useQueryClient()
  const soonest = Math.min(
    ...SCHEDULED_AUTOMATION_KEYS.flatMap((key) => ticket.automations[key].next_runs.slice(0, 1))
      .map((iso) => Date.parse(iso))
      .filter((time) => !Number.isNaN(time)),
  )

  useEffect(() => {
    // Infinity when no schedule is on: nothing will go stale.
    if (!Number.isFinite(soonest)) return
    const delay = Math.min(
      Math.max(soonest - Date.now(), 0) + NEXT_RUN_REFETCH_DELAY_MS,
      MAX_TIMEOUT_MS,
    )
    const timer = setTimeout(() => {
      void queryClient.invalidateQueries({ queryKey: ticketDetailQueryKey(ticket.id) })
    }, delay)
    return () => clearTimeout(timer)
  }, [soonest, ticket.id, queryClient])
}

export function TicketAutomations({ ticket }: { ticket: TicketDetail }) {
  useRefreshWhenRunsEnd(ticket)
  useRefetchWhenNextRunPasses(ticket)

  return (
    <section aria-labelledby="automations-heading" className="flex flex-col gap-2">
      <h2 id="automations-heading" className="text-lg font-medium">
        Automations
      </h2>
      <p className="text-sm text-muted-foreground">
        Triage and diff explanations can run on a schedule. Each schedule is off until you turn
        it on. Run now does the job once, right away, whether or not its schedule is on.
      </p>
      <ul className="flex flex-col gap-3">
        <li>
          <BriefRow ticket={ticket} />
        </li>
        {SCHEDULED_AUTOMATION_KEYS.map((key) => (
          <li key={key}>
            <ScheduleRow ticket={ticket} automation={key} />
          </li>
        ))}
      </ul>
    </section>
  )
}
