import { useId, type KeyboardEvent } from "react"
import type { Worktrees } from "@/api/hooks/worktrees"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

/** The select's value while the path in the box is none of the worktrees. */
const CUSTOM_PATH = ""

/**
 * One option label per worktree, `name — branch`, with each name padded to the longest so the
 * branches line up in the select's monospace font. The padding is non-breaking spaces because
 * an `<option>` collapses ordinary runs of whitespace.
 */
function worktreeOptionLabels(worktrees: Worktrees["worktrees"]): string[] {
  const width = Math.max(0, ...worktrees.map((worktree) => worktree.name.length))
  return worktrees.map(
    (worktree) => `${worktree.name.padEnd(width, "\u00A0")} — ${worktree.branch ?? "no branch"}`,
  )
}

/**
 * Where a ticket's sessions run: a path box the person can type in, and a worktree select
 * that fills it. The box is the value sent; the select is only a quicker way to fill it, so it
 * reads "Custom path" whenever the box holds anything else.
 */
export function WorkingDirectoryField({
  value,
  onChange,
  worktrees,
  failed,
  disabled,
  onKeyDown,
}: {
  value: string
  onChange: (path: string) => void
  worktrees: Worktrees | undefined
  failed: boolean
  disabled: boolean
  onKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void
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
        onKeyDown={onKeyDown}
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
