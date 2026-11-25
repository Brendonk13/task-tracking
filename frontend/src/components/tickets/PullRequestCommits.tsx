import { useEffect, useId, useRef, useState, type FormEvent } from "react"
import { ChevronDown, ChevronRight, ExternalLink } from "lucide-react"
import {
  useCommitRangeExplanations,
  useExplainCommitRange,
  usePullRequestCommits,
  type CommitRangeExplanation,
  type PullRequestCommit,
} from "@/api/hooks/pull-requests"
import { Button } from "@/components/ui/button"
import { formatRelativeTime } from "@/lib/time"

const short = (sha: string) => sha.slice(0, 7)
const rangeKey = (base: string, head: string) => `${base}..${head}`

const selectClassName =
  "h-7 max-w-64 rounded-md border border-input bg-background px-2 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"

const externalLinkClassName =
  "inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"

/**
 * What to show for one range: a button to ask for it, its progress, a link to read it, or a
 * retry. Each instance owns its own mutation, so asking for one commit leaves every other row's
 * button alone, and a refused request says why right beside the button that sent it.
 */
function ExplainRangeButton({
  pullRequestId,
  base,
  head,
  explanation,
  label,
}: {
  pullRequestId: number
  base: string
  head: string
  explanation: CommitRangeExplanation | null
  /** What the range is called to a screen reader, e.g. "commit abc1234". */
  label: string
}) {
  const explain = useExplainCommitRange(pullRequestId)
  const ask = () => explain.mutate({ base_sha: base, head_sha: head })

  let control
  if (explanation?.status === "done") {
    control = (
      <a
        href={`/api/pull-requests/${pullRequestId}/commit-explanations/${explanation.id}`}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={`View explanation of ${label}`}
        className={externalLinkClassName}
      >
        View explanation
        <ExternalLink aria-hidden="true" className="size-3.5" />
      </a>
    )
  } else if (explanation?.status === "running") {
    control = (
      <Button size="xs" variant="outline" disabled aria-label={`Explaining ${label}`}>
        Explaining…
      </Button>
    )
  } else if (explanation?.status === "pending" || explain.isPending) {
    control = (
      <Button size="xs" variant="outline" disabled aria-label={`Queued ${label}`}>
        Queued…
      </Button>
    )
  } else if (explanation?.status === "failed") {
    control = (
      <Button
        size="xs"
        variant="destructive"
        title={explanation.error || undefined}
        aria-label={`Retry explaining ${label}`}
        onClick={ask}
      >
        Retry
      </Button>
    )
  } else {
    control = (
      <Button size="xs" variant="outline" aria-label={`Explain ${label}`} onClick={ask}>
        Explain
      </Button>
    )
  }

  return (
    <span className="inline-flex items-center gap-2">
      {control}
      {explain.isError && (
        <span role="alert" className="text-destructive">
          {explain.error.message}
        </span>
      )}
    </span>
  )
}

function CommitRow({
  pullRequestId,
  commit,
  explanation,
}: {
  pullRequestId: number
  commit: PullRequestCommit
  explanation: CommitRangeExplanation | null
}) {
  return (
    <li className="flex flex-wrap items-center gap-2 py-1.5">
      <code className="font-mono text-xs text-muted-foreground">{commit.short_sha}</code>
      <span className="min-w-0 flex-1 truncate" title={commit.headline}>
        {commit.headline}
      </span>
      {commit.committed_at !== null && (
        <time
          dateTime={commit.committed_at}
          title={new Date(commit.committed_at).toLocaleString()}
          className="text-muted-foreground"
        >
          {formatRelativeTime(commit.committed_at)}
        </time>
      )}
      <a
        href={commit.compare_url}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={`Compare ${commit.short_sha} on GitHub`}
        className={externalLinkClassName}
      >
        Compare
        <ExternalLink aria-hidden="true" className="size-3.5" />
      </a>
      <ExplainRangeButton
        pullRequestId={pullRequestId}
        base={commit.base_sha}
        head={commit.sha}
        explanation={explanation}
        label={`commit ${commit.short_sha}`}
      />
    </li>
  )
}

/**
 * Asks for any range of the loaded commits at once — "the last three pushes", say — rather than
 * one commit at a time. The start is exclusive, as in `git diff start..end`, so the PR base is
 * offered as a start to cover a range from the very first commit. The backend is the judge of
 * whether the range makes sense, and its 400 is shown as it came.
 */
function RangeForm({
  pullRequestId,
  commits,
  baseSha,
}: {
  pullRequestId: number
  commits: PullRequestCommit[]
  baseSha: string
}) {
  const [start, setStart] = useState(baseSha)
  const [end, setEnd] = useState(commits[0]?.sha ?? "")
  const explain = useExplainCommitRange(pullRequestId)
  const startId = useId()
  const endId = useId()

  const submit = (event: FormEvent) => {
    event.preventDefault()
    explain.mutate({ base_sha: start, head_sha: end })
  }

  const option = (commit: PullRequestCommit) => (
    <option key={commit.sha} value={commit.sha}>
      {commit.short_sha} {commit.headline}
    </option>
  )

  return (
    <form
      aria-label="Explain a commit range"
      onSubmit={submit}
      className="flex flex-wrap items-center gap-2"
    >
      <label htmlFor={startId} className="text-muted-foreground">
        Start commit
      </label>
      <select
        id={startId}
        value={start}
        onChange={(event) => setStart(event.target.value)}
        className={selectClassName}
      >
        <option value={baseSha}>{short(baseSha)} (PR base)</option>
        {commits.map(option)}
      </select>
      <label htmlFor={endId} className="text-muted-foreground">
        End commit
      </label>
      <select
        id={endId}
        value={end}
        onChange={(event) => setEnd(event.target.value)}
        className={selectClassName}
      >
        {commits.map(option)}
      </select>
      <Button type="submit" size="xs" variant="outline" disabled={explain.isPending}>
        Explain range
      </Button>
      {explain.isError && (
        <span role="alert" className="text-destructive">
          {explain.error.message}
        </span>
      )}
    </form>
  )
}

/** The open panel: only mounted once the section is expanded, so GitHub is asked no sooner. */
function CommitsPanel({ id, pullRequestId }: { id: string; pullRequestId: number }) {
  const commits = usePullRequestCommits(pullRequestId)
  const explanations = useCommitRangeExplanations(pullRequestId)
  const listRef = useRef<HTMLUListElement>(null)
  const sentinelRef = useRef<HTMLLIElement>(null)
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = commits

  // Infinite scroll inside the bounded list: the next page is fetched when the sentinel below
  // the last row scrolls into view. The "Load more" button stays as the fallback, for browsers
  // (and test environments) with no IntersectionObserver and for keyboard users.
  useEffect(() => {
    const sentinel = sentinelRef.current
    if (!sentinel || !hasNextPage || typeof IntersectionObserver === "undefined") return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && !isFetchingNextPage) {
          void fetchNextPage()
        }
      },
      { root: listRef.current },
    )
    observer.observe(sentinel)
    return () => observer.disconnect()
  }, [hasNextPage, isFetchingNextPage, fetchNextPage])

  if (commits.isPending) {
    return (
      <p id={id} className="text-muted-foreground">
        Loading commits…
      </p>
    )
  }
  if (commits.isError) {
    return (
      <p id={id} role="alert" className="text-destructive">
        Could not load commits: {commits.error.message}
      </p>
    )
  }

  const items = commits.data.pages.flatMap((page) => page.items)
  const baseSha = commits.data.pages[0]?.base_sha ?? ""
  // The explanations list is the fresh one — it is what polls — so it wins over the copy each
  // commit carried when its page was read.
  const byRange = new Map(
    (explanations.data ?? []).map((explanation) => [
      rangeKey(explanation.base_sha, explanation.head_sha),
      explanation,
    ]),
  )
  const ownRanges = new Set(items.map((commit) => rangeKey(commit.base_sha, commit.sha)))
  // Ranges that are not one loaded commit's own change have no row to sit on, so they are
  // listed on their own. A single commit further down than the pages loaded so far shows here
  // too until its page arrives, which is better than not showing at all.
  const otherRanges = (explanations.data ?? []).filter(
    (explanation) => !ownRanges.has(rangeKey(explanation.base_sha, explanation.head_sha)),
  )

  return (
    <div id={id} className="flex flex-col gap-2">
      {items.length === 0 ? (
        <p className="text-muted-foreground">No commits.</p>
      ) : (
        <ul
          ref={listRef}
          aria-label="Commits"
          className="max-h-72 divide-y overflow-y-auto rounded-md border px-2"
        >
          {items.map((commit) => (
            <CommitRow
              key={commit.sha}
              pullRequestId={pullRequestId}
              commit={commit}
              explanation={
                byRange.get(rangeKey(commit.base_sha, commit.sha)) ?? commit.explanation ?? null
              }
            />
          ))}
          {hasNextPage && (
            <li ref={sentinelRef} className="py-1.5">
              <Button
                size="xs"
                variant="ghost"
                disabled={isFetchingNextPage}
                onClick={() => void fetchNextPage()}
              >
                {isFetchingNextPage ? "Loading…" : "Load more"}
              </Button>
            </li>
          )}
        </ul>
      )}
      {items.length > 0 && baseSha !== "" && (
        <RangeForm pullRequestId={pullRequestId} commits={items} baseSha={baseSha} />
      )}
      {otherRanges.length > 0 && (
        <ul aria-label="Range explanations" className="flex flex-col gap-1">
          {otherRanges.map((explanation) => {
            const range = `${short(explanation.base_sha)}..${short(explanation.head_sha)}`
            return (
              <li key={explanation.id} className="flex flex-wrap items-center gap-2">
                <code className="font-mono text-xs text-muted-foreground">{range}</code>
                <ExplainRangeButton
                  pullRequestId={pullRequestId}
                  base={explanation.base_sha}
                  head={explanation.head_sha}
                  explanation={explanation}
                  label={`range ${range}`}
                />
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

/**
 * A PR's commits, one row each with its GitHub compare link and an explanation of just that
 * commit, plus a form for any wider range. Collapsed by default: listing commits is a live
 * GitHub read, and a ticket page with several PRs should not make one per PR on every visit.
 */
export function PullRequestCommits({ pullRequestId }: { pullRequestId: number }) {
  const [open, setOpen] = useState(false)
  const panelId = useId()
  const Chevron = open ? ChevronDown : ChevronRight

  return (
    <div className="flex basis-full flex-col gap-2">
      <Button
        size="xs"
        variant="ghost"
        className="self-start"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((was) => !was)}
      >
        <Chevron aria-hidden="true" />
        Commits
      </Button>
      {open && <CommitsPanel id={panelId} pullRequestId={pullRequestId} />}
    </div>
  )
}
