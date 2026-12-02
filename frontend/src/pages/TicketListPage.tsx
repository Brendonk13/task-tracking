import { TriangleAlert } from "lucide-react"
import { Link, useNavigate, useSearchParams } from "react-router-dom"
import { useTickets, type TicketAutomations, type TicketListQuery } from "@/api/hooks/tickets"
import { ImportTicket } from "@/components/tickets/ImportTicket"
import { StatusFilter } from "@/components/tickets/StatusFilter"
import { PriorityBadge, StatusChip } from "@/components/tickets/TicketBadges"
import { Badge } from "@/components/ui/badge"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { automationsOn } from "@/lib/automations"
import { formatRelativeTime } from "@/lib/time"
import { cn } from "@/lib/utils"

type SortField = NonNullable<TicketListQuery["sort"]>

const sortOptions: { value: SortField; label: string }[] = [
  { value: "created_at", label: "Newest" },
  { value: "updated_at", label: "Recently updated" },
  { value: "priority", label: "Priority" },
]

function isSortField(value: string | null): value is SortField {
  return sortOptions.some((option) => option.value === value)
}

/**
 * Marks a card with a schedule switched on, naming which on hover. Every schedule starts off,
 * so a ticket with none on is the ordinary case and shows nothing.
 */
function ScheduledBadge({ automations }: { automations: TicketAutomations }) {
  const on = automationsOn(automations)
  if (on.length === 0) return null
  return (
    <Badge variant="secondary" title={`On: ${on.join(", ")}`} className="font-normal">
      scheduled
    </Badge>
  )
}

export function TicketListPage() {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const statuses = searchParams.getAll("status")
  const needsHumanEyes = searchParams.get("needs_human_eyes") === "true"
  // An import takes Linear's backlog too, so a move to Todo gets noticed, but nobody should
  // pick a backlog ticket up yet, so the list leaves them out unless asked. The URL keeps
  // the opt-in rather than the filter, so a bare link shows the default view.
  const showBacklog = searchParams.get("show_backlog") === "true"
  const sortParam = searchParams.get("sort")
  const sort: SortField = isSortField(sortParam) ? sortParam : "created_at"

  const updateParams = (mutate: (params: URLSearchParams) => void) => {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous)
      mutate(next)
      return next
    })
  }
  const setStatuses = (next: string[]) =>
    updateParams((params) => {
      params.delete("status")
      for (const status of next) params.append("status", status)
    })
  const setNeedsHumanEyes = (checked: boolean) =>
    updateParams((params) => {
      if (checked) params.set("needs_human_eyes", "true")
      else params.delete("needs_human_eyes")
    })
  const setShowBacklog = (checked: boolean) =>
    updateParams((params) => {
      if (checked) params.set("show_backlog", "true")
      else params.delete("show_backlog")
    })
  const setSort = (next: SortField) => updateParams((params) => params.set("sort", next))

  const query: TicketListQuery = { sort, order: "desc" }
  if (statuses.length > 0) query.status = statuses
  if (needsHumanEyes) query.needs_human_eyes = true
  if (!showBacklog) query.backlog = false

  const { data: tickets, isPending, isError } = useTickets(query)

  return (
    <section aria-labelledby="tickets-heading" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 id="tickets-heading" className="text-2xl font-semibold tracking-tight">
          Tickets
        </h1>
        <div className="flex flex-wrap items-center gap-4">
          <div role="group" aria-label="Ticket filters" className="flex flex-wrap items-center gap-4">
            <StatusFilter selected={statuses} onChange={setStatuses} />
            <div className="flex items-center gap-2">
              <Switch
                id="needs-human-eyes-filter"
                checked={needsHumanEyes}
                onCheckedChange={setNeedsHumanEyes}
              />
              <Label htmlFor="needs-human-eyes-filter">Needs human eyes</Label>
            </div>
            <div className="flex items-center gap-2">
              <Switch
                id="show-backlog-filter"
                checked={showBacklog}
                onCheckedChange={setShowBacklog}
              />
              <Label htmlFor="show-backlog-filter">Show backlog</Label>
            </div>
            <select
              aria-label="Sort by"
              value={sort}
              onChange={(event) => {
                if (isSortField(event.target.value)) setSort(event.target.value)
              }}
              className="h-8 rounded-md border border-input bg-background px-2 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              {sortOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          <ImportTicket />
        </div>
      </div>

      {isPending && <p className="text-sm text-muted-foreground">Loading tickets…</p>}
      {isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not load tickets.
        </p>
      )}

      {tickets && tickets.length === 0 && (
        <p className="rounded-md border border-dashed px-4 py-8 text-center text-sm text-muted-foreground">
          No tickets match these filters.
        </p>
      )}

      {tickets && tickets.length > 0 && (
        <ul aria-label="Tickets" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {tickets.map((ticket) => {
            const identifierId = `ticket-${ticket.id}-identifier`
            const titleId = `ticket-${ticket.id}-title`
            const hasIdentifier = ticket.linear_identifier !== null && ticket.linear_identifier !== ""
            return (
              <li key={ticket.id} className="flex">
                <article
                  aria-labelledby={hasIdentifier ? `${identifierId} ${titleId}` : titleId}
                  onClick={() => navigate(`/tickets/${ticket.id}`)}
                  className={cn(
                    "flex w-full cursor-pointer flex-col gap-2 rounded-lg border bg-card p-4 text-card-foreground shadow-xs transition-colors hover:bg-muted/50",
                    ticket.needs_human_eyes &&
                      "border-l-2 border-l-destructive bg-destructive/5 hover:bg-destructive/10",
                  )}
                >
                  <div className="flex min-h-6 items-center gap-2">
                    {hasIdentifier && (
                      <span
                        id={identifierId}
                        className="rounded-md bg-primary/10 px-2 py-0.5 font-mono text-sm font-semibold text-primary"
                      >
                        {ticket.linear_identifier}
                      </span>
                    )}
                    {ticket.needs_human_eyes && (
                      <TriangleAlert
                        aria-label="Needs human eyes"
                        role="img"
                        className="ml-auto size-4 shrink-0 text-destructive"
                      />
                    )}
                  </div>
                  <Link
                    id={titleId}
                    to={`/tickets/${ticket.id}`}
                    onClick={(event) => event.stopPropagation()}
                    className="line-clamp-3 font-medium outline-none hover:underline focus-visible:underline"
                  >
                    {ticket.title}
                  </Link>
                  <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
                    <PriorityBadge priority={ticket.priority} />
                    <StatusChip status={ticket.status} />
                    {ticket.project !== null && <Badge variant="outline">{ticket.project}</Badge>}
                    <ScheduledBadge automations={ticket.automations} />
                    <span className="text-xs text-muted-foreground">
                      updated{" "}
                      <time dateTime={ticket.updated_at}>
                        {formatRelativeTime(ticket.updated_at)}
                      </time>
                    </span>
                  </div>
                </article>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
