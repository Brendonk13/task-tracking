import { useId, useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { formatEasternTime, formatEasternTimeShort } from "@/lib/time"

/**
 * How a schedule is edited and shown, shared by a ticket's automations and the global ones on
 * the Automations page. `label` is the automation's name, which the controls' accessible names
 * carry so a screen reader is told whose schedule each one is.
 */

/**
 * A schedule's cron expression, edited as text and saved only when asked — Enter or Save —
 * because a half-typed expression is not one the backend can schedule. The backend checks it
 * and tidies its spacing; a refusal is shown here, with its reason, and the text stays so it
 * can be fixed.
 *
 * `draft` is null while untouched, so the field follows the saved value when it changes from
 * elsewhere, and is put back to null after a save so it shows the expression as the backend
 * stored it.
 */
export function CronField({
  label,
  saved,
  saving,
  error,
  onSave,
}: {
  label: string
  saved: string
  saving: boolean
  error: string | undefined
  onSave: (cron: string, onSaved: () => void) => void
}) {
  const [draft, setDraft] = useState<string | null>(null)
  const inputId = useId()
  const hintId = useId()
  const errorId = useId()
  const text = draft ?? saved
  const changed = text !== saved

  const save = () => {
    if (!changed || saving) return
    onSave(text, () => setDraft(null))
  }

  return (
    <div className="mt-1 flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={inputId} className="text-muted-foreground">
          {/* The visible word is enough beside the row's name; a screen reader is told whose. */}
          Cron <span className="sr-only">schedule for {label}</span>
        </label>
        <Input
          id={inputId}
          autoComplete="off"
          spellCheck={false}
          className="h-7 w-40 font-mono"
          value={text}
          aria-invalid={error !== undefined || undefined}
          aria-describedby={error !== undefined ? `${hintId} ${errorId}` : hintId}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault()
              save()
            }
          }}
        />
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-label={`Save cron schedule for ${label}`}
          disabled={!changed || saving}
          onClick={save}
        >
          Save
        </Button>
      </div>
      <span id={hintId} className="text-xs text-muted-foreground">
        Minute, hour, day of month, month, day of week, in US Eastern time.
      </span>
      {error !== undefined && (
        <span id={errorId} role="alert" className="text-destructive">
          {error}
        </span>
      )}
    </div>
  )
}

/**
 * When a schedule fires next, as the backend worked it out. An off schedule has no next run,
 * so it says it is off rather than showing an empty list.
 */
export function NextRuns({
  label,
  enabled,
  nextRuns,
}: {
  label: string
  enabled: boolean
  nextRuns: string[]
}) {
  if (!enabled) {
    return <p className="mt-1 text-muted-foreground">Off — nothing is scheduled.</p>
  }
  return (
    <ul aria-label={`Next runs of ${label}`} className="mt-1 flex flex-col">
      {nextRuns.map((iso) => (
        <li key={iso}>
          Next run at{" "}
          <time dateTime={iso} title={formatEasternTime(iso)}>
            {formatEasternTimeShort(iso)}
          </time>
        </li>
      ))}
    </ul>
  )
}
