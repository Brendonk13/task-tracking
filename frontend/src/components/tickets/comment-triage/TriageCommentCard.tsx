import { useEffect, useState, type ReactNode } from "react"
import { Check, ChevronRight, Copy, ExternalLink, Wrench } from "lucide-react"
import type {
  CommentFix,
  CommentTriageJudgement,
  TriageComment,
  TriagePullRequest,
} from "@/api/hooks/comment-triage"
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton"
import { RelativeTime } from "@/components/tickets/RunStatus"
import { DiffHunk } from "@/components/tickets/comment-triage/DiffHunk"
import {
  SHORT_SHA_LENGTH,
  commentLocation,
  commitUrl,
  kindLabel,
  verdictClassName,
  verdictLabel,
} from "@/components/tickets/comment-triage/labels"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { cn } from "@/lib/utils"

const COPIED_MS = 2000

/** A closed-by-default block, as a custom prompt's answer is, so a card stays short. */
function Folded({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="group text-sm">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-3.5 transition-transform group-open:rotate-90"
        />
        {title}
      </summary>
      <div className="mt-1 pl-4.5">{children}</div>
    </details>
  )
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copiedAt, setCopiedAt] = useState<number | null>(null)

  useEffect(() => {
    if (copiedAt === null) return
    const timer = setTimeout(() => setCopiedAt(null), COPIED_MS)
    return () => clearTimeout(timer)
  }, [copiedAt])

  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        title={label}
        onClick={() => {
          navigator.clipboard
            .writeText(text)
            .then(() => setCopiedAt(Date.now()))
            .catch(() => {})
        }}
      >
        {copiedAt !== null ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
      </Button>
      <span role="status" className="sr-only">
        {copiedAt !== null ? "Copied" : ""}
      </span>
    </>
  )
}

function VerdictBadges({ triage }: { triage: CommentTriageJudgement | null }) {
  if (triage === null) {
    return (
      <Badge variant="outline" className="text-muted-foreground italic">
        Not triaged yet
      </Badge>
    )
  }
  return (
    <>
      {triage.verdict !== "" && (
        <Badge variant="outline" className={verdictClassName(triage.verdict)}>
          {verdictLabel(triage.verdict)}
        </Badge>
      )}
      {triage.needs_code_change && <Badge variant="secondary">Needs code change</Badge>}
      {triage.confidence !== null && (
        <span className="text-xs text-muted-foreground" title="Triage confidence">
          {triage.confidence}% confident
        </span>
      )}
    </>
  )
}

/** What the `/github-pr-comment-triage` session concluded, and the reply it drafted. */
function TriageDetails({ triage }: { triage: CommentTriageJudgement }) {
  return (
    <div className="flex flex-col gap-2 text-sm">
      {triage.verdict_reason !== "" && <p className="whitespace-pre-wrap">{triage.verdict_reason}</p>}
      {triage.plan.length > 0 && (
        <div className="flex flex-col gap-1">
          <p className="text-xs font-medium text-muted-foreground">Plan</p>
          <ol aria-label="Fix plan" className="list-decimal pl-5">
            {triage.plan.map((step, index) => (
              <li key={index}>{step}</li>
            ))}
          </ol>
        </div>
      )}
      {triage.confidence_reason !== "" && (
        <p className="text-xs text-muted-foreground whitespace-pre-wrap">
          {triage.confidence_reason}
        </p>
      )}
      {triage.background !== "" && (
        <Folded title="Background">
          <p className="whitespace-pre-wrap text-foreground/90">{triage.background}</p>
        </Folded>
      )}
      {triage.evidence.length > 0 && (
        <Folded title="Evidence">
          <ul className="list-disc pl-4 text-foreground/90">
            {triage.evidence.map((item, index) => (
              <li key={index} className="whitespace-pre-wrap">
                {item}
              </li>
            ))}
          </ul>
        </Folded>
      )}
      {triage.suggested_comment !== "" && (
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-1">
            <p className="text-xs font-medium text-muted-foreground">Suggested reply</p>
            <CopyButton text={triage.suggested_comment} label="Copy suggested reply" />
          </div>
          <blockquote className="border-l-2 pl-3 text-foreground/90 italic whitespace-pre-wrap">
            {triage.suggested_comment}
          </blockquote>
        </div>
      )}
    </div>
  )
}

/** How the newest fix of this comment went, and the session that made it. */
function FixStatus({ fix, pullRequest }: { fix: CommentFix; pullRequest: TriagePullRequest }) {
  const session =
    fix.session === null ? null : (
      <ResumeSessionButton
        sessionId={fix.session.session_id}
        directory={fix.session.directory}
        name={fix.session.name}
      />
    )

  if (fix.status === "running") {
    return (
      <div data-slot="fix-status" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
        <span>
          Fixing{fix.model !== null && ` with ${fix.model}`} · started{" "}
          <RelativeTime iso={fix.created_at} />
        </span>
        {session}
      </div>
    )
  }

  const problems = fix.problems.filter((problem) => problem !== "")
  return (
    <div data-slot="fix-status" className="flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        {fix.status === "fixed" && (
          <>
            <span className="text-emerald-700 dark:text-emerald-300">Fixed in</span>
            {fix.commit_sha !== "" && (
              <a
                href={commitUrl(pullRequest, fix.commit_sha)}
                target="_blank"
                rel="noopener noreferrer"
                title={fix.commit_sha}
                className="font-mono text-primary underline-offset-4 hover:underline"
              >
                {fix.commit_sha.slice(0, SHORT_SHA_LENGTH)}
              </a>
            )}
            {fix.reply_url !== "" && (
              <a
                href={fix.reply_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
              >
                reply
                <ExternalLink aria-hidden="true" className="size-3" />
              </a>
            )}
          </>
        )}
        {fix.status === "skipped" && <span className="text-muted-foreground">Skipped, no change made</span>}
        {fix.status === "failed" && <span className="text-destructive">Fix failed</span>}
        <span className="text-xs text-muted-foreground">
          <RelativeTime iso={fix.updated_at} />
          {fix.model !== null && ` · ${fix.model}`}
        </span>
        {session}
      </div>
      {fix.note !== "" && (
        <p
          className={cn(
            "whitespace-pre-wrap",
            fix.status === "failed" ? "text-destructive" : "text-foreground/90",
          )}
        >
          {fix.note}
        </p>
      )}
      {problems.map((problem) => (
        <p key={problem} className="text-destructive whitespace-pre-wrap">
          {problem}
        </p>
      ))}
    </div>
  )
}

export interface TriageCommentCardProps {
  comment: TriageComment
  pullRequest: TriagePullRequest
  selected: boolean
  /** Whether this comment can be picked for a fix run with others on its PR. */
  selectable: boolean
  onSelectedChange: (selected: boolean) => void
  /** Why no fix can start from this card now; null when one can. */
  fixBlockedReason: string | null
  model: string
  onFix: () => void
}

/**
 * One review conversation: who said what, about which code, what the triage made of it, and
 * how its newest fix went. Its box selects it for a fix run with others on the same PR; its
 * "Fix & reply" starts a run on just this comment.
 */
export function TriageCommentCard({
  comment,
  pullRequest,
  selected,
  selectable,
  onSelectedChange,
  fixBlockedReason,
  model,
  onFix,
}: TriageCommentCardProps) {
  const fixing = comment.fix?.status === "running"
  const location = commentLocation(comment)
  const blockedReason = fixing ? "This comment is being fixed now." : fixBlockedReason
  const fixTitle =
    blockedReason ?? `Fix this comment with ${model}, push, and reply on GitHub with the commit`

  return (
    <article
      aria-label={`Comment by ${comment.author}`}
      data-answered={comment.answered ? "" : undefined}
      className={cn(
        "flex flex-col gap-3 rounded-lg border bg-card p-3 text-card-foreground shadow-xs",
        comment.answered && "opacity-75",
      )}
    >
      <header className="flex flex-wrap items-center gap-2 text-sm">
        <Checkbox
          aria-label={`Select comment by ${comment.author}`}
          checked={selected}
          disabled={fixing || !selectable}
          onCheckedChange={(checked) => onSelectedChange(checked === true)}
        />
        <span className="font-medium">{comment.author}</span>
        {comment.is_bot && <Badge variant="secondary">bot</Badge>}
        <span className="text-xs text-muted-foreground">{kindLabel(comment.kind)}</span>
        {location !== "" && (
          <code className="min-w-0 font-mono text-xs break-all text-muted-foreground">{location}</code>
        )}
        <a
          href={comment.url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open comment by ${comment.author} on GitHub`}
          title="Open on GitHub"
          className="text-primary"
        >
          <ExternalLink aria-hidden="true" className="size-3.5" />
        </a>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {comment.answered && <Badge variant="outline">Answered</Badge>}
          <VerdictBadges triage={comment.triage} />
        </div>
      </header>

      {comment.diff_hunk !== "" ? (
        <DiffHunk hunk={comment.diff_hunk} label={`Code for ${location || "comment"}`} />
      ) : (
        comment.kind === "review_comment" && (
          <p className="text-xs text-muted-foreground italic">
            Code not loaded — refresh from GitHub.
          </p>
        )
      )}

      <p className="text-sm whitespace-pre-wrap">{comment.body}</p>

      {comment.replies.length > 0 && (
        <ol aria-label="Replies" className="flex flex-col gap-2 border-l-2 pl-3">
          {comment.replies.map((reply) => (
            <li key={reply.id} className="flex flex-col gap-0.5 text-sm">
              <div className="flex items-center gap-2 text-xs">
                <span className="font-medium">{reply.author}</span>
                {reply.is_mine && <Badge variant="outline">you</Badge>}
                <a
                  href={reply.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  aria-label={`Open reply by ${reply.author} on GitHub`}
                  className="text-primary"
                >
                  <ExternalLink aria-hidden="true" className="size-3" />
                </a>
              </div>
              <p className="whitespace-pre-wrap text-foreground/90">{reply.body}</p>
            </li>
          ))}
        </ol>
      )}

      {comment.triage !== null && <TriageDetails triage={comment.triage} />}

      {comment.fix !== null && <FixStatus fix={comment.fix} pullRequest={pullRequest} />}

      <div>
        <span title={fixTitle} className="inline-block">
          <Button
            type="button"
            variant="outline"
            size="sm"
            title={fixTitle}
            disabled={blockedReason !== null}
            onClick={onFix}
          >
            <Wrench aria-hidden="true" />
            Fix &amp; reply
          </Button>
        </span>
      </div>
    </article>
  )
}
