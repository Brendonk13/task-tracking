import { useEffect, useRef } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Play } from "lucide-react"
import { alertsListQueryKey, alertsSummaryQueryKey } from "@/api/hooks/alerts"
import {
  useGlobalAutomations,
  useRunGlobalAutomation,
  useSetGlobalAutomation,
  type GlobalAutomation,
  type GlobalAutomationKey,
} from "@/api/hooks/automations"
import type { CronRun } from "@/api/hooks/crons"
import { CronField, NextRuns } from "@/components/automations/ScheduleFields"
import { RelativeTime } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
import { Switch } from "@/components/ui/switch"

/**
 * What the page says about each automation beyond the backend's own description: where it
 * reaches and what it leaves alone, which a person needs to know before switching it on.
 */
const NOTES: Record<GlobalAutomationKey, string> = {
  rebase_prs:
    "Applies to every repo in GITHUB_REPOS. Draft pull requests and pull requests not based on " +
    "main are skipped. A slot missed while the machine was asleep is skipped until the next night.",
}

/**
 * How the last run went. Unlike a ticket's run, a global run has no sessions or problems of
 * its own to list: what went wrong on the way is in its `error`, and in the alerts it raised.
 */
function LastRun({ run }: { run: CronRun | null }) {
  if (run === null) return <span className="text-muted-foreground">Never run</span>
  if (run.status === "running") {
    return (
      <span className="text-muted-foreground">
        Started <RelativeTime iso={run.started_at} />
      </span>
    )
  }
  return (
    <>
      <span className="text-muted-foreground">
        {run.status === "failed" ? "Last run failed" : "Last run finished"}{" "}
        <RelativeTime iso={run.finished_at ?? run.started_at} />
        {run.summary !== "" && ` · ${run.summary}`}
      </span>
      {run.error !== "" && (
        <span role="alert" className="basis-full text-destructive">
          {run.error}
        </span>
      )}
    </>
  )
}

/**
 * Runs the automation now. It works whether or not the automation is switched on: the switch
 * is for what the clock does unasked, and pressing this is asking.
 */
function RunControls({ automation }: { automation: GlobalAutomation }) {
  const run = useRunGlobalAutomation()
  const running = automation.running

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="xs"
        aria-label={`Run ${automation.label} now`}
        disabled={running || run.isPending}
        onClick={() => run.mutate(automation.automation)}
      >
        <Play aria-hidden="true" />
        {running ? "Running…" : "Run now"}
      </Button>
      <LastRun run={automation.last_run} />
      {run.isError && (
        <span role="alert" className="basis-full text-destructive">
          {run.error.message}
        </span>
      )}
    </div>
  )
}

/**
 * One automation: its name and what it does, the switch that turns its schedule on or off, its
 * cron expression, when it runs next, and Run now. Both kinds of change go through one
 * mutation, and the switch and Save wait while it is in flight, so two saves never race. What a
 * failed save was about (`variables`) decides whether its reason belongs by the switch or under
 * the field.
 */
function AutomationCard({ automation }: { automation: GlobalAutomation }) {
  const setAutomation = useSetGlobalAutomation()
  const failed = setAutomation.isError ? setAutomation.error.message : undefined
  const failedOnCron = setAutomation.variables?.changes.cron != null
  const headingId = `automation-${automation.automation}-heading`

  return (
    <article
      aria-labelledby={headingId}
      className="flex flex-col gap-2 rounded-lg border bg-card p-4 text-sm text-card-foreground"
    >
      <div className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 id={headingId} className="text-base font-medium">
            {automation.label}
          </h2>
          <p className="text-muted-foreground">{automation.description}</p>
          <p className="text-xs text-muted-foreground">{NOTES[automation.automation]}</p>
        </div>
        <Switch
          aria-label={`Enable ${automation.label}`}
          checked={automation.enabled}
          disabled={setAutomation.isPending}
          onCheckedChange={(enabled) =>
            setAutomation.mutate({ automation: automation.automation, changes: { enabled } })
          }
        />
      </div>
      {failed !== undefined && !failedOnCron && (
        <span role="alert" className="text-destructive">
          Could not turn {automation.label} {automation.enabled ? "off" : "on"}: {failed}
        </span>
      )}
      <CronField
        label={automation.label}
        saved={automation.cron}
        saving={setAutomation.isPending}
        error={failedOnCron ? failed : undefined}
        onSave={(cron, onSaved) =>
          setAutomation.mutate(
            { automation: automation.automation, changes: { cron } },
            { onSuccess: onSaved },
          )
        }
      />
      <NextRuns
        label={automation.label}
        enabled={automation.enabled}
        nextRuns={automation.next_runs}
      />
      <RunControls automation={automation} />
    </article>
  )
}

/**
 * A run that fails raises an alert, so when the last run in flight ends, the alerts page and
 * its sidebar badge are refetched.
 */
function useRefreshAlertsWhenRunsEnd(automations: GlobalAutomation[] | undefined) {
  const queryClient = useQueryClient()
  const inFlight = automations?.some((automation) => automation.running) === true
  const wasInFlight = useRef(inFlight)

  useEffect(() => {
    if (wasInFlight.current && !inFlight) {
      void queryClient.invalidateQueries({ queryKey: alertsListQueryKey })
      void queryClient.invalidateQueries({ queryKey: alertsSummaryQueryKey })
    }
    wasInFlight.current = inFlight
  }, [inFlight, queryClient])
}

export function AutomationsPage() {
  const automations = useGlobalAutomations()
  useRefreshAlertsWhenRunsEnd(automations.data)

  return (
    <section aria-labelledby="automations-heading" className="flex flex-col gap-4">
      <h1 id="automations-heading" className="text-2xl font-semibold tracking-tight">
        Automations
      </h1>
      <p className="text-sm text-muted-foreground">
        These run across every repo, not on one ticket. Each runs on its schedule while it is
        switched on. Run now does the job once, right away, whether or not it is switched on.
      </p>
      {automations.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {automations.isError && (
        <p role="alert" className="text-sm text-destructive">
          {automations.error.message}
        </p>
      )}
      {automations.data !== undefined && (
        <ul className="flex flex-col gap-4">
          {automations.data.map((automation) => (
            <li key={automation.automation}>
              <AutomationCard automation={automation} />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
