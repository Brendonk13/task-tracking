import { useId, type ReactNode } from "react"
import { Checkbox } from "@/components/ui/checkbox"
import { AUTOMATIONS, SCHEDULED_AUTOMATION_KEYS, type ScheduledAutomation } from "@/lib/automations"

interface AutomationCheckboxProps {
  automation: ScheduledAutomation
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
  /** Anything a caller wants under the description; the ticket page's schedule and run controls. */
  children?: ReactNode
}

/**
 * One schedule's checkbox, checked meaning on, labelled by the automation and described by
 * what it does. It holds no state and sends nothing, so the ticket page (which saves each
 * click) and the import form (which keeps them until the ticket is made) can both use it.
 */
export function AutomationCheckbox({
  automation,
  checked,
  onChange,
  disabled,
  children,
}: AutomationCheckboxProps) {
  const id = useId()
  const descriptionId = `${id}-description`

  return (
    <div className="flex items-start gap-2 text-sm">
      <Checkbox
        id={id}
        className="mt-0.5"
        checked={checked}
        disabled={disabled}
        aria-describedby={descriptionId}
        onCheckedChange={(value) => onChange(value === true)}
      />
      <div className="flex min-w-0 flex-col">
        <label htmlFor={id} className="cursor-pointer font-medium select-none">
          {AUTOMATIONS[automation].label}
        </label>
        <span id={descriptionId} className="text-muted-foreground">
          {AUTOMATIONS[automation].description}
        </span>
        {children}
      </div>
    </div>
  )
}

interface AutomationCheckboxesProps {
  value: Record<ScheduledAutomation, boolean>
  onChange: (key: ScheduledAutomation, checked: boolean) => void
  disabled?: boolean
}

/** One checkbox per schedule, as a list; the import form's choice of what starts switched on. */
export function AutomationCheckboxes({ value, onChange, disabled }: AutomationCheckboxesProps) {
  return (
    <ul className="flex flex-col gap-2">
      {SCHEDULED_AUTOMATION_KEYS.map((key) => (
        <li key={key}>
          <AutomationCheckbox
            automation={key}
            checked={value[key]}
            disabled={disabled}
            onChange={(checked) => onChange(key, checked)}
          />
        </li>
      ))}
    </ul>
  )
}
