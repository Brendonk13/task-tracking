import { useState } from "react"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

/** How many lines of code a hunk shows before the rest is folded away. */
export const DIFF_HUNK_TAIL_LINES = 8

type LineKind = "header" | "add" | "remove" | "context"

function lineKind(line: string): LineKind {
  if (line.startsWith("@@")) return "header"
  if (line.startsWith("+")) return "add"
  if (line.startsWith("-")) return "remove"
  return "context"
}

const LINE_CLASS_NAME: Record<LineKind, string> = {
  header: "bg-sky-500/10 text-sky-700 dark:text-sky-300",
  add: "bg-emerald-500/15 text-emerald-900 dark:text-emerald-200",
  remove: "bg-red-500/15 text-red-900 dark:text-red-200",
  context: "text-foreground/90",
}

/**
 * The code a review comment is about, as GitHub hands it over: an `@@ … @@` header, then lines
 * marked ` `, `+` or `-`. GitHub's hunk ends on the line the comment is anchored to, so only
 * the tail is shown (the header kept on top), that last line is marked, and the whole hunk is a
 * click away.
 */
export function DiffHunk({
  hunk,
  tailLines = DIFF_HUNK_TAIL_LINES,
  label = "Diff hunk",
}: {
  hunk: string
  tailLines?: number
  label?: string
}) {
  const [expanded, setExpanded] = useState(false)
  const lines = hunk.replace(/\n+$/, "").split("\n")
  const header = lines[0]?.startsWith("@@") ? lines[0] : null
  const code = header === null ? lines : lines.slice(1)
  const truncated = code.length > tailLines
  const shown = truncated && !expanded ? code.slice(-tailLines) : code
  const rows = header === null ? shown : [header, ...shown]

  return (
    <div className="flex flex-col gap-1">
      <div
        role="group"
        aria-label={label}
        className="overflow-x-auto rounded-md border bg-muted/30 font-mono text-xs leading-5"
      >
        <div className="w-fit min-w-full py-1">
          {rows.map((line, index) => {
            const kind = lineKind(line)
            const anchored = index === rows.length - 1 && kind !== "header"
            return (
              <div
                key={index}
                data-kind={kind}
                data-anchor={anchored ? "" : undefined}
                className={cn(
                  "border-l-2 border-transparent px-2 whitespace-pre",
                  LINE_CLASS_NAME[kind],
                  anchored && "border-l-primary ring-1 ring-primary/40 ring-inset",
                )}
              >
                {line === "" ? " " : line}
              </div>
            )
          })}
        </div>
      </div>
      {truncated && (
        <Button
          type="button"
          variant="link"
          size="xs"
          className="w-fit px-0"
          aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? "Show less" : `Show full hunk (${code.length} lines)`}
        </Button>
      )}
    </div>
  )
}
