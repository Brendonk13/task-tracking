import { useState } from "react"
import { useSetWorkingDirectory, type TicketDetail } from "@/api/hooks/tickets"
import { useWorktrees } from "@/api/hooks/worktrees"
import { WorkingDirectoryField } from "@/components/tickets/WorkingDirectoryField"
import { Button } from "@/components/ui/button"

/**
 * The checkout the ticket's sessions run in, and a way to point them at another one. Shown as
 * one line until "Change" is pressed; then the same path box and worktree select as the import
 * form, starting on the ticket's own directory. Blank means the backend's default checkout.
 */
export function TicketWorkingDirectory({ ticket }: { ticket: TicketDetail }) {
  const setDirectory = useSetWorkingDirectory(ticket.id)
  // null = not editing. A string is the path in the box while editing.
  const [draft, setDraft] = useState<string | null>(null)
  const editing = draft !== null
  // Asked only while editing, and again on each edit, so a worktree made since is offered.
  const worktrees = useWorktrees({ enabled: editing })

  const cancel = () => {
    setDraft(null)
    setDirectory.reset()
  }
  const save = () => {
    if (draft === null || setDirectory.isPending) return
    if (draft.trim() === ticket.working_directory) {
      cancel()
      return
    }
    setDirectory.mutate(draft.trim(), { onSuccess: () => setDraft(null) })
  }

  if (!editing) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>Working directory</span>
        {ticket.working_directory.trim() !== "" ? (
          <code className="font-mono text-foreground break-all">{ticket.working_directory}</code>
        ) : (
          <span className="italic">default checkout</span>
        )}
        <Button
          variant="ghost"
          size="xs"
          onClick={() => setDraft(ticket.working_directory)}
          aria-label="Change working directory"
        >
          Change
        </Button>
      </div>
    )
  }

  return (
    <section aria-label="Edit working directory" className="flex max-w-2xl flex-col gap-2">
      <WorkingDirectoryField
        value={draft}
        onChange={setDraft}
        worktrees={worktrees.data}
        failed={worktrees.isError}
        disabled={setDirectory.isPending}
        onKeyDown={(event) => {
          if (event.key === "Enter") save()
          if (event.key === "Escape") cancel()
        }}
      />
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          onClick={save}
          disabled={setDirectory.isPending}
          aria-label="Save working directory"
        >
          {setDirectory.isPending ? "Saving…" : "Save"}
        </Button>
        <Button size="sm" variant="ghost" onClick={cancel} disabled={setDirectory.isPending}>
          Cancel
        </Button>
      </div>
      {setDirectory.isError && (
        <p role="alert" className="text-sm text-destructive">
          {setDirectory.error.message}
        </p>
      )}
    </section>
  )
}
