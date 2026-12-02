import { describe, expect, it } from "vitest"
import { formatEasternTime, formatEasternTimeShort } from "@/lib/time"

// Fixed instants, given in UTC, so the expectations hold whatever zone the test machine is in.
describe("formatEasternTime", () => {
  it("reads a winter instant in EST, five hours behind UTC", () => {
    expect(formatEasternTime("2026-11-29T20:42:00Z")).toBe("Nov 29, 3:42 PM EST")
  })

  it("reads a summer instant in EDT, four hours behind UTC", () => {
    expect(formatEasternTime("2026-07-04T13:05:00Z")).toBe("Jul 4, 9:05 AM EDT")
  })

  it("puts an instant just after midnight UTC on the previous Eastern day", () => {
    expect(formatEasternTime("2026-01-01T03:30:00Z")).toBe("Dec 31, 10:30 PM EST")
  })

  it("hands back a timestamp it cannot read as it was given", () => {
    expect(formatEasternTime("not a date")).toBe("not a date")
  })
})

// `now` is passed in, like the instants, so "today" is fixed whatever day the test runs on.
describe("formatEasternTimeShort", () => {
  const NOW = Date.parse("2026-12-01T15:00:00Z") // Dec 1, 10:00 AM EST

  it("gives only the time of day for an instant later on the same Eastern day", () => {
    expect(formatEasternTimeShort("2026-12-01T22:00:00Z", NOW)).toBe("5:00 PM EST")
  })

  it("gives the date too for an instant on another Eastern day", () => {
    expect(formatEasternTimeShort("2026-12-02T14:00:00Z", NOW)).toBe("Dec 2, 9:00 AM EST")
  })

  it("reads the day in Eastern, not UTC: past midnight UTC is still today in New York", () => {
    // 03:30 UTC on Dec 2 is 10:30 PM on Dec 1 in New York.
    expect(formatEasternTimeShort("2026-12-02T03:30:00Z", NOW)).toBe("10:30 PM EST")
    // ...and 04:59 UTC on Dec 1 is still Nov 30 there, so it is not today.
    expect(formatEasternTimeShort("2026-12-01T04:59:00Z", NOW)).toBe("Nov 30, 11:59 PM EST")
  })

  it("reads a summer instant in EDT, on its own day and on another", () => {
    const summerNow = Date.parse("2026-07-04T12:00:00Z") // Jul 4, 8:00 AM EDT
    expect(formatEasternTimeShort("2026-07-04T21:00:00Z", summerNow)).toBe("5:00 PM EDT")
    expect(formatEasternTimeShort("2026-07-05T13:05:00Z", summerNow)).toBe("Jul 5, 9:05 AM EDT")
  })

  it("hands back a timestamp it cannot read as it was given", () => {
    expect(formatEasternTimeShort("not a date", NOW)).toBe("not a date")
  })
})
