import type { BriefSection, TicketAutomations } from "@/api/hooks/tickets"
import type { components } from "@/api/schema.d.ts"

/** Every job a ticket can have run by hand: what its Run now buttons and `automation_runs` name. */
export type Automation = components["schemas"]["Automation"]

/** The automations that can be put on a clock: the keys of a ticket's `automations`. */
export type ScheduledAutomation = keyof TicketAutomations

/**
 * What each automation is called in the UI. A `Record` so an automation the API grows
 * is a compile error here until it has a label.
 */
export const AUTOMATIONS: Record<Automation, { label: string; description: string }> = {
  ticket_brief: {
    label: "Ticket brief",
    description: "Write a brief of the Linear issue. It has no schedule: it is written only when asked.",
  },
  pr_triage: {
    label: "PR comment triage",
    description: "Triage the unanswered review comments on this ticket's pull requests.",
  },
  explain_diff: {
    label: "Diff explanations",
    description: "Re-explain this ticket's open pull requests whose branch has moved.",
  },
}

/** Every automation, in display order: the brief, then the two that have a schedule. */
export const AUTOMATION_KEYS = Object.keys(AUTOMATIONS) as Automation[]

/**
 * The automations a ticket keeps a schedule for, in display order. Spelled out as a `Record`
 * for the same reason as `AUTOMATIONS`: a schedule the API grows must be placed here.
 */
const SCHEDULED: Record<ScheduledAutomation, true> = { pr_triage: true, explain_diff: true }

export const SCHEDULED_AUTOMATION_KEYS = AUTOMATION_KEYS.filter(
  (key): key is ScheduledAutomation => key in SCHEDULED,
)

/**
 * The labels of the schedules switched on, in display order. Off is what every ticket starts
 * with, so on is the exception worth pointing out.
 */
export function automationsOn(automations: TicketAutomations): string[] {
  return SCHEDULED_AUTOMATION_KEYS.filter((key) => automations[key].enabled).map(
    (key) => AUTOMATIONS[key].label,
  )
}

/**
 * What each section of the brief is called in the UI, in display order: the tabs of
 * `/ticket-brief`. A `Record` so a section the API grows is a compile error here until it has a
 * label.
 */
export const BRIEF_SECTIONS: Record<BriefSection, string> = {
  brief_background: "Background",
  brief_bug_report: "Bug report",
  brief_api_calls: "API calls",
  brief_next_steps: "Next steps",
}

export const BRIEF_SECTION_KEYS = Object.keys(BRIEF_SECTIONS) as BriefSection[]
