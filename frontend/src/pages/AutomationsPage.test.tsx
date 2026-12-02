import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { alertsListQueryKey, alertsSummaryQueryKey } from "@/api/hooks/alerts"
import { AutomationsPage } from "@/pages/AutomationsPage"
import {
  makeCronRun,
  makeGlobalAutomation,
  recordRequests,
  statefulGlobalAutomations,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

const LABEL = "Rebase open PRs onto main"

function renderPage(...args: Parameters<typeof statefulGlobalAutomations>) {
  const automations = statefulGlobalAutomations(...args)
  server.use(...automations.handlers)
  const { queryClient } = renderWithProviders(<AutomationsPage />, { route: "/automations" })
  return { automations, queryClient }
}

/** The card for the rebase automation, once the list has loaded. */
async function card() {
  return screen.findByRole("article", { name: LABEL })
}

describe("AutomationsPage", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("renders each automation as a card: what it does, its switch, cron, next runs and last run", async () => {
    renderPage([makeGlobalAutomation()])
    const rebase = await card()

    expect(screen.getByRole("heading", { level: 1, name: "Automations" })).toBeVisible()
    expect(within(rebase).getByRole("heading", { name: LABEL })).toBeVisible()
    expect(rebase).toHaveTextContent(/rebases it onto the newest main/)
    expect(rebase).toHaveTextContent(/every repo in GITHUB_REPOS/)
    expect(rebase).toHaveTextContent(/Draft pull requests and pull requests not based on main are skipped/)
    expect(rebase).toHaveTextContent(/missed while the machine was asleep is skipped until the next night/)

    expect(within(rebase).getByRole("switch", { name: `Enable ${LABEL}` })).toBeChecked()
    expect(within(rebase).getByRole("textbox", { name: /cron schedule for/i })).toHaveValue("0 3 * * *")

    // 08:00 UTC in December is 3am Eastern standard time.
    const nextRuns = within(rebase).getByRole("list", { name: `Next runs of ${LABEL}` })
    const items = within(nextRuns).getAllByRole("listitem")
    expect(items).toHaveLength(3)
    for (const item of items) expect(item).toHaveTextContent(/3:00 AM EST/)

    expect(within(rebase).getByText("Never run")).toBeVisible()
    expect(within(rebase).getByRole("button", { name: `Run ${LABEL} now` })).toHaveTextContent("Run now")
  })

  it("shows how the last run went, and the error of one that failed", async () => {
    renderPage([
      makeGlobalAutomation({
        last_run: makeCronRun({
          kind: "rebase_prs",
          status: "failed",
          summary: "2 rebased, 1 failed",
          error: "GITHUB_REPOS is not set",
          finished_at: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
        }),
      }),
    ])
    const rebase = await card()

    expect(rebase).toHaveTextContent(/Last run failed 2 hours ago · 2 rebased, 1 failed/)
    expect(within(rebase).getByRole("alert")).toHaveTextContent("GITHUB_REPOS is not set")
    expect(within(rebase).queryByText("Never run")).toBeNull()
  })

  it("the switch sends PATCH {enabled} and the card shows it off", async () => {
    const user = userEvent.setup()
    const { automations } = renderPage([makeGlobalAutomation()])
    const rebase = await card()
    const toggle = within(rebase).getByRole("switch", { name: `Enable ${LABEL}` })

    await user.click(toggle)

    await waitFor(() => expect(toggle).not.toBeChecked())
    expect(automations.patchRequests).toEqual([{ automation: "rebase_prs", body: { enabled: false } }])
    expect(rebase).toHaveTextContent("Off — nothing is scheduled.")
    expect(within(rebase).queryByRole("list", { name: `Next runs of ${LABEL}` })).toBeNull()
  })

  it("saves a new cron expression with PATCH {cron}", async () => {
    const user = userEvent.setup()
    const { automations } = renderPage([makeGlobalAutomation()], {
      nextRuns: () => ["2026-12-02T09:00:00Z"],
    })
    const rebase = await card()
    const field = within(rebase).getByRole("textbox", { name: /cron schedule for/i })
    const save = within(rebase).getByRole("button", { name: `Save cron schedule for ${LABEL}` })
    expect(save).toBeDisabled()

    await user.clear(field)
    await user.type(field, "0 4 * * *")
    await user.click(save)

    await waitFor(() => expect(save).toBeDisabled())
    expect(automations.patchRequests).toEqual([{ automation: "rebase_prs", body: { cron: "0 4 * * *" } }])
    expect(field).toHaveValue("0 4 * * *")
    const nextRuns = within(rebase).getByRole("list", { name: `Next runs of ${LABEL}` })
    await waitFor(() => expect(nextRuns).toHaveTextContent(/4:00 AM EST/))
  })

  it("shows the server's reason when a cron expression is refused with 422, and keeps the text", async () => {
    const user = userEvent.setup()
    renderPage([makeGlobalAutomation()], {
      answerCron: () => ({ refuse: "bad minute" }),
    })
    const rebase = await card()
    const field = within(rebase).getByRole("textbox", { name: /cron schedule for/i })

    await user.clear(field)
    await user.type(field, "99 3 * * *{Enter}")

    const alert = await within(rebase).findByRole("alert")
    expect(alert).toHaveTextContent("bad minute")
    expect(alert).not.toHaveTextContent("Value error")
    expect(field).toHaveValue("99 3 * * *")
    expect(field).toHaveAttribute("aria-invalid", "true")
    // The switch was not what failed.
    expect(rebase).not.toHaveTextContent(/Could not turn/)
  })

  it("Run now works while switched off, reads Running… and polls until the run ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const { automations, queryClient } = renderPage([makeGlobalAutomation({ enabled: false, next_runs: [] })])
    const invalidate = vi.spyOn(queryClient, "invalidateQueries")
    const rebase = await card()
    const button = within(rebase).getByRole("button", { name: `Run ${LABEL} now` })
    expect(button).toBeEnabled()

    await user.click(button)

    await waitFor(() => expect(button).toHaveTextContent("Running…"))
    expect(button).toBeDisabled()
    expect(rebase).toHaveTextContent(/Started/)
    expect(automations.runRequests).toEqual(["rebase_prs"])

    automations.finishRun("rebase_prs", { summary: "3 pull requests rebased" })
    await act(() => vi.advanceTimersByTimeAsync(5000))

    await waitFor(() => expect(button).toHaveTextContent("Run now"))
    expect(button).toBeEnabled()
    expect(rebase).toHaveTextContent(/Last run finished .* · 3 pull requests rebased/)
    // A failed rebase raises an alert, so the alerts are re-read once the run ends.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: alertsSummaryQueryKey })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: alertsListQueryKey })

    // Nothing is running any more, so the polling has stopped.
    const requests = recordRequests()
    await act(() => vi.advanceTimersByTimeAsync(15000))
    expect(requests.filter((path) => path === "/api/automations")).toEqual([])
  })
})
