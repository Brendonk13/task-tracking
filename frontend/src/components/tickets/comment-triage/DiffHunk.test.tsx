import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { DiffHunk } from "@/components/tickets/comment-triage/DiffHunk"
import { renderWithProviders } from "@/test/render"

const HEADER = "@@ -1,12 +1,12 @@ class Loader:"
const CODE = Array.from({ length: 12 }, (_, index) => ` line ${index + 1}`)
const HUNK = [HEADER, ...CODE].join("\n")

function rows() {
  return within(screen.getByRole("group", { name: "Diff hunk" }))
    .getAllByText(/./)
    .map((row) => row.textContent?.trim())
}

describe("DiffHunk", () => {
  it("shows the header and the last lines, and the whole hunk a click away", async () => {
    const user = userEvent.setup()
    renderWithProviders(<DiffHunk hunk={HUNK} tailLines={4} />)

    expect(rows()).toEqual([HEADER, "line 9", "line 10", "line 11", "line 12"])
    const toggle = screen.getByRole("button", { name: "Show full hunk (12 lines)" })

    await user.click(toggle)
    expect(rows()).toHaveLength(13)
    expect(rows()[1]).toBe("line 1")

    await user.click(screen.getByRole("button", { name: "Show less" }))
    expect(rows()).toHaveLength(5)
  })

  it("shows a short hunk whole, with no toggle, and marks the line the comment is on", () => {
    renderWithProviders(<DiffHunk hunk={`${HEADER}\n-old\n+new\n`} />)

    expect(rows()).toEqual([HEADER, "-old", "+new"])
    expect(screen.queryByRole("button")).toBeNull()
    const group = screen.getByRole("group", { name: "Diff hunk" })
    expect(within(group).getByText("+new")).toHaveAttribute("data-anchor")
    expect(within(group).getByText("-old")).toHaveAttribute("data-kind", "remove")
  })
})
