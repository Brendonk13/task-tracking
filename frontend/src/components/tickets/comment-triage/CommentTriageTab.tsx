import { useId, useState } from "react"
import { ExternalLink, RefreshCw, TriangleAlert, Wrench } from "lucide-react"
import {
  useCommentTriage,
  useRefreshCommentTriage,
  useStartCommentFix,
  type TicketCommentTriage,
  type TriageComment,
  type TriagePullRequest,
} from "@/api/hooks/comment-triage"
import { TriageCommentCard } from "@/components/tickets/comment-triage/TriageCommentCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { cn } from "@/lib/utils"

const PR_STATE_CLASS_NAME: Record<string, string> = {
  open: "bg-emerald-500/15 text-emerald-700 border-emerald-500/30 dark:text-emerald-300",
  merged: "bg-violet-500/15 text-violet-700 border-violet-500/30 dark:text-violet-300",
  closed: "bg-muted text-muted-foreground",
}

/** Why no fix can start on this PR now, or null when one can. */
function fixBlockedReason(
  triage: TicketCommentTriage,
  pullRequest: TriagePullRequest,
  pending: boolean,
): string | null {
  if (triage.working_directory === null) {
    return "Set this ticket's working directory first: a fix commits and pushes from it."
  }
  if (pullRequest.state !== "open") return "Only comments on an open pull request can be fixed."
  if (triage.fix_running) return "A fix session is already running on this ticket."
  if (pending) return "Starting a fix…"
  return null
}

function isFixing(comment: TriageComment): boolean {
  return comment.fix?.status === "running"
}

interface PullRequestSectionProps {
  triage: TicketCommentTriage
  pullRequest: TriagePullRequest
  showAnswered: boolean
  selected: ReadonlySet<number>
  onSelect: (commentIds: number[], selected: boolean) => void
  model: string
  pending: boolean
  error: string | null
  onFix: (commentIds: number[]) => void
}

/**
 * One pull request's conversations. A fix run takes comments from one PR only, so what is
 * selected, and the button that fixes it, live here.
 */
function PullRequestSection({
  triage,
  pullRequest,
  showAnswered,
  selected,
  onSelect,
  model,
  pending,
  error,
  onFix,
}: PullRequestSectionProps) {
  const headingId = useId()
  const visible = showAnswered
    ? pullRequest.comments
    : pullRequest.comments.filter((comment) => !comment.answered)
  const open = pullRequest.state === "open"
  const selectableIds = open
    ? visible.filter((comment) => !isFixing(comment)).map((comment) => comment.id)
    : []
  const selectedIds = selectableIds.filter((id) => selected.has(id))
  const blocked = fixBlockedReason(triage, pullRequest, pending)
  const allChecked =
    selectedIds.length === 0
      ? false
      : selectedIds.length === selectableIds.length
        ? true
        : "indeterminate"

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2 border-b pb-2">
        <h3 id={headingId} className="text-base font-medium">
          <a
            href={pullRequest.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
          >
            #{pullRequest.number} {pullRequest.title}
            <ExternalLink aria-hidden="true" className="size-3.5" />
          </a>
        </h3>
        <code className="font-mono text-xs text-muted-foreground">{pullRequest.branch}</code>
        <Badge
          variant="outline"
          className={cn("capitalize", PR_STATE_CLASS_NAME[pullRequest.state])}
        >
          {pullRequest.state}
        </Badge>
        <div className="ml-auto flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <Checkbox
              id={`${headingId}-all`}
              aria-label={`Select all comments on #${pullRequest.number}`}
              checked={allChecked}
              disabled={selectableIds.length === 0}
              onCheckedChange={(checked) => onSelect(selectableIds, checked === true)}
            />
            <Label htmlFor={`${headingId}-all`} className="text-xs font-normal text-muted-foreground">
              Select all
            </Label>
          </div>
          <span title={blocked ?? `Fix the selected comments with ${model}`} className="inline-block">
            <Button
              type="button"
              size="sm"
              disabled={selectedIds.length === 0 || blocked !== null}
              onClick={() => onFix(selectedIds)}
            >
              <Wrench aria-hidden="true" />
              Fix {selectedIds.length} selected
            </Button>
          </span>
        </div>
      </div>
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {visible.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {pullRequest.comments.length === 0
            ? "No review comments on this pull request."
            : "Every comment on this pull request is answered."}
        </p>
      ) : (
        <ul aria-label={`Comments on #${pullRequest.number}`} className="flex flex-col gap-3">
          {visible.map((comment) => (
            <li key={comment.id}>
              <TriageCommentCard
                comment={comment}
                pullRequest={pullRequest}
                selected={selected.has(comment.id)}
                selectable={open}
                onSelectedChange={(checked) => onSelect([comment.id], checked)}
                fixBlockedReason={blocked}
                model={model}
                onFix={() => onFix([comment.id])}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/**
 * The review comments on the ticket's pull requests, each with what `/github-pr-comment-triage`
 * made of it, and the buttons that start a session to fix them: it fixes in the ticket's
 * checkout, makes one commit per comment, pushes, and replies on GitHub with the commit.
 */
export function CommentTriageTab({ ticketId }: { ticketId: number }) {
  const { data: triage, isPending, isError } = useCommentTriage(ticketId)
  const start = useStartCommentFix(ticketId)
  const refresh = useRefreshCommentTriage(ticketId)
  // null = the backend's default model, so it is followed until a person picks another.
  const [pickedModel, setPickedModel] = useState<string | null>(null)
  const [showAnswered, setShowAnswered] = useState(false)
  const [selected, setSelected] = useState<ReadonlySet<number>>(() => new Set())
  // The PR the last fix was started on, so a refusal is shown beside the button that asked.
  const [launchPullRequestId, setLaunchPullRequestId] = useState<number | null>(null)

  if (isPending) return <p className="text-sm text-muted-foreground">Loading review comments…</p>
  if (isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        Could not load the review comments.
      </p>
    )
  }

  const model =
    pickedModel !== null && triage.models.includes(pickedModel) ? pickedModel : triage.default_model
  const answeredCount = triage.pull_requests.reduce(
    (count, pr) => count + pr.comments.filter((comment) => comment.answered).length,
    0,
  )
  const fixingCount = triage.pull_requests.reduce(
    (count, pr) => count + pr.comments.filter(isFixing).length,
    0,
  )

  const select = (commentIds: number[], checked: boolean) => {
    setSelected((previous) => {
      const next = new Set(previous)
      for (const id of commentIds) {
        if (checked) next.add(id)
        else next.delete(id)
      }
      return next
    })
  }

  const fix = (pullRequest: TriagePullRequest, commentIds: number[]) => {
    if (commentIds.length === 0) return
    setLaunchPullRequestId(pullRequest.id)
    start.mutate(
      { commentIds, model },
      {
        onSuccess: () => select(pullRequest.comments.map((comment) => comment.id), false),
      },
    )
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-end gap-4">
          <div className="flex flex-col gap-1">
            <Label htmlFor="fix-model-select">Model</Label>
            <select
              id="fix-model-select"
              value={model}
              onChange={(event) => setPickedModel(event.target.value)}
              className="h-8 min-w-32 rounded-md border border-input bg-background px-2 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              {triage.models.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex h-8 items-center gap-2">
            <Switch id="show-answered" checked={showAnswered} onCheckedChange={setShowAnswered} />
            <Label htmlFor="show-answered">Show answered</Label>
            {!showAnswered && answeredCount > 0 && (
              <span className="text-xs text-muted-foreground">{answeredCount} answered hidden</span>
            )}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="ml-auto"
            disabled={refresh.isPending}
            onClick={() => refresh.mutate()}
          >
            <RefreshCw aria-hidden="true" className={cn(refresh.isPending && "animate-spin")} />
            Refresh from GitHub
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          A fix session works in this ticket&apos;s checkout: one commit per comment, then it
          pushes and replies on GitHub with the commit&apos;s SHA. A comment it judges needs no
          change is skipped.
        </p>
        {refresh.isError && (
          <p role="alert" className="text-sm text-destructive">
            {refresh.error.message}
          </p>
        )}
        {triage.working_directory === null && (
          <p className="flex items-center gap-1 text-sm text-amber-700 dark:text-amber-300">
            <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
            This ticket has no working directory, so nothing can be fixed from here. Set one
            above, under the ticket&apos;s title.
          </p>
        )}
        {triage.fix_running && (
          <p role="status" className="text-sm text-muted-foreground">
            A fix session is running on this ticket
            {fixingCount > 0 && ` (${fixingCount} ${fixingCount === 1 ? "comment" : "comments"})`}.
            Another can start once it ends.
          </p>
        )}
      </div>

      {triage.pull_requests.length === 0 ? (
        <p className="text-sm text-muted-foreground">No pull requests are linked to this ticket.</p>
      ) : (
        triage.pull_requests.map((pullRequest) => (
          <PullRequestSection
            key={pullRequest.id}
            triage={triage}
            pullRequest={pullRequest}
            showAnswered={showAnswered}
            selected={selected}
            onSelect={select}
            model={model}
            pending={start.isPending}
            error={
              start.isError && launchPullRequestId === pullRequest.id ? start.error.message : null
            }
            onFix={(commentIds) => fix(pullRequest, commentIds)}
          />
        ))
      )}
    </div>
  )
}
