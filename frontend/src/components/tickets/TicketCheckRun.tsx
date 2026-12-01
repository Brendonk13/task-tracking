import { Play } from "lucide-react"
import {
  useRunTicketCheck,
  type TicketCheck,
  type TicketDetail,
} from "@/api/hooks/tickets"
import type { components } from "@/api/schema.d.ts"
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton"
import { LastRun, RunSessions } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
import { resumeCommand } from "@/lib/sessions"
import { formatEasternTime } from "@/lib/time"

type Actor = components["schemas"]["Actor"]

/**
 * The button that puts one of the ticket's lists to a session, with the run's state beside it,
 * laid out as the automations' Run now buttons are. An empty list is refused by the backend,
 * so the button is off rather than offering a press that can only fail.
 */
export function CheckRunControls({
  ticket,
  check,
  label,
  empty,
}: {
  ticket: TicketDetail
  check: TicketCheck
  label: string
  empty: boolean
}) {
  const runCheck = useRunTicketCheck(ticket.id)
  const last = ticket.check_runs[check]
  const running = last?.status === "running"

  return (
    <div className="flex flex-col gap-1.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-label={label}
          disabled={running || empty || runCheck.isPending}
          onClick={() => runCheck.mutate(check)}
        >
          <Play aria-hidden="true" />
          {running ? "Running…" : label}
        </Button>
        {last !== null && <LastRun run={last} />}
        {runCheck.isError && (
          <span role="alert" className="basis-full text-destructive">
            {runCheck.error.message}
          </span>
        )}
      </div>
      {last !== null && <RunSessions run={last} />}
    </div>
  )
}

/**
 * Where a verdict or an answer came from: when the session was started, in Eastern time; the
 * commit its checkout was on (blank when the directory was not a git checkout, and then left
 * out); and which session it was, with the command that reopens its transcript — the place to
 * go when the short answer here is not enough. `showResume` is off when that command is already
 * on screen (the last run's session, listed under its button), so it is not repeated per item.
 */
export function CheckMeta({
  label,
  at,
  commitSha,
  session,
  showResume = true,
}: {
  label: string
  at: string
  commitSha: string
  session: Actor | null
  showResume?: boolean
}) {
  return (
    <div
      data-slot="check-meta"
      className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground"
    >
      <span>
        {label} <time dateTime={at}>{formatEasternTime(at)}</time>
      </span>
      {commitSha !== "" && (
        <span>
          on{" "}
          <code title={commitSha} className="font-mono text-foreground">
            {commitSha.slice(0, 7)}
          </code>
        </span>
      )}
      {session !== null && (
        <span data-slot="check-session" className="font-medium text-foreground">
          {session.name}
        </span>
      )}
      {showResume && session !== null && session.directory !== null && (
        <span className="flex min-w-0 items-center gap-1">
          <code className="min-w-0 break-all font-mono select-all">
            {resumeCommand(session.directory, session.session_id)}
          </code>
          <ResumeSessionButton
            sessionId={session.session_id}
            directory={session.directory}
            name={session.name}
          />
        </span>
      )}
    </div>
  )
}
