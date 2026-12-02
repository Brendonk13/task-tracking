import { useId, useState } from "react"
import { Download } from "lucide-react"
import { Link } from "react-router-dom"
import { useImportTicket, type TicketImportResult } from "@/api/hooks/tickets"
import { useWorktrees, type Worktrees } from "@/api/hooks/worktrees"
import { AutomationCheckboxes } from "@/components/tickets/AutomationCheckboxes"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Popover,
  PopoverContent,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from "@/components/ui/popover"
import type { ScheduledAutomation } from "@/lib/automations"

/** A new ticket is born with every schedule off; the form starts from the same place. */
const ALL_OFF: Record<ScheduledAutomation, boolean> = { pr_triage: false, explain_diff: false }

/** What the backend answered for the URL, in words, with a way to the ticket when there is one. */
function ImportOutcome({ result }: { result: TicketImportResult }) {
  if (result.ticket_id == null) {
    // `invalid_url` and `not_found`: nothing was imported, and the backend says why.
    return (
      <p role="alert" className="text-sm text-destructive">
        {result.message ?? "That URL could not be imported."}
      </p>
    )
  }
  const link = (
    <Link to={`/tickets/${result.ticket_id}`} className="font-medium underline underline-offset-4">
      Open ticket
    </Link>
  )
  if (result.outcome === "imported") {
    return (
      <p role="status" className="text-sm">
        Imported. {link}
      </p>
    )
  }
  // `adopted` and `exists`: the ticket was here before this form, with schedules somebody may
  // have set on purpose, so neither the checkboxes nor the directory above were applied to it.
  return (
    <p role="status" className="text-sm">
      {result.outcome === "adopted"
        ? "A ticket raised by hand was already tracking this issue; it now has its Linear link."
        : "This issue is already tracked."}{" "}
      Its automations and working directory were left as they were. {link}
    </p>
  )
}

/** The select's value while the path in the box is none of the worktrees. */
const CUSTOM_PATH = ""

/**
 * One option label per worktree, `name — branch`, with each name padded to the longest so the
 * branches line up in the select's monospace font. The padding is non-breaking spaces because
 * an `<option>` collapses ordinary runs of whitespace.
 */
export function worktreeOptionLabels(worktrees: Worktrees["worktrees"]): string[] {
  const width = Math.max(0, ...worktrees.map((worktree) => worktree.name.length))
  return worktrees.map(
    (worktree) => `${worktree.name.padEnd(width, "\u00A0")} — ${worktree.branch ?? "no branch"}`,
  )
}

/**
 * Where the new ticket's sessions run: a path box the person can type in, and a worktree
 * select that fills it. The box is the value sent; the select is only a quicker way to fill
 * it, so it reads "Custom path" whenever the box holds anything else.
 */
function WorkingDirectoryField({
  value,
  onChange,
  worktrees,
  failed,
  disabled,
}: {
  value: string
  onChange: (path: string) => void
  worktrees: Worktrees | undefined
  failed: boolean
  disabled: boolean
}) {
  const inputId = useId()
  const matched = worktrees?.worktrees.some((worktree) => worktree.path === value.trim())
  const labels = worktrees ? worktreeOptionLabels(worktrees.worktrees) : []
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={inputId}>Working directory</Label>
      <Input
        id={inputId}
        autoComplete="off"
        spellCheck={false}
        // Blank is a real choice: the backend runs the sessions in its default checkout.
        placeholder="Default checkout"
        className="font-mono"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
      {worktrees && (
        <select
          aria-label="Worktree"
          value={matched ? value.trim() : CUSTOM_PATH}
          disabled={disabled}
          onChange={(event) => {
            if (event.target.value !== CUSTOM_PATH) onChange(event.target.value)
          }}
          // The look of components/ui/input.tsx, so the two controls read as one field. Monospace
          // so the padded names in worktreeOptionLabels put every branch in the same column.
          className="h-8 w-full font-mono min-w-0 rounded-lg border border-input bg-transparent px-2.5 py-1 text-base transition-colors outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:cursor-not-allowed disabled:bg-input/50 disabled:opacity-50 md:text-sm dark:bg-input/30 dark:disabled:bg-input/80"
        >
          {!matched && <option value={CUSTOM_PATH}>Custom path</option>}
          {worktrees.worktrees.map((worktree, index) => (
            <option key={worktree.path} value={worktree.path}>
              {labels[index]}
            </option>
          ))}
        </select>
      )}
      {failed && (
        <p className="text-sm text-destructive">Could not list the worktrees; type a path instead.</p>
      )}
    </div>
  )
}

/**
 * Imports one Linear issue by URL, with the schedules to switch on and the working directory
 * chosen before it exists. The choice travels with the import, so a ticket somebody is about
 * to work on is triaged from its first minute, and no session runs in the wrong checkout.
 */
export function ImportTicket() {
  const importTicket = useImportTicket()
  const [open, setOpen] = useState(false)
  // Asked only while the popover is open: the list page has no other use for it, and each
  // opening looks again, so a worktree made since the last one is offered.
  const worktrees = useWorktrees({ enabled: open })
  const [url, setUrl] = useState("")
  const [automations, setAutomations] = useState(ALL_OFF)
  // null = untouched, so the field follows the backend's default directory once it arrives.
  const [directory, setDirectory] = useState<string | null>(null)
  const urlId = useId()

  const trimmed = url.trim()
  const effectiveDirectory = directory ?? worktrees.data?.default_directory ?? ""

  const submit = () => {
    if (trimmed === "" || importTicket.isPending) return
    importTicket.mutate(
      { url: trimmed, automations, workingDirectory: effectiveDirectory.trim() || undefined },
      {
        onSuccess: (result) => {
          // Only a ticket that was really made empties the form: after any other answer the
          // person most likely wants to fix the URL they typed, not type it again.
          if (result.outcome !== "imported") return
          setUrl("")
          setAutomations(ALL_OFF)
          setDirectory(null)
        },
      },
    )
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm">
          <Download aria-hidden="true" />
          Import ticket
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" aria-label="Import ticket" className="w-96 p-3">
        {/* Not a <form>: inside one, each Radix checkbox mounts a hidden native input for
            submission, and nothing here is submitted by the browser — Enter is handled below. */}
        <div className="flex flex-col gap-3">
          <PopoverHeader>
            <PopoverTitle>Import a Linear ticket</PopoverTitle>
          </PopoverHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={urlId}>Linear URL</Label>
            <Input
              id={urlId}
              // Not type="url": the backend decides what a Linear issue URL is, and says so.
              inputMode="url"
              autoComplete="off"
              placeholder="https://linear.app/…/issue/CON-123/…"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") submit()
              }}
            />
          </div>
          <WorkingDirectoryField
            value={effectiveDirectory}
            onChange={setDirectory}
            worktrees={worktrees.data}
            failed={worktrees.isError}
            disabled={importTicket.isPending}
          />
          <fieldset className="flex flex-col gap-2">
            <legend className="pb-1 text-sm font-medium">Automations</legend>
            <p className="text-sm text-muted-foreground">
              Tick one to start the new ticket with it on a schedule, at its default time.
              Every schedule is off otherwise, and can be set on the ticket's page later.
            </p>
            <AutomationCheckboxes
              value={automations}
              disabled={importTicket.isPending}
              onChange={(key, checked) => setAutomations((current) => ({ ...current, [key]: checked }))}
            />
          </fieldset>
          <Button size="sm" onClick={submit} disabled={trimmed === "" || importTicket.isPending}>
            {importTicket.isPending ? "Importing…" : "Import"}
          </Button>
          {importTicket.isError && (
            <p role="alert" className="text-sm text-destructive">
              {importTicket.error.message}
            </p>
          )}
          {importTicket.data && <ImportOutcome result={importTicket.data} />}
        </div>
      </PopoverContent>
    </Popover>
  )
}
