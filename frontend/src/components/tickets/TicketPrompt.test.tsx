import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useTicket, type TicketDetail } from "@/api/hooks/tickets"
import { TicketPrompt } from "@/components/tickets/TicketPrompt"
import { makePromptRun, makeTicketDetail, statefulTicketDetail } from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

// Custom prompt convention: a "Custom prompt" section with a textarea labelled "Prompt" and a
// "Start session" button, off while the box is blank or a start is in flight. Submitting POSTs
// `{ prompt }` to /api/tickets/{id}/prompts; on success the box is cleared, on a 400 the backend's
// `detail` is shown as an alert and the draft is kept. Below, a list named "Custom prompt runs",
// newest first: each shows the prompt (a long one cut short, the whole of it in a <details>), how
// the run went, the resume command of each session, and each session's last message in a closed
// <details> whose summary reads "Answer from <session name>".

const DIRECTORY = "/home/dev/worktrees/3_lint"

function Harness({ id }: { id: number }) {
  const { data } = useTicket(id)
  return data === undefined ? null : <TicketPrompt ticket={data} />
}

function renderPrompt(detail: TicketDetail, refusePrompt?: (prompt: string) => string | undefined) {
  const ticket = statefulTicketDetail(detail, { refusePrompt })
  server.use(...ticket.handlers)
  renderWithProviders(<Harness id={detail.id} />)
  return ticket
}

async function section() {
  return screen.findByRole("region", { name: "Custom prompt" })
}

describe("TicketPrompt", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("starts a session with what was typed, clears the box, and lists the run first", async () => {
    const user = userEvent.setup()
    const ticket = renderPrompt(
      makeTicketDetail({
        id: 7,
        working_directory: DIRECTORY,
        prompt_runs: [makePromptRun({ prompt: "An older prompt", status: "finished", finished_at: "2026-09-13T12:05:00Z" })],
      }),
    )
    const region = await section()
    const box = within(region).getByRole("textbox", { name: "Prompt" })
    const button = within(region).getByRole("button", { name: "Start session" })
    expect(button).toBeDisabled()

    await user.type(box, "   ")
    expect(button).toBeDisabled()
    await user.clear(box)
    await user.type(box, "Fix the lint and push.")
    await user.click(button)

    await waitFor(() => expect(box).toHaveValue(""))
    expect(ticket.promptRequests).toEqual([{ prompt: "Fix the lint and push." }])
    const runs = within(within(region).getByRole("list", { name: "Custom prompt runs" })).getAllByRole(
      "listitem",
    )
    expect(runs[0]).toHaveTextContent("Fix the lint and push.")
    expect(runs[0]).toHaveTextContent(/started/i)
    expect(runs[1]).toHaveTextContent("An older prompt")
  })

  it("shows the backend's reason for refusing and keeps the draft", async () => {
    const user = userEvent.setup()
    const reason =
      "Set this ticket's working directory first: a custom prompt runs with write access in it."
    const ticket = renderPrompt(makeTicketDetail({ id: 7 }), () => reason)
    const region = await section()
    const box = within(region).getByRole("textbox", { name: "Prompt" })

    await user.type(box, "Open a PR.")
    await user.click(within(region).getByRole("button", { name: "Start session" }))

    expect(await within(region).findByRole("alert")).toHaveTextContent(reason)
    expect(box).toHaveValue("Open a PR.")
    expect(ticket.promptRequests).toEqual([{ prompt: "Open a PR." }])
    expect(within(region).queryByRole("list", { name: "Custom prompt runs" })).toBeNull()
  })

  it("shows each run's prompt, session and the answer folded away until opened", async () => {
    const user = userEvent.setup()
    const session = {
      session_id: "sess-prompt-1",
      name: "quiet-fox",
      directory: DIRECTORY,
      last_message: "Opened PR #12 with the lint fix.",
    }
    renderPrompt(
      makeTicketDetail({
        id: 7,
        prompt_runs: [
          makePromptRun({
            prompt: "Fix the lint and push.",
            status: "finished",
            finished_at: "2026-09-13T12:05:00Z",
            summary: "1 session",
            sessions: [session],
          }),
        ],
      }),
    )
    const region = await section()
    const [run] = within(within(region).getByRole("list", { name: "Custom prompt runs" })).getAllByRole(
      "listitem",
    )

    expect(run).toHaveTextContent("Fix the lint and push.")
    expect(run).toHaveTextContent(/last run .* · 1 session/i)
    expect(within(run!).getByText(`cd ${DIRECTORY} && claude --resume sess-prompt-1`)).toBeVisible()
    const answer = within(run!).getByText("Opened PR #12 with the lint fix.")
    expect(answer).not.toBeVisible()

    await user.click(within(run!).getByText("Answer from quiet-fox", { selector: "summary" }))
    expect(answer).toBeVisible()
  })

  it("cuts a long prompt short and keeps the whole of it a click away", async () => {
    const user = userEvent.setup()
    const long = `Investigate ${"the flaky dispatcher test ".repeat(10)}and fix it.`
    renderPrompt(makeTicketDetail({ id: 7, prompt_runs: [makePromptRun({ prompt: long })] }))
    const region = await section()

    const summary = within(region).getByText(/^Investigate .*…$/, { selector: "summary" })
    expect(summary).toHaveAttribute("title", long)
    const full = within(region).getByText(long, { selector: "p" })
    expect(full).not.toBeVisible()
    await user.click(summary)
    expect(full).toBeVisible()
  })

  it("shows a run's problem instead of the dead session's last words", async () => {
    renderPrompt(
      makeTicketDetail({
        id: 7,
        prompt_runs: [
          makePromptRun({
            status: "finished",
            finished_at: "2026-09-13T12:05:00Z",
            problems: ["Custom prompt for #7 (Lint) failed: exited 1: credit balance too low"],
            sessions: [
              {
                session_id: "sess-prompt-2",
                name: "calm-heron",
                directory: DIRECTORY,
                last_message: "credit balance too low",
              },
            ],
          }),
        ],
      }),
    )
    const region = await section()

    expect(within(region).getByRole("alert")).toHaveTextContent("credit balance too low")
    expect(within(region).queryByText(/^Answer from/)).toBeNull()
  })

  it("polls while a prompt runs and shows the answer once it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const ticket = renderPrompt(makeTicketDetail({ id: 7, working_directory: DIRECTORY }))
    const region = await section()

    await user.type(within(region).getByRole("textbox", { name: "Prompt" }), "Fix it.")
    await user.click(within(region).getByRole("button", { name: "Start session" }))
    await waitFor(() => expect(region).toHaveTextContent(/started/i))

    ticket.finishNewestPrompt({
      summary: "1 session",
      sessions: [
        { session_id: "sess-3", name: "bold-otter", directory: DIRECTORY, last_message: "Fixed." },
      ],
    })
    await act(() => vi.advanceTimersByTimeAsync(5000))

    await waitFor(() => expect(region).toHaveTextContent(/last run .* · 1 session/i))
    expect(within(region).getByText("Answer from bold-otter", { selector: "summary" })).toBeVisible()
  })
})
