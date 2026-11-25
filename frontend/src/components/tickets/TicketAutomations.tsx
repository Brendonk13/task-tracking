import { useId } from "react"
import { useSetTicketAutomations, type TicketDetail } from "@/api/hooks/tickets"
import { Checkbox } from "@/components/ui/checkbox"
import { AUTOMATION_KEYS, AUTOMATIONS } from "@/lib/automations"

export function TicketAutomations({ ticket }: { ticket: TicketDetail }) {
  const setAutomations = useSetTicketAutomations(ticket.id)
  const baseId = useId()

  return (
    <section aria-labelledby="automations-heading" className="flex flex-col gap-2">
      <h2 id="automations-heading" className="text-lg font-medium">
        Automations
      </h2>
      <p className="text-sm text-muted-foreground">
        What the cron does to this ticket on its own. Uncheck one to exclude this ticket from it.
      </p>
      <ul className="flex flex-col gap-2">
        {AUTOMATION_KEYS.map((key) => {
          const id = `${baseId}-${key}`
          const descriptionId = `${id}-description`
          return (
            <li key={key} className="flex items-start gap-2 text-sm">
              <Checkbox
                id={id}
                className="mt-0.5"
                checked={ticket.automations[key]}
                disabled={setAutomations.isPending}
                aria-describedby={descriptionId}
                onCheckedChange={(checked) => setAutomations.mutate({ [key]: checked === true })}
              />
              <div className="flex flex-col">
                <label htmlFor={id} className="cursor-pointer font-medium select-none">
                  {AUTOMATIONS[key].label}
                </label>
                <span id={descriptionId} className="text-muted-foreground">
                  {AUTOMATIONS[key].description}
                </span>
              </div>
            </li>
          )
        })}
      </ul>
      {setAutomations.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not change automations.
        </p>
      )}
    </section>
  )
}
