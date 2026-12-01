import type { AutomationRun } from "@/api/hooks/tickets"
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton"
import { resumeCommand } from "@/lib/sessions"
import { formatRelativeTime } from "@/lib/time"

/**
 * How an on-demand run is shown beside the button that started it. Shared by the automations'
 * Run now buttons and the requirement and question checks, which are run the same way.
 */

export function RelativeTime({ iso }: { iso: string }) {
  return (
    <time dateTime={iso} title={new Date(iso).toLocaleString()}>
      {formatRelativeTime(iso)}
    </time>
  )
}

/**
 * How the last on-demand run of one automation went. A run that finished may still have gone
 * wrong on the way (a session that died, a setting that is not set); the backend hands those
 * sentences over as `problems`, and they are shown here rather than left on the alerts page.
 */
export function LastRun({ run }: { run: AutomationRun }) {
  if (run.status === "running") {
    return (
      <span className="text-muted-foreground">
        Started <RelativeTime iso={run.started_at} />
      </span>
    )
  }
  const problems = run.status === "failed" ? [run.error] : run.problems
  return (
    <>
      <span className="text-muted-foreground">
        {run.status === "failed" ? "Last run failed" : "Last run"}{" "}
        <RelativeTime iso={run.finished_at ?? run.started_at} />
        {run.summary !== "" && ` · ${run.summary}`}
      </span>
      {problems
        .filter((problem) => problem !== "")
        .map((problem) => (
          <span key={problem} role="alert" className="basis-full text-destructive">
            {problem}
          </span>
        ))}
    </>
  )
}

/**
 * The command that opens each Claude Code session a run started, shown as text and not only
 * copied: reading the transcript is how a person finds out what a run did, while it runs and
 * after. The list is empty until the worker has started its session (the ticket is polled
 * while a run is in flight, so it fills in on its own). A session with no directory has
 * nothing to cd into, so it is left out, as on the other pages.
 */
export function RunSessions({ run }: { run: AutomationRun }) {
  const sessions = run.sessions.filter(
    (session): session is typeof session & { directory: string } => session.directory !== null,
  )
  if (sessions.length === 0) return null
  return (
    <ul aria-label="Run sessions" className="flex flex-col gap-1">
      {sessions.map((session) => (
        <li key={session.session_id} className="flex items-center gap-1">
          <code className="min-w-0 break-all font-mono text-xs text-muted-foreground select-all">
            {resumeCommand(session.directory, session.session_id)}
          </code>
          <ResumeSessionButton
            sessionId={session.session_id}
            directory={session.directory}
            name={session.name}
          />
        </li>
      ))}
    </ul>
  )
}
