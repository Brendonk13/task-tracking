import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useTicket, type TicketDetail } from "@/api/hooks/tickets"
import { TicketRequirements } from "@/components/tickets/TicketRequirements"
import {
  makeAutomationRun,
  makeRequirement,
  makeRequirementCheck,
  makeTicketDetail,
  statefulTicketDetail,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

// Requirements convention: a "Requirements" section with a "Check requirements" button at the
// top, then the requirements in two lists named by their headings, "Functional" and
// "Non-functional". Each row shows the requirement's text, a badge for its latest verdict
// ("Satisfied", "Partial", "Not satisfied", "Unknown", or "Not checked" when it has none),
// that check's evidence, and a meta line: "Checked <Eastern time>", "on <short sha>", the
// session's name and a button that copies its resume command. A "Check this requirement:
// <text>" button puts that one row to a session of its own. Older checks sit in a closed <details> ("N earlier
// checks"). A "Remove requirement: <text>" button takes one off; a form adds one.

const DIRECTORY = "/home/dev/worktrees/0_main"

// The section is given the ticket the page has, so it is rendered under the same query the
// page uses: a mutation or a poll that changes the ticket re-renders it, as on the page.
function Harness({ id }: { id: number }) {
  const { data } = useTicket(id)
  return data === undefined ? null : <TicketRequirements ticket={data} />
}

function renderRequirements(detail: TicketDetail) {
  const ticket = statefulTicketDetail(detail)
  server.use(...ticket.handlers)
  renderWithProviders(<Harness id={detail.id} />)
  return ticket
}

async function section() {
  return screen.findByRole("region", { name: "Requirements" })
}

function rowOf(text: string) {
  return screen.getByText(text).closest("li")!
}

describe("TicketRequirements", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("groups requirements under Functional and Non-functional, oldest first", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({ kind: "functional", text: "Imports only Todo issues" }),
          makeRequirement({ kind: "non_functional", text: "p95 stays under 200ms" }),
          makeRequirement({ kind: "functional", text: "Shows the Linear state" }),
        ],
      }),
    )

    const region = await section()
    const functional = within(region).getByRole("list", { name: "Functional" })
    const nonFunctional = within(region).getByRole("list", { name: "Non-functional" })
    expect(
      within(functional)
        .getAllByRole("listitem")
        .map((item) => item.querySelector("p")?.textContent),
    ).toEqual(["Imports only Todo issues", "Shows the Linear state"])
    expect(within(nonFunctional).getAllByRole("listitem")).toHaveLength(1)
    expect(nonFunctional).toHaveTextContent("p95 stays under 200ms")
    expect(functional).not.toHaveTextContent("p95")
  })

  it("says so when a group is empty, and when there are no requirements at all", async () => {
    renderRequirements(
      makeTicketDetail({ id: 7, requirements: [makeRequirement({ kind: "functional" })] }),
    )
    const region = await section()
    expect(within(region).queryByRole("list", { name: "Non-functional" })).toBeNull()
    expect(within(region).getByRole("heading", { name: "Non-functional" })).toBeVisible()
    expect(within(region).getByText("None.")).toBeVisible()
  })

  it("shows each verdict as its own badge, and Not checked for a requirement with no checks", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({ text: "A", checks: [makeRequirementCheck({ verdict: "satisfied" })] }),
          makeRequirement({ text: "B", checks: [makeRequirementCheck({ verdict: "partial" })] }),
          makeRequirement({ text: "C", checks: [makeRequirementCheck({ verdict: "not_satisfied" })] }),
          makeRequirement({ text: "D", checks: [makeRequirementCheck({ verdict: "unknown" })] }),
          makeRequirement({ text: "E", checks: [] }),
        ],
      }),
    )
    await section()

    const expected: [string, string, string][] = [
      ["A", "Satisfied", "default"],
      ["B", "Partial", "secondary"],
      ["C", "Not satisfied", "destructive"],
      ["D", "Unknown", "outline"],
      ["E", "Not checked", "outline"],
    ]
    for (const [text, label, variant] of expected) {
      const badge = within(rowOf(text)).getByText(label, { selector: "[data-slot='badge']" })
      expect(badge).toHaveAttribute("data-variant", variant)
    }
    // Unknown and Not checked share a variant; never checked is drawn dashed and faint.
    expect(within(rowOf("E")).getByText("Not checked").className).toMatch(/border-dashed/)
    expect(within(rowOf("D")).getByText("Unknown").className).not.toMatch(/border-dashed/)
    // A row never checked has no meta line.
    expect(rowOf("E").querySelector("[data-slot='check-meta']")).toBeNull()
  })

  it("shows the latest check's evidence with its line breaks, in Eastern time, at a short sha, with the session to resume", async () => {
    const user = userEvent.setup()
    const sha = "9a8b7c6d5e4f30211203f4e5d6c7b8a99a8b7c6d"
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({
            text: "Imports only Todo issues",
            checks: [
              makeRequirementCheck({
                verdict: "partial",
                evidence: "The cron filters on Todo.\nPOST /tickets/import does not.",
                commit_sha: sha,
                checked_at: "2026-11-29T20:42:00Z",
                session: { session_id: "sess-req-9", name: "calm-heron", directory: DIRECTORY },
              }),
            ],
          }),
        ],
      }),
    )
    await section()
    const row = rowOf("Imports only Todo issues")

    const evidence = within(row).getByText(/The cron filters on Todo\./)
    expect(evidence.textContent).toBe("The cron filters on Todo.\nPOST /tickets/import does not.")
    expect(evidence.className).toMatch(/whitespace-pre-wrap/)

    const meta = row.querySelector<HTMLElement>("[data-slot='check-meta']")!
    expect(meta).toHaveTextContent("Checked Nov 29, 3:42 PM EST")
    expect(within(meta).getByText("Nov 29, 3:42 PM EST")).toHaveAttribute(
      "datetime",
      "2026-11-29T20:42:00Z",
    )
    const commit = within(meta).getByText("9a8b7c6")
    expect(commit.tagName).toBe("CODE")
    expect(commit).toHaveAttribute("title", sha)
    expect(meta).not.toHaveTextContent(sha)
    expect(within(meta).getByText("calm-heron")).toBeVisible()

    // Only the copy icon is shown; the command itself is its title and what it copies.
    const command = `cd ${DIRECTORY} && claude --resume sess-req-9`
    expect(within(meta).queryByText(command)).toBeNull()
    await user.click(within(meta).getByRole("button", { name: "Resume session calm-heron" }))
    expect(await navigator.clipboard.readText()).toBe(command)
  })

  it("leaves out the commit when the checkout was not a git checkout, and the command when the session has no directory", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({
            text: "Imports only Todo issues",
            checks: [
              makeRequirementCheck({
                commit_sha: "",
                checked_at: "2026-07-04T13:05:00Z",
                session: { session_id: "sess-x", name: "lost-lark", directory: null },
              }),
            ],
          }),
        ],
      }),
    )
    await section()
    const meta = rowOf("Imports only Todo issues").querySelector<HTMLElement>(
      "[data-slot='check-meta']",
    )!
    expect(meta).toHaveTextContent("Checked Jul 4, 9:05 AM EDT")
    expect(meta.querySelector("code")).toBeNull()
    expect(meta).not.toHaveTextContent(/\bon\b/)
    expect(meta).toHaveTextContent("lost-lark")
    expect(within(meta).queryByRole("button", { name: /resume session/i })).toBeNull()
  })

  it("keeps earlier checks in a closed details, newest first after the current one", async () => {
    const user = userEvent.setup()
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({
            text: "Imports only Todo issues",
            checks: [
              makeRequirementCheck({ verdict: "satisfied", evidence: "Now it does." }),
              makeRequirementCheck({ verdict: "partial", evidence: "Half of it." }),
              makeRequirementCheck({ verdict: "not_satisfied", evidence: "Not at all." }),
            ],
          }),
          makeRequirement({ text: "Checked once", checks: [makeRequirementCheck()] }),
        ],
      }),
    )
    await section()
    const row = rowOf("Imports only Todo issues")

    // The current verdict is the newest check, outside the details.
    const details = row.querySelector("details")!
    expect(within(row).getAllByText("Satisfied")[0]!.closest("details")).toBeNull()
    expect(within(row).getByText("Now it does.").closest("details")).toBeNull()

    expect(details).not.toHaveAttribute("open")
    expect(within(details).getByText("2 earlier checks").tagName).toBe("SUMMARY")
    const earlier = within(details).getByRole("list", {
      name: "Earlier checks of Imports only Todo issues",
      hidden: true,
    })
    expect(
      within(earlier)
        .getAllByText(/^(Half of it\.|Not at all\.)$/)
        .map((element) => element.textContent),
    ).toEqual(["Half of it.", "Not at all."])
    expect(within(earlier).getByText("Partial")).toBeInTheDocument()
    expect(within(earlier).getByText("Not satisfied")).toBeInTheDocument()

    await user.click(within(details).getByText("2 earlier checks"))
    expect(details).toHaveAttribute("open")

    // A requirement checked once has no history to show.
    expect(rowOf("Checked once").querySelector("details")).toBeNull()
  })

  it('adds a requirement of the chosen kind with actor "human", into its group, and clears the box', async () => {
    const user = userEvent.setup()
    const ticket = renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [makeRequirement({ kind: "functional", text: "Imports only Todo issues" })],
      }),
    )
    const region = await section()

    await user.selectOptions(within(region).getByLabelText("Kind"), "Non-functional")
    const box = within(region).getByLabelText("New requirement")
    await user.type(box, "  p95 stays under 200ms  ")
    await user.click(within(region).getByRole("button", { name: "Add requirement" }))

    const nonFunctional = await within(region).findByRole("list", { name: "Non-functional" })
    expect(nonFunctional).toHaveTextContent("p95 stays under 200ms")
    expect(within(nonFunctional).getByText("Not checked")).toBeVisible()
    expect(ticket.requirementRequests).toEqual([
      { kind: "non_functional", text: "p95 stays under 200ms", actor_session_id: "human" },
    ])
    expect(box).toHaveValue("")
    expect(box).toHaveFocus()
    // An empty box adds nothing.
    expect(within(region).getByRole("button", { name: "Add requirement" })).toBeDisabled()
  })

  it("adds a functional requirement by default", async () => {
    const user = userEvent.setup()
    const ticket = renderRequirements(makeTicketDetail({ id: 7 }))
    const region = await section()
    expect(within(region).getByText("No requirements yet.")).toBeVisible()

    await user.type(within(region).getByLabelText("New requirement"), "Shows the Linear state{Enter}")

    const functional = await within(region).findByRole("list", { name: "Functional" })
    expect(functional).toHaveTextContent("Shows the Linear state")
    expect(ticket.requirementRequests).toEqual([
      { kind: "functional", text: "Shows the Linear state", actor_session_id: "human" },
    ])
  })

  it('removes a requirement with actor "human" in the query, by a button named for its text', async () => {
    const user = userEvent.setup()
    const keep = makeRequirement({ text: "Shows the Linear state" })
    const drop = makeRequirement({ text: "Imports only Todo issues" })
    const ticket = renderRequirements(makeTicketDetail({ id: 7, requirements: [keep, drop] }))
    const region = await section()

    await user.click(
      within(region).getByRole("button", { name: "Remove requirement: Imports only Todo issues" }),
    )

    await waitFor(() =>
      expect(within(region).queryByText("Imports only Todo issues")).toBeNull(),
    )
    expect(within(region).getByText("Shows the Linear state")).toBeVisible()
    expect(ticket.requirementRemovals).toEqual([{ requirementId: drop.id, actor: "human" }])
  })

  it("cannot check a ticket with no requirements", async () => {
    renderRequirements(makeTicketDetail({ id: 7 }))
    const region = await section()
    expect(within(region).getByRole("button", { name: "Check requirements" })).toBeDisabled()
  })

  it("checks the requirements: reads Running and polls until the verdicts arrive", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const requirement = makeRequirement({ text: "Imports only Todo issues" })
    const ticket = renderRequirements(makeTicketDetail({ id: 7, requirements: [requirement] }))
    const region = await section()
    const button = within(region).getByRole("button", { name: "Check requirements" })
    expect(button).toBeEnabled()

    await user.click(button)

    await waitFor(() => expect(button).toBeDisabled())
    expect(button).toHaveTextContent("Running…")
    expect(region).toHaveTextContent(/started/i)
    expect(ticket.checkRunRequests).toEqual(["requirements"])

    // The worker starts its session; the next poll shows the command that opens it.
    ticket.startCheckSession("requirements", {
      session_id: "sess-req-1",
      name: "brave-otter",
      directory: DIRECTORY,
    })
    await act(() => vi.advanceTimersByTimeAsync(5000))
    const runSessions = await within(region).findByRole("list", { name: "Run sessions" })
    expect(runSessions).toHaveTextContent(`cd ${DIRECTORY} && claude --resume sess-req-1`)

    ticket.finishCheck(
      "requirements",
      { summary: "1 requirement checked" },
      {
        requirements: [
          {
            ...requirement,
            checks: [makeRequirementCheck({ verdict: "not_satisfied", evidence: "No filter." })],
          },
        ],
      },
    )
    await act(() => vi.advanceTimersByTimeAsync(5000))

    await waitFor(() => expect(region).toHaveTextContent(/last run .* · 1 requirement checked/i))
    expect(button).toBeEnabled()
    expect(button).toHaveTextContent("Check requirements")
    expect(within(rowOf("Imports only Todo issues")).getByText("Not satisfied")).toBeVisible()
    expect(within(region).getByText("No filter.")).toBeVisible()
  })

  it("shows what went wrong in a run that finished, and why a run failed", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [makeRequirement()],
        check_runs: {
          requirements: makeAutomationRun({
            status: "failed",
            finished_at: "2026-09-13T12:05:00Z",
            error: "Worker process 4243 is gone; the run was abandoned.",
          }),
          questions: null,
        },
      }),
    )
    const region = await section()
    expect(region).toHaveTextContent(/last run failed/i)
    expect(within(region).getByRole("alert")).toHaveTextContent(
      "Worker process 4243 is gone; the run was abandoned.",
    )
    expect(within(region).getByRole("button", { name: "Check requirements" })).toBeEnabled()
  })

  it("lists a finished run's problems beside the button", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [makeRequirement()],
        check_runs: {
          requirements: makeAutomationRun({
            status: "finished",
            finished_at: "2026-09-13T12:05:00Z",
            problems: ["The session gave no verdict on requirement 4."],
          }),
          questions: null,
        },
      }),
    )
    const region = await section()
    expect(within(region).getByRole("alert")).toHaveTextContent(
      "The session gave no verdict on requirement 4.",
    )
  })

  it("shows the backend's sentence when the list was emptied elsewhere before the press", async () => {
    const user = userEvent.setup()
    const requirement = makeRequirement({ text: "Imports only Todo issues" })
    const ticket = renderRequirements(makeTicketDetail({ id: 7, requirements: [requirement] }))
    const region = await section()

    // Another session takes the last requirement off; this page has not reread the ticket.
    await fetch(
      `${window.location.origin}/api/tickets/7/requirements/${requirement.id}?actor_session_id=sess-1`,
      { method: "DELETE" },
    )
    await user.click(within(region).getByRole("button", { name: "Check requirements" }))

    expect(await within(region).findByRole("alert")).toHaveTextContent(
      "This ticket has no requirements to check.",
    )
    expect(ticket.checkRunRequests).toEqual(["requirements"])
    expect(ticket.current().check_runs.requirements).toBeNull()
  })

  it("checks one requirement on its own: the row reads running while the others stay free", async () => {
    const user = userEvent.setup()
    const sso = makeRequirement({ text: "Users can sign in with SSO" })
    const audit = makeRequirement({ text: "Every sign-in is audited" })
    const ticket = renderRequirements(makeTicketDetail({ id: 7, requirements: [sso, audit] }))
    const region = await section()
    const button = within(region).getByRole("button", {
      name: "Check this requirement: Every sign-in is audited",
    })

    await user.click(button)

    await waitFor(() => expect(button).toBeDisabled())
    expect(ticket.itemRunRequests).toEqual([{ check: "requirements", itemId: audit.id }])
    expect(rowOf("Every sign-in is audited")).toHaveTextContent(/Running, started/)
    expect(rowOf("Users can sign in with SSO")).not.toHaveTextContent(/Running/)
    expect(
      within(region).getByRole("button", { name: "Check this requirement: Users can sign in with SSO" }),
    ).toBeEnabled()
    expect(within(region).getByRole("button", { name: "Check requirements" })).toBeEnabled()
  })

  it("shows a one-requirement run's problem on its row", async () => {
    renderRequirements(
      makeTicketDetail({
        id: 7,
        requirements: [
          makeRequirement({
            text: "Users can sign in with SSO",
            last_run: makeAutomationRun({
              status: "finished",
              finished_at: "2026-09-13T12:05:00Z",
              problems: ["Requirements check for CON-7: 1 of 1 requirements got no verdict."],
            }),
          }),
        ],
      }),
    )
    await section()
    expect(within(rowOf("Users can sign in with SSO")).getByRole("alert")).toHaveTextContent(
      "1 of 1 requirements got no verdict.",
    )
  })
})
