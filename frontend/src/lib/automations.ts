import type { TicketAutomations } from "@/api/hooks/tickets"

export type Automation = keyof TicketAutomations

/**
 * What each cron automation is called in the UI. A `Record` so an automation the API grows
 * is a compile error here until it has a label.
 */
export const AUTOMATIONS: Record<Automation, { label: string; description: string }> = {
  ticket_brief: {
    label: "Ticket brief",
    description: "Write a brief while this ticket is in Linear's Todo.",
  },
  pr_triage: {
    label: "PR comment triage",
    description: "Triage review comments on this ticket's pull requests.",
  },
  explain_diff: {
    label: "Diff explanations",
    description: "Re-explain this ticket's marked pull requests on their interval.",
  },
}

export const AUTOMATION_KEYS = Object.keys(AUTOMATIONS) as Automation[]

/** The labels of the automations switched off, in display order. */
export function automationsOff(automations: TicketAutomations): string[] {
  return AUTOMATION_KEYS.filter((key) => !automations[key]).map((key) => AUTOMATIONS[key].label)
}
