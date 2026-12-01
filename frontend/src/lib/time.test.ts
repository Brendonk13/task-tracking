import { describe, expect, it } from "vitest"
import { formatEasternTime } from "@/lib/time"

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
