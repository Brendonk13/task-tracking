import { useEffect, useRef, useState } from "react"
import { ExternalLink, TriangleAlert } from "lucide-react"
import { Link, useParams, useSearchParams } from "react-router-dom"
import { useStatuses } from "@/api/hooks/statuses"
import {
  useAddComment,
  useChangeStatus,
  useSetNeedsHumanEyes,
  useTicket,
  type TicketDetail,
  type TimelineEntry,
} from "@/api/hooks/tickets"
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton"
import { CommentTriageTab } from "@/components/tickets/comment-triage/CommentTriageTab"
import { PullRequestLinks } from "@/components/tickets/PullRequestLinks"
import { PullRequestList } from "@/components/tickets/PullRequestList"
import { TaskList } from "@/components/tickets/TaskList"
import { TicketAutomations } from "@/components/tickets/TicketAutomations"
import { PriorityBadge, StatusChip } from "@/components/tickets/TicketBadges"
import { TicketPrompt } from "@/components/tickets/TicketPrompt"
import { TicketQuestions } from "@/components/tickets/TicketQuestions"
import { TicketRequirements } from "@/components/tickets/TicketRequirements"
import { TicketWorkingDirectory } from "@/components/tickets/TicketWorkingDirectory"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { formatRelativeTime } from "@/lib/time"

const OTHER_STATUS = "__other__"

/** The page's tabs; the URL names any but the first as `?tab=…`, so a link can open it. */
const TABS = ["ticket", "questions", "settings", "tasks", "comments"] as const
type Tab = (typeof TABS)[number]
const DEFAULT_TAB: Tab = "ticket"

function isTab(value: string | null): value is Tab {
  return TABS.some((tab) => tab === value)
}

/** The open tab, kept in the URL's `tab` search param; the default tab leaves it off. */
function useTicketTab(): [Tab, (tab: string) => void] {
  const [searchParams, setSearchParams] = useSearchParams()
  const param = searchParams.get("tab")
  const tab = isTab(param) ? param : DEFAULT_TAB
  const setTab = (next: string) => {
    setSearchParams(
      (previous) => {
        const params = new URLSearchParams(previous)
        if (next === DEFAULT_TAB || !isTab(next)) params.delete("tab")
        else params.set("tab", next)
        return params
      },
      { replace: true },
    )
  }
  return [tab, setTab]
}

function TimelineItem({ entry }: { entry: TimelineEntry }) {
  const meta = (
    <div className="flex items-center gap-2 text-xs text-muted-foreground">
      <span data-slot="timeline-actor" className="font-medium text-foreground">
        {entry.actor.name}
      </span>
      <time dateTime={entry.created_at} title={new Date(entry.created_at).toLocaleString()}>
        {formatRelativeTime(entry.created_at)}
      </time>
      {entry.actor.directory !== null && (
        <ResumeSessionButton
          sessionId={entry.actor.session_id}
          directory={entry.actor.directory}
          name={entry.actor.name}
        />
      )}
    </div>
  )

  return (
    <li data-kind={entry.kind} className="flex flex-col gap-1">
      {meta}
      {entry.kind === "comment" ? (
        <article className="rounded-lg border bg-card px-3 py-2 text-sm text-card-foreground shadow-xs whitespace-pre-wrap">
          {entry.body}
        </article>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">{entry.body}</p>
          {entry.reason !== null && (
            <p className="text-sm">
              <span className="text-muted-foreground">Reason: </span>
              <span className="italic">{entry.reason}</span>
            </p>
          )}
        </>
      )}
    </li>
  )
}

function CommentForm({ ticketId }: { ticketId: number }) {
  const [body, setBody] = useState("")
  const bodyRef = useRef<HTMLTextAreaElement>(null)
  const addComment = useAddComment(ticketId)

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        const trimmed = body.trim()
        if (trimmed === "") return
        addComment.mutate(trimmed, {
          onSuccess: () => {
            setBody("")
            bodyRef.current?.focus()
          },
        })
      }}
    >
      <Label htmlFor="comment-body">Comment</Label>
      <Textarea
        ref={bodyRef}
        id="comment-body"
        value={body}
        onChange={(event) => setBody(event.target.value)}
        placeholder="Leave a note for the sessions working on this ticket"
        rows={3}
      />
      {addComment.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not post comment.
        </p>
      )}
      <div>
        <Button type="submit" size="sm" disabled={addComment.isPending || body.trim() === ""}>
          Post comment
        </Button>
      </div>
    </form>
  )
}

function StatusForm({ ticket }: { ticket: TicketDetail }) {
  const { data: statuses } = useStatuses()
  // null = follow the ticket's current status (so background refetches re-seed the select).
  const [selected, setSelected] = useState<string | null>(null)
  const [newStatus, setNewStatus] = useState("")
  const [reason, setReason] = useState("")
  const reasonRef = useRef<HTMLInputElement>(null)
  const changeStatus = useChangeStatus(ticket.id)

  const effective = selected ?? ticket.status ?? ""
  const status = effective === OTHER_STATUS ? newStatus.trim() : effective
  const canSubmit = status !== "" && reason.trim() !== "" && !changeStatus.isPending

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        if (!canSubmit) return
        changeStatus.mutate(
          { status, reason: reason.trim() },
          {
            onSuccess: () => {
              setSelected(null)
              setNewStatus("")
              setReason("")
              reasonRef.current?.focus()
            },
          },
        )
      }}
    >
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1">
          <Label htmlFor="status-select">Status</Label>
          <select
            id="status-select"
            value={effective}
            onChange={(event) => setSelected(event.target.value)}
            className="h-8 min-w-40 rounded-md border border-input bg-background px-2 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            {effective === "" && (
              <option value="" disabled>
                no status
              </option>
            )}
            {statuses?.map((item) => (
              <option key={item.name} value={item.name}>
                {item.name}
              </option>
            ))}
            <option value={OTHER_STATUS}>Other…</option>
          </select>
        </div>
        {effective === OTHER_STATUS && (
          <div className="flex flex-col gap-1">
            <Label htmlFor="new-status">New status</Label>
            <Input
              id="new-status"
              value={newStatus}
              onChange={(event) => setNewStatus(event.target.value)}
              placeholder="waiting-on-vendor"
              className="h-8"
            />
          </div>
        )}
        <div className="flex min-w-56 flex-1 flex-col gap-1">
          <Label htmlFor="status-reason">Reason</Label>
          <Input
            ref={reasonRef}
            id="status-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Why is the status changing?"
            className="h-8"
          />
        </div>
        <Button type="submit" size="sm" disabled={!canSubmit}>
          Change status
        </Button>
      </div>
      {changeStatus.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not change status.
        </p>
      )}
    </form>
  )
}

function SubTickets({ items }: { items: TicketDetail["children"] }) {
  return (
    <section aria-labelledby="sub-tickets-heading" className="flex flex-col gap-2">
      <h2 id="sub-tickets-heading" className="text-lg font-medium">
        Sub-tickets
      </h2>
      <ul aria-label="Sub-tickets" className="flex flex-col gap-2">
        {items.map((child) => (
          <li key={child.id} className="flex flex-wrap items-center gap-2 text-sm">
            <Link
              to={`/tickets/${child.id}`}
              className="font-medium underline-offset-4 hover:underline"
            >
              {child.title}
            </Link>
            <StatusChip status={child.status} />
            <PriorityBadge priority={child.priority} />
            {child.needs_human_eyes && (
              <TriangleAlert
                aria-label="Needs human eyes"
                role="img"
                className="size-4 text-destructive"
              />
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

function NeedsHumanEyesToggle({ ticket }: { ticket: TicketDetail }) {
  const setFlag = useSetNeedsHumanEyes(ticket.id)
  return (
    <div className="flex items-center gap-2">
      <Switch
        id="needs-human-eyes"
        checked={ticket.needs_human_eyes}
        disabled={setFlag.isPending}
        onCheckedChange={(checked) => setFlag.mutate(checked)}
      />
      <Label htmlFor="needs-human-eyes">Needs human eyes</Label>
    </div>
  )
}

export function TicketDetailPage() {
  const { id } = useParams()
  const ticketId = Number(id)
  const { data: ticket, isPending, isError } = useTicket(ticketId)
  const [tab, setTab] = useTicketTab()

  // Name the browser tab after the ticket (e.g. "CON-2978") so open tickets are
  // easy to tell apart; fall back to the title for tickets not from Linear.
  const tabTitle = ticket?.linear_identifier ?? ticket?.title
  useEffect(() => {
    if (tabTitle === undefined) return
    const previous = document.title
    document.title = tabTitle
    return () => {
      document.title = previous
    }
  }, [tabTitle])

  if (isPending) return <p className="text-sm text-muted-foreground">Loading ticket…</p>
  if (isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Could not load ticket.
      </p>
    )
  }

  return (
    <article className="flex flex-col gap-6">
      <header className="flex flex-col gap-3">
        {ticket.parent !== null && (
          <p className="text-sm text-muted-foreground">
            Sub-ticket of{" "}
            <Link
              to={`/tickets/${ticket.parent.id}`}
              className="text-foreground underline-offset-4 hover:underline"
            >
              {ticket.parent.title}
            </Link>
          </p>
        )}
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {ticket.linear_identifier !== null && (
              <Badge variant="outline" className="font-mono">
                {ticket.linear_identifier}
              </Badge>
            )}
            <h1 className="text-2xl font-semibold tracking-tight">{ticket.title}</h1>
          </div>
          <div className="flex flex-wrap items-center gap-4">
            {ticket.linear_url !== null && (
              <a
                href={ticket.linear_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
              >
                Open in Linear
                <ExternalLink aria-hidden="true" className="size-3.5" />
              </a>
            )}
            <PullRequestLinks pullRequests={ticket.pull_requests} />
            {ticket.brief !== null && (
              <a
                href={`/api/tickets/${ticket.id}/brief`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
              >
                Open brief
                <ExternalLink aria-hidden="true" className="size-3.5" />
              </a>
            )}
            <NeedsHumanEyesToggle ticket={ticket} />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <PriorityBadge priority={ticket.priority} />
          <StatusChip status={ticket.status} />
          {ticket.project !== null && <Badge variant="outline">{ticket.project}</Badge>}
          {ticket.labels.map((label) => (
            <Badge key={label} variant="secondary">
              {label}
            </Badge>
          ))}
        </div>
        <TicketWorkingDirectory ticket={ticket} />
      </header>

      <Tabs value={tab} onValueChange={setTab} className="gap-6">
        <TabsList aria-label="Ticket sections" className="max-w-full overflow-x-auto">
          <TabsTrigger value="ticket">Ticket</TabsTrigger>
          <TabsTrigger value="questions">Questions &amp; requirements</TabsTrigger>
          <TabsTrigger value="settings">Settings</TabsTrigger>
          <TabsTrigger value="tasks">Tasks</TabsTrigger>
          <TabsTrigger value="comments">Comment triage</TabsTrigger>
        </TabsList>

        <TabsContent value="questions" className="flex flex-col gap-6">
          <TicketQuestions ticket={ticket} />

          <TicketRequirements ticket={ticket} />
        </TabsContent>

        <TabsContent value="settings" className="flex flex-col gap-6">
          <TicketAutomations ticket={ticket} />
        </TabsContent>

        <TabsContent value="tasks" className="flex flex-col gap-6">
          <TaskList ticket={ticket} />
        </TabsContent>

        {/* Everything without a tab of its own lives here, beside the status and timeline. */}
        <TabsContent value="ticket" className="flex flex-col gap-6">
          {ticket.children.length > 0 && <SubTickets items={ticket.children} />}

          <PullRequestList ticket={ticket} />

          <TicketPrompt ticket={ticket} />

          <section aria-label="Change status" className="border-t pt-3">
            <StatusForm ticket={ticket} />
          </section>

          <section aria-labelledby="timeline-heading" className="flex flex-col gap-3">
            <h2 id="timeline-heading" className="text-lg font-medium">
              Timeline
            </h2>
            {ticket.timeline.length === 0 ? (
              <p className="text-sm text-muted-foreground">No activity yet.</p>
            ) : (
              <ol aria-label="Timeline" className="flex flex-col gap-3 border-l pl-4">
                {ticket.timeline.map((entry) => (
                  <TimelineItem key={entry.id} entry={entry} />
                ))}
              </ol>
            )}
            <CommentForm ticketId={ticketId} />
          </section>
        </TabsContent>

        <TabsContent value="comments">
          <CommentTriageTab ticketId={ticketId} />
        </TabsContent>
      </Tabs>
    </article>
  )
}
