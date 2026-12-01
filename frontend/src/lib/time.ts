const UNITS: { unit: Intl.RelativeTimeFormatUnit; ms: number }[] = [
  { unit: "year", ms: 365 * 24 * 60 * 60 * 1000 },
  { unit: "month", ms: 30 * 24 * 60 * 60 * 1000 },
  { unit: "week", ms: 7 * 24 * 60 * 60 * 1000 },
  { unit: "day", ms: 24 * 60 * 60 * 1000 },
  { unit: "hour", ms: 60 * 60 * 1000 },
  { unit: "minute", ms: 60 * 1000 },
  { unit: "second", ms: 1000 },
]

const formatter = new Intl.RelativeTimeFormat("en", { numeric: "auto" })

/**
 * Formats an ISO timestamp relative to `now` (default: the current clock) in the largest
 * unit that fits, e.g. "2 hours ago", "in 3 days", "now".
 */
export function formatRelativeTime(iso: string, now: number = Date.now()): string {
  const diff = new Date(iso).getTime() - now
  if (Number.isNaN(diff)) return iso
  const magnitude = Math.abs(diff)
  const match = UNITS.find(({ ms }) => magnitude >= ms) ?? UNITS[UNITS.length - 1]!
  return formatter.format(Math.trunc(diff / match.ms), match.unit)
}

const easternFormatter = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
})

/**
 * Formats an ISO timestamp as a time of day in US Eastern time with its zone, e.g.
 * "Nov 29, 3:42 PM EST" (or "EDT" in summer). The work these timestamps describe happens on
 * Eastern time whatever the browser's clock says, so the zone is fixed and printed.
 *
 * Assembled from parts rather than taken whole: ICU puts a narrow no-break space before
 * "PM" in some versions and a plain one in others, and the text should not depend on which.
 */
export function formatEasternTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const parts = easternFormatter.formatToParts(date)
  const part = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((p) => p.type === type)?.value ?? ""
  return `${part("month")} ${part("day")}, ${part("hour")}:${part("minute")} ${part("dayPeriod")} ${part("timeZoneName")}`
}
