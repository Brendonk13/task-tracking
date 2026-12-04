import { useRef, useState } from "react"
import { ChevronRight, Play } from "lucide-react"
import { useStartTicketPrompt, type PromptRun, type TicketDetail } from "@/api/hooks/tickets"
import { LastRun, RunSessions } from "@/components/tickets/RunStatus"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"

/** How much of a prompt the list shows before the rest is folded away. */
const PROMPT_PREVIEW_CHARS = 120

/**
 * What the session said last: a custom prompt asks for nothing structured back, so this is its
 * answer. Closed by default, as a question's answer is, so a list of past prompts stays short.
 */
function SessionAnswer({ name, message }: { name: string; message: string }) {
  return (
    <details className="group text-sm">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-3.5 transition-transform group-open:rotate-90"
        />
        Answer from {name}
      </summary>
      <p className="mt-1 pl-4.5 text-sm text-foreground/90 whitespace-pre-wrap">{message}</p>
    </details>
  )
}

/**
 * One prompt a person ran: what they typed (cut short, with the whole of it a click away), how
 * the run went, the command that reopens its session, and the session's answer.
 */
function PromptRunItem({ run }: { run: PromptRun }) {
  const long = run.prompt.length > PROMPT_PREVIEW_CHARS
  const preview = long ? `${run.prompt.slice(0, PROMPT_PREVIEW_CHARS).trimEnd()}…` : run.prompt
  const answers = run.sessions.filter(
    (session): session is typeof session & { last_message: string } =>
      session.last_message !== null && session.last_message !== "",
  )

  return (
    <li className="flex flex-col gap-1 py-2">
      {long ? (
        <details className="text-sm">
          <summary title={run.prompt} className="cursor-pointer font-medium whitespace-pre-wrap">
            {preview}
          </summary>
          <p className="mt-1 text-sm whitespace-pre-wrap">{run.prompt}</p>
        </details>
      ) : (
        <p className="text-sm font-medium whitespace-pre-wrap">{run.prompt}</p>
      )}
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <LastRun run={run} />
      </div>
      <RunSessions run={run} />
      {/* A run that died keeps its stderr as the last message; it is shown as the problem. */}
      {run.problems.length === 0 &&
        answers.map((session) => (
          <SessionAnswer key={session.session_id} name={session.name} message={session.last_message} />
        ))}
    </li>
  )
}

/**
 * Starts a Claude Code session on this ticket with whatever is typed here, in the ticket's own
 * working directory, where it may edit, commit, push and use Linear. Every press is a new
 * session; nothing is joined. Below the box, the newest prompts and how each went.
 */
export function TicketPrompt({ ticket }: { ticket: TicketDetail }) {
  const [prompt, setPrompt] = useState("")
  const promptRef = useRef<HTMLTextAreaElement>(null)
  const start = useStartTicketPrompt(ticket.id)
  const canSubmit = prompt.trim() !== "" && !start.isPending

  return (
    <section aria-labelledby="custom-prompt-heading" className="flex flex-col gap-2">
      <h2 id="custom-prompt-heading" className="text-lg font-medium">
        Custom prompt
      </h2>
      <form
        className="flex flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          if (!canSubmit) return
          start.mutate(prompt, {
            onSuccess: () => {
              setPrompt("")
              promptRef.current?.focus()
            },
          })
        }}
      >
        <Label htmlFor="custom-prompt-text">Prompt</Label>
        <p className="text-sm text-muted-foreground">
          Runs a session in this ticket&apos;s own checkout. It can edit files, commit, push
          and use Linear; Slack, Notion and Datadog are read-only.
        </p>
        <Textarea
          ref={promptRef}
          id="custom-prompt-text"
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          placeholder="Fix the failing lint on this branch, commit it and push."
          rows={3}
        />
        {start.isError && (
          <p role="alert" className="text-sm text-destructive">
            {start.error.message}
          </p>
        )}
        <div>
          <Button type="submit" size="sm" disabled={!canSubmit}>
            <Play aria-hidden="true" />
            Start session
          </Button>
        </div>
      </form>
      {ticket.prompt_runs.length > 0 && (
        <ul aria-label="Custom prompt runs" className="flex flex-col divide-y">
          {ticket.prompt_runs.map((run) => (
            <PromptRunItem key={run.id} run={run} />
          ))}
        </ul>
      )}
    </section>
  )
}
