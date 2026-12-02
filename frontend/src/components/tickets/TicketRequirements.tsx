import { useRef, useState } from "react"
import { X } from "lucide-react"
import {
  useAddRequirement,
  useRemoveRequirement,
  useRunTicketCheckItem,
  type Requirement,
  type RequirementCheck,
  type RequirementKind,
  type RequirementVerdict,
  type TicketDetail,
} from "@/api/hooks/tickets"
import {
  CheckMeta,
  CheckRunControls,
  ItemRunButton,
  ItemRunStatus,
} from "@/components/tickets/TicketCheckRun"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

/** The groups, in the order they are shown. A `Record` so a new kind needs a heading here. */
const KINDS: Record<RequirementKind, { heading: string; option: string }> = {
  functional: { heading: "Functional", option: "Functional" },
  non_functional: { heading: "Non-functional", option: "Non-functional" },
}
const KIND_KEYS = Object.keys(KINDS) as RequirementKind[]

/**
 * How each verdict reads. Only the theme's own badge variants are used, so each stays legible
 * in dark mode: satisfied is the solid one, partial the muted fill, not satisfied the
 * destructive tint, and unknown — a real answer, for something code cannot show — an outline.
 */
const VERDICTS: Record<
  RequirementVerdict,
  { label: string; variant: "default" | "secondary" | "destructive" | "outline" }
> = {
  satisfied: { label: "Satisfied", variant: "default" },
  partial: { label: "Partial", variant: "secondary" },
  not_satisfied: { label: "Not satisfied", variant: "destructive" },
  unknown: { label: "Unknown", variant: "outline" },
}

function VerdictBadge({ check }: { check: RequirementCheck | undefined }) {
  if (check === undefined) {
    // Never checked is not a verdict, so it is drawn as the faintest thing in the row.
    return (
      <Badge variant="outline" data-verdict="none" className="border-dashed text-muted-foreground">
        Not checked
      </Badge>
    )
  }
  const { label, variant } = VERDICTS[check.verdict]
  return (
    <Badge variant={variant} data-verdict={check.verdict}>
      {label}
    </Badge>
  )
}

function CheckBody({ check }: { check: RequirementCheck }) {
  return (
    <>
      {check.evidence !== "" && (
        <p className="text-sm text-foreground/90 whitespace-pre-wrap">{check.evidence}</p>
      )}
      <CheckMeta
        label="Checked"
        at={check.checked_at}
        commitSha={check.commit_sha}
        session={check.session}
      />
    </>
  )
}

function RequirementRow({ ticketId, requirement }: { ticketId: number; requirement: Requirement }) {
  const remove = useRemoveRequirement(ticketId)
  const runOne = useRunTicketCheckItem(ticketId)
  // Newest first: the first check is where the requirement stands, the rest is how it got there.
  const [latest, ...earlier] = requirement.checks

  return (
    <li data-verdict={latest?.verdict ?? "none"} className="flex flex-col gap-1 py-2">
      <div className="flex items-start gap-2">
        <p className="min-w-0 flex-1 text-sm font-medium whitespace-pre-wrap">{requirement.text}</p>
        <VerdictBadge check={latest} />
        <ItemRunButton
          mutation={runOne}
          check="requirements"
          itemId={requirement.id}
          label={`Check this requirement: ${requirement.text}`}
          run={requirement.last_run}
        />
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={`Remove requirement: ${requirement.text}`}
          disabled={remove.isPending}
          onClick={() => remove.mutate(requirement.id)}
        >
          <X aria-hidden="true" />
        </Button>
      </div>
      <ItemRunStatus mutation={runOne} run={requirement.last_run} />
      {latest !== undefined && <CheckBody check={latest} />}
      {earlier.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-xs text-muted-foreground">
            {earlier.length} earlier {earlier.length === 1 ? "check" : "checks"}
          </summary>
          <ol
            aria-label={`Earlier checks of ${requirement.text}`}
            className="mt-1 flex flex-col gap-2 border-l pl-3"
          >
            {earlier.map((check) => (
              <li key={check.id} className="flex flex-col gap-1">
                <VerdictBadge check={check} />
                <CheckBody check={check} />
              </li>
            ))}
          </ol>
        </details>
      )}
      {remove.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not remove requirement.
        </p>
      )}
    </li>
  )
}

function AddRequirementForm({ ticketId }: { ticketId: number }) {
  const [kind, setKind] = useState<RequirementKind>("functional")
  const [text, setText] = useState("")
  const textRef = useRef<HTMLInputElement>(null)
  const addRequirement = useAddRequirement(ticketId)
  const canSubmit = text.trim() !== "" && !addRequirement.isPending

  return (
    <form
      className="flex flex-wrap items-end gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        if (!canSubmit) return
        addRequirement.mutate(
          { kind, text: text.trim() },
          {
            onSuccess: () => {
              setText("")
              textRef.current?.focus()
            },
          },
        )
      }}
    >
      <div className="flex flex-col gap-1">
        <Label htmlFor="requirement-kind">Kind</Label>
        <select
          id="requirement-kind"
          value={kind}
          onChange={(event) => setKind(event.target.value as RequirementKind)}
          className="h-8 rounded-md border border-input bg-background px-2 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
        >
          {KIND_KEYS.map((key) => (
            <option key={key} value={key}>
              {KINDS[key].option}
            </option>
          ))}
        </select>
      </div>
      <div className="flex min-w-56 flex-1 flex-col gap-1">
        <Label htmlFor="requirement-text">New requirement</Label>
        <Input
          ref={textRef}
          id="requirement-text"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="Imports skip issues that are not in Todo"
          className="h-8"
        />
      </div>
      <Button type="submit" size="sm" disabled={!canSubmit}>
        Add requirement
      </Button>
      {addRequirement.isError && (
        <p role="alert" className="basis-full text-sm text-destructive">
          Could not add requirement.
        </p>
      )}
    </form>
  )
}

/**
 * What the ticket's work has to satisfy, split into what it must do (functional) and what it
 * must be (non-functional), each with where it stands since a session last checked it.
 */
export function TicketRequirements({ ticket }: { ticket: TicketDetail }) {
  const empty = ticket.requirements.length === 0

  return (
    <section aria-labelledby="requirements-heading" className="flex flex-col gap-2">
      <h2 id="requirements-heading" className="text-lg font-medium">
        Requirements
      </h2>
      <CheckRunControls
        ticket={ticket}
        check="requirements"
        label="Check requirements"
        empty={empty}
      />
      {empty ? (
        <p className="text-sm text-muted-foreground">No requirements yet.</p>
      ) : (
        KIND_KEYS.map((kind) => {
          const items = ticket.requirements.filter((requirement) => requirement.kind === kind)
          return (
            <div key={kind} className="flex flex-col gap-1">
              <h3
                id={`requirements-${kind}-heading`}
                className="text-sm font-medium text-muted-foreground"
              >
                {KINDS[kind].heading}
              </h3>
              {items.length === 0 ? (
                <p className="text-sm text-muted-foreground">None.</p>
              ) : (
                <ul
                  aria-labelledby={`requirements-${kind}-heading`}
                  className="flex flex-col divide-y"
                >
                  {items.map((requirement) => (
                    <RequirementRow
                      key={requirement.id}
                      ticketId={ticket.id}
                      requirement={requirement}
                    />
                  ))}
                </ul>
              )}
            </div>
          )
        })
      )}
      <AddRequirementForm ticketId={ticket.id} />
    </section>
  )
}
