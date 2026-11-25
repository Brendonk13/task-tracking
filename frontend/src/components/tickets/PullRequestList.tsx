import { useId, useRef, useState } from "react"
import { ExternalLink } from "lucide-react"
import {
  usePullRequests,
  useSetExplainDiffInterval,
  type PullRequest,
} from "@/api/hooks/pull-requests"
import type { TicketDetail } from "@/api/hooks/tickets"
import { Badge } from "@/components/ui/badge"
import { Input } from "@/components/ui/input"
import { PullRequestCommits } from "@/components/tickets/PullRequestCommits"
import { formatRelativeTime } from "@/lib/time"

type TicketPullRequest = TicketDetail["pull_requests"][number]

/**
 * Reads the interval field: blank is off (`null`), a positive whole number is minutes, and
 * anything else is `undefined` — not an interval, so nothing is saved.
 */
function parseInterval(raw: string): number | null | undefined {
  const text = raw.trim()
  if (text === "") return null
  if (!/^\d+$/.test(text)) return undefined
  const minutes = Number(text)
  return minutes >= 1 ? minutes : undefined
}

/**
 * How often the explain-diffs cron should look at this PR. Saves on blur and on Enter, and
 * only when the value actually changed, so tabbing through the field sends nothing.
 */
function ExplainDiffIntervalInput({ pullRequest }: { pullRequest: PullRequest }) {
  const saved = pullRequest.explain_diff_interval_minutes ?? null
  const [draft, setDraft] = useState(saved === null ? "" : String(saved))
  const [invalid, setInvalid] = useState(false)
  // What the server was last told, so Enter followed by blur does not send twice while the
  // listing is still refetching.
  const lastSent = useRef<number | null>(saved)
  const saveInterval = useSetExplainDiffInterval()
  const inputId = useId()
  const errorId = useId()

  const commit = (input: HTMLInputElement) => {
    // A browser that let letters into a number field reports them as badInput with value "".
    const minutes = input.validity.badInput ? undefined : parseInterval(draft)
    if (minutes === undefined) {
      setInvalid(true)
      return
    }
    setInvalid(false)
    if (minutes === lastSent.current) return
    const previous = lastSent.current
    lastSent.current = minutes
    saveInterval.mutate(
      { pullRequestId: pullRequest.id, intervalMinutes: minutes },
      // A failed save told the server nothing, so the same value may be tried again.
      { onError: () => (lastSent.current = previous) },
    )
  }

  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <label htmlFor={inputId} className="text-muted-foreground">
        Explain-diff interval (minutes)
      </label>
      <Input
        id={inputId}
        type="number"
        inputMode="numeric"
        min={1}
        step={1}
        placeholder="off"
        className="h-7 w-20"
        value={draft}
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? errorId : undefined}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={(event) => commit(event.currentTarget)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault()
            commit(event.currentTarget)
          }
        }}
      />
      {invalid && (
        <span id={errorId} role="alert" className="text-destructive">
          Enter a whole number of minutes, or leave it blank for off.
        </span>
      )}
      {saveInterval.isError && !invalid && (
        <span role="alert" className="text-destructive">
          Could not save the interval.
        </span>
      )}
    </span>
  )
}

function PullRequestRow({
  pullRequest,
  listed,
  explainDiffOn,
}: {
  pullRequest: TicketPullRequest
  listed: PullRequest | undefined
  /** The ticket's explain-diff switch; off means the cron skips this PR whatever its interval. */
  explainDiffOn: boolean
}) {
  const commentCount = listed?.comment_count ?? 0
  const session = listed?.last_triage_session ?? null
  const pushedAt = listed?.last_pushed_at ?? null
  const explanation = listed?.explanation ?? null

  return (
    <li className="flex flex-wrap items-center gap-2 py-2 text-sm">
      <a
        href={pullRequest.url}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 font-medium text-primary underline-offset-4 hover:underline"
      >
        #{pullRequest.number}
        <ExternalLink aria-hidden="true" className="size-3.5" />
      </a>
      <Badge variant="outline">{pullRequest.state}</Badge>
      <span className="text-muted-foreground">{commentCount} comments</span>
      {session !== null && (
        <span data-slot="pr-triage-session" className="font-medium text-foreground">
          {session.name}
        </span>
      )}
      {pushedAt !== null && (
        <span className="text-muted-foreground">
          pushed{" "}
          <time dateTime={pushedAt} title={new Date(pushedAt).toLocaleString()}>
            {formatRelativeTime(pushedAt)}
          </time>
        </span>
      )}
      {explanation !== null && listed !== undefined && (
        <>
          <a
            href={`/api/pull-requests/${pullRequest.id}/explanation`}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
          >
            Explanation
            <ExternalLink aria-hidden="true" className="size-3.5" />
          </a>
          {explanation.head_sha !== listed.head_sha && (
            <Badge
              variant="secondary"
              title={`Explains ${explanation.head_sha.slice(0, 7)}; the branch is now at ${listed.head_sha.slice(0, 7)}`}
            >
              outdated
            </Badge>
          )}
        </>
      )}
      {listed !== undefined && (
        // Keyed on the saved value so a change made elsewhere resets the field.
        <ExplainDiffIntervalInput
          key={listed.explain_diff_interval_minutes ?? "off"}
          pullRequest={listed}
        />
      )}
      {!explainDiffOn && listed?.explain_diff_interval_minutes != null && (
        <span className="text-muted-foreground">
          Paused: diff explanations are off for this ticket.
        </span>
      )}
      <PullRequestCommits pullRequestId={pullRequest.id} />
    </li>
  )
}

export function PullRequestList({ ticket }: { ticket: TicketDetail }) {
  // The ticket only names its PRs, so the comment count, the last triage session, the last
  // push and the explanation come from the pull request listing, matched on id. A ticket with
  // no PRs never needs that request.
  const hasPullRequests = ticket.pull_requests.length > 0
  const { data, isPending, isError } = usePullRequests({ enabled: hasPullRequests })
  const byId = new Map((data ?? []).map((pr) => [pr.id, pr]))

  return (
    <section aria-labelledby="pull-requests-heading" className="flex flex-col gap-2">
      <h2 id="pull-requests-heading" className="text-lg font-medium">
        Pull requests
      </h2>
      {!hasPullRequests ? (
        <p className="text-sm text-muted-foreground">No pull requests.</p>
      ) : isPending ? (
        <p className="text-sm text-muted-foreground">Loading pull requests…</p>
      ) : isError ? (
        <p role="alert" className="text-sm text-destructive">
          Could not load pull requests.
        </p>
      ) : (
        <ul aria-label="Pull requests" className="flex flex-col divide-y">
          {ticket.pull_requests.map((pullRequest) => (
            <PullRequestRow
              key={pullRequest.id}
              pullRequest={pullRequest}
              listed={byId.get(pullRequest.id)}
              explainDiffOn={ticket.automations.explain_diff}
            />
          ))}
        </ul>
      )}
    </section>
  )
}
