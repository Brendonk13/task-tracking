import { useId, type ReactNode } from "react"
import type { TicketAutomations } from "@/api/hooks/tickets"
import { Checkbox } from "@/components/ui/checkbox"
import { AUTOMATION_KEYS, AUTOMATIONS, type Automation } from "@/lib/automations"

interface AutomationCheckboxesProps {
  value: TicketAutomations
  onChange: (key: Automation, checked: boolean) => void
  disabled?: boolean
  /** Anything a caller wants under one automation's description; the ticket page's run controls. */
  renderExtra?: (key: Automation) => ReactNode
}

/**
 * One checkbox per cron automation, checked meaning on. It holds no state and sends nothing:
 * the ticket page saves each change as it is made, and the import form keeps them until the
 * ticket is created, so both hand in the value and hear about each click.
 */
export function AutomationCheckboxes({
  value,
  onChange,
  disabled,
  renderExtra,
}: AutomationCheckboxesProps) {
  const baseId = useId()

  return (
    <ul className="flex flex-col gap-2">
      {AUTOMATION_KEYS.map((key) => {
        const id = `${baseId}-${key}`
        const descriptionId = `${id}-description`
        return (
          <li key={key} className="flex items-start gap-2 text-sm">
            <Checkbox
              id={id}
              className="mt-0.5"
              checked={value[key]}
              disabled={disabled}
              aria-describedby={descriptionId}
              onCheckedChange={(checked) => onChange(key, checked === true)}
            />
            <div className="flex min-w-0 flex-col">
              <label htmlFor={id} className="cursor-pointer font-medium select-none">
                {AUTOMATIONS[key].label}
              </label>
              <span id={descriptionId} className="text-muted-foreground">
                {AUTOMATIONS[key].description}
              </span>
              {renderExtra?.(key)}
            </div>
          </li>
        )
      })}
    </ul>
  )
}
