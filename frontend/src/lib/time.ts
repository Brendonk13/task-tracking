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

/** The zone the work happens in, and the one schedules are read in on the backend. */
const EASTERN = "America/New_York"

const easternFormatter = new Intl.DateTimeFormat("en-US", {
  timeZone: EASTERN,
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
})

/** The Eastern calendar date of an instant as "2026-12-01", for comparing days. */
const easternDayFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: EASTERN,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
})

/**
 * The date and the time of day of `date` in Eastern time, e.g. "Nov 29" and "3:42 PM EST".
 *
 * Assembled from parts rather than taken whole: ICU puts a narrow no-break space before
 * "PM" in some versions and a plain one in others, and the text should not depend on which.
 */
function easternParts(date: Date): { day: string; time: string } {
  const parts = easternFormatter.formatToParts(date)
  const part = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((p) => p.type === type)?.value ?? ""
  return {
    day: `${part("month")} ${part("day")}`,
    time: `${part("hour")}:${part("minute")} ${part("dayPeriod")} ${part("timeZoneName")}`,
  }
}

/**
 * Formats an ISO timestamp as a time of day in US Eastern time with its zone, e.g.
 * "Nov 29, 3:42 PM EST" (or "EDT" in summer). The work these timestamps describe happens on
 * Eastern time whatever the browser's clock says, so the zone is fixed and printed.
 */
export function formatEasternTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const { day, time } = easternParts(date)
  return `${day}, ${time}`
}

/**
 * Like `formatEasternTime`, but the date is left out when the instant falls on the same
 * Eastern calendar day as `now` (default: the current clock): "5:00 PM EST" today,
 * "Dec 2, 9:00 AM EST" on any other day. Made for times a person scans as a list, such as a
 * schedule's next runs, where most fall today and repeating the date would only be noise.
 *
 * "Today" is Eastern's today, not the browser's: the times are printed in Eastern, so a bare
 * "9:00 AM EST" must mean nine on the Eastern date it is now.
 */
export function formatEasternTimeShort(iso: string, now: number = Date.now()): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const { day, time } = easternParts(date)
  return easternDayFormatter.format(date) === easternDayFormatter.format(now)
    ? time
    : `${day}, ${time}`
}
