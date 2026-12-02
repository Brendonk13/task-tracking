import { Loader2, Play } from "lucide-react"
import {
  useRunTicketCheck,
  type useRunTicketCheckItem,
  type AutomationRun,
  type TicketCheck,
  type TicketDetail,
} from "@/api/hooks/tickets"
import type { components } from "@/api/schema.d.ts"
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton"
import { LastRun, RelativeTime, RunSessions } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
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
 * out); and which session it was, with a button that copies the command reopening its
 * transcript — the place to go when the short answer here is not enough. The button is on every
 * item, even when one session answered several: a reader looking at one answer should not have
 * to work out which run line above it belongs to.
 */
export function CheckMeta({
  label,
  at,
  commitSha,
  session,
}: {
  label: string
  at: string
  commitSha: string
  session: Actor | null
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
        <span className="flex items-center gap-0.5">
          <span data-slot="check-session" className="font-medium text-foreground">
            {session.name}
          </span>
          {session.directory !== null && (
            <ResumeSessionButton
              sessionId={session.session_id}
              directory={session.directory}
              name={session.name}
            />
          )}
        </span>
      )}
    </div>
  )
}

/** Shared by a row's run button and its status line, so a refused press shows on that row. */
type ItemRunMutation = ReturnType<typeof useRunTicketCheckItem>

/**
 * Puts this one requirement or question to a session of its own, without re-running the rest of
 * the list. Off while that row's own run is going; the list's run does not hold it up.
 */
export function ItemRunButton({
  mutation,
  check,
  itemId,
  label,
  run,
}: {
  mutation: ItemRunMutation
  check: TicketCheck
  itemId: number
  label: string
  run: AutomationRun | null
}) {
  const running = run?.status === "running"
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-xs"
      aria-label={label}
      title={running ? "Running…" : label}
      disabled={running || mutation.isPending}
      onClick={() => mutation.mutate({ check, itemId })}
    >
      {running ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Play aria-hidden="true" />}
    </Button>
  )
}

/**
 * How the row's own run is going: while it runs, when it started and the session to follow;
 * once it is done, only what went wrong — the answer itself, with its time, commit and session,
 * is the row's newest history entry.
 */
export function ItemRunStatus({
  mutation,
  run,
}: {
  mutation: ItemRunMutation
  run: AutomationRun | null
}) {
  const problems =
    run === null || run.status === "running"
      ? []
      : (run.status === "failed" ? [run.error] : run.problems).filter((problem) => problem !== "")
  const session = run?.sessions.find((candidate) => candidate.directory !== null)
  return (
    <>
      {run?.status === "running" && (
        <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
          <span>
            Running, started <RelativeTime iso={run.started_at} />
          </span>
          {session?.directory != null && (
            <ResumeSessionButton
              sessionId={session.session_id}
              directory={session.directory}
              name={session.name}
            />
          )}
        </div>
      )}
      {problems.map((problem) => (
        <p key={problem} role="alert" className="text-xs text-destructive">
          {problem}
        </p>
      ))}
      {mutation.isError && (
        <p role="alert" className="text-xs text-destructive">
          {mutation.error.message}
        </p>
      )}
    </>
  )
}
