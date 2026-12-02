import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useTicket, type TicketDetail } from "@/api/hooks/tickets"
import { TicketQuestions } from "@/components/tickets/TicketQuestions"
import {
  makeAutomationRun,
  makeQuestion,
  makeQuestionAnswer,
  makeTicketDetail,
  statefulTicketDetail,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

// Questions convention: a "Questions" section with an "Ask questions" button at the top, then
// a list labelled "Questions", oldest first. Each row shows the question, its latest answer (or
// "Not asked yet."), and a meta line that stays in view: "Asked <Eastern time>", "on <short
// sha>", the session's name and a button copying its resume command, on every answer. Each answer
// sits in a closed <details> whose summary reads "Answer"; older answers sit in a closed
// <details> inside it ("N earlier answers"). An "Ask this question: <text>" button asks that one
// alone; a "Remove question: <text>" button takes one off; a form adds one.

const DIRECTORY = "/home/dev/worktrees/1_lint"

// Rendered under the same query the page uses, so a mutation or a poll re-renders it.
function Harness({ id }: { id: number }) {
  const { data } = useTicket(id)
  return data === undefined ? null : <TicketQuestions ticket={data} />
}

function renderQuestions(detail: TicketDetail) {
  const ticket = statefulTicketDetail(detail)
  server.use(...ticket.handlers)
  renderWithProviders(<Harness id={detail.id} />)
  return ticket
}

async function section() {
  return screen.findByRole("region", { name: "Questions" })
}

function rowOf(text: string) {
  return screen.getByText(text).closest("li")!
}

/** Opens the row's answer, which is closed by default. */
async function openAnswer(user: ReturnType<typeof userEvent.setup>, row: HTMLElement) {
  await user.click(within(row).getByText(/^Answer/, { selector: "summary" }))
}

describe("TicketQuestions", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("lists the questions oldest first, each answered or not asked yet", async () => {
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Which endpoint writes the timeline entry?",
            answers: [makeQuestionAnswer({ answer: "add_requirement does." })],
          }),
          makeQuestion({ text: "Is the cron idempotent?" }),
        ],
      }),
    )
    const region = await section()
    const list = within(region).getByRole("list", { name: "Questions" })
    const rows = within(list).getAllByRole("listitem")
    expect(rows.map((row) => row.querySelector("p")?.textContent)).toEqual([
      "Which endpoint writes the timeline entry?",
      "Is the cron idempotent?",
    ])
    expect(rows[0]).toHaveTextContent("add_requirement does.")
    expect(rows[1]).toHaveTextContent("Not asked yet.")
    expect(rows[1]!.querySelector("[data-slot='check-meta']")).toBeNull()
  })

  it("shows the answer with its line breaks, asked at an Eastern time, at a short sha, with the session to resume", async () => {
    const user = userEvent.setup()
    const sha = "1234567890abcdef1234567890abcdef12345678"
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Is the cron idempotent?",
            answers: [
              makeQuestionAnswer({
                answer: "Yes.\nIt joins a run already going.",
                commit_sha: sha,
                asked_at: "2026-07-04T13:05:00Z",
                session: { session_id: "sess-ask-7", name: "quiet-fox", directory: DIRECTORY },
              }),
            ],
          }),
        ],
      }),
    )
    await section()
    const row = rowOf("Is the cron idempotent?")
    await openAnswer(user, row)

    const answer = within(row).getByText(/It joins a run already going\./)
    expect(answer.textContent).toBe("Yes.\nIt joins a run already going.")
    expect(answer.className).toMatch(/whitespace-pre-wrap/)

    const meta = row.querySelector<HTMLElement>("[data-slot='check-meta']")!
    expect(meta).toHaveTextContent("Asked Jul 4, 9:05 AM EDT")
    const commit = within(meta).getByText("1234567")
    expect(commit.tagName).toBe("CODE")
    expect(commit).toHaveAttribute("title", sha)
    expect(within(meta).getByText("quiet-fox")).toBeVisible()

    const command = `cd ${DIRECTORY} && claude --resume sess-ask-7`
    expect(within(meta).queryByText(command)).toBeNull()
    await user.click(within(meta).getByRole("button", { name: "Resume session quiet-fox" }))
    expect(await navigator.clipboard.readText()).toBe(command)
  })

  it("leaves out the commit and the command when there is neither, and still says when it was asked", async () => {
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Is the cron idempotent?",
            answers: [
              makeQuestionAnswer({
                commit_sha: "",
                asked_at: "2026-11-29T20:42:00Z",
                session: null,
              }),
            ],
          }),
        ],
      }),
    )
    await section()
    const meta = rowOf("Is the cron idempotent?").querySelector<HTMLElement>(
      "[data-slot='check-meta']",
    )!
    expect(meta).toHaveTextContent(/^Asked Nov 29, 3:42 PM EST$/)
    expect(meta.querySelector("code")).toBeNull()
  })

  it("keeps each answer closed until its summary is clicked", async () => {
    const user = userEvent.setup()
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Is the cron idempotent?",
            answers: [makeQuestionAnswer({ answer: "Yes, it joins the run." })],
          }),
        ],
      }),
    )
    await section()
    const row = rowOf("Is the cron idempotent?")
    const details = row.querySelector("details")!
    expect(details).not.toHaveAttribute("open")
    expect(within(row).getByText("Yes, it joins the run.")).not.toBeVisible()

    await openAnswer(user, row)
    expect(details).toHaveAttribute("open")
    expect(within(row).getByText("Yes, it joins the run.")).toBeVisible()
  })

  it("keeps earlier answers in a closed details inside the answer", async () => {
    const user = userEvent.setup()
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Is the cron idempotent?",
            answers: [
              makeQuestionAnswer({ answer: "Yes, now." }),
              makeQuestionAnswer({ answer: "No, it ran twice.", asked_at: "2026-11-20T15:00:00Z" }),
            ],
          }),
        ],
      }),
    )
    await section()
    const row = rowOf("Is the cron idempotent?")
    expect(within(row).getByText(/^Answer/, { selector: "summary" })).toHaveTextContent(
      "Answer · 1 earlier",
    )
    await openAnswer(user, row)
    expect(within(row).getByText("Yes, now.")).toBeVisible()

    const earlier = within(row).getByText("1 earlier answer").closest("details")!
    expect(earlier).not.toHaveAttribute("open")
    expect(within(earlier).getByText("No, it ran twice.")).not.toBeVisible()
    expect(within(earlier).queryByText("Yes, now.")).toBeNull()
    expect(earlier).toHaveTextContent("Asked Nov 20, 10:00 AM EST")
  })

  it("shows when, at which commit and a resume button on every answer without opening it", async () => {
    const session = { session_id: "sess-ask-7", name: "quiet-fox", directory: DIRECTORY }
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [
          makeQuestion({
            text: "Is the cron idempotent?",
            answers: [makeQuestionAnswer({ session, asked_at: "2026-11-29T20:42:00Z" })],
          }),
          makeQuestion({
            text: "Which endpoint writes the timeline entry?",
            answers: [makeQuestionAnswer({ session })],
          }),
        ],
        check_runs: {
          requirements: null,
          questions: makeAutomationRun({
            status: "finished",
            finished_at: "2026-09-13T12:05:00Z",
            sessions: [session],
          }),
        },
      }),
    )
    await section()
    for (const text of ["Is the cron idempotent?", "Which endpoint writes the timeline entry?"]) {
      const meta = rowOf(text).querySelector<HTMLElement>("[data-slot='check-meta']")!
      expect(meta).toBeVisible()
      expect(meta).toHaveTextContent(/^Asked .*on 0f1e2d3/)
      expect(within(meta).getByRole("button", { name: "Resume session quiet-fox" })).toBeVisible()
    }
    expect(rowOf("Is the cron idempotent?")).toHaveTextContent("Asked Nov 29, 3:42 PM EST")
  })

  it("asks one question on its own: the row reads running while the others stay free", async () => {
    const user = userEvent.setup()
    const idempotent = makeQuestion({ text: "Is the cron idempotent?" })
    const endpoint = makeQuestion({ text: "Which endpoint writes the timeline entry?" })
    const ticket = renderQuestions(makeTicketDetail({ id: 7, questions: [idempotent, endpoint] }))
    const region = await section()
    const button = within(region).getByRole("button", {
      name: "Ask this question: Is the cron idempotent?",
    })

    await user.click(button)

    await waitFor(() => expect(button).toBeDisabled())
    expect(ticket.itemRunRequests).toEqual([{ check: "questions", itemId: idempotent.id }])
    const row = rowOf("Is the cron idempotent?")
    expect(row).toHaveTextContent(/Running, started/)
    expect(row).not.toHaveTextContent("Not asked yet.")
    expect(rowOf("Which endpoint writes the timeline entry?")).toHaveTextContent("Not asked yet.")
    expect(
      within(region).getByRole("button", {
        name: "Ask this question: Which endpoint writes the timeline entry?",
      }),
    ).toBeEnabled()
    expect(within(region).getByRole("button", { name: "Ask questions" })).toBeEnabled()
  })

  it('adds a question with actor "human" and clears the box', async () => {
    const user = userEvent.setup()
    const ticket = renderQuestions(makeTicketDetail({ id: 7 }))
    const region = await section()
    expect(within(region).getByText("No questions yet.")).toBeVisible()

    const box = within(region).getByLabelText("New question")
    await user.type(box, " Is the cron idempotent? ")
    await user.click(within(region).getByRole("button", { name: "Add question" }))

    const list = await within(region).findByRole("list", { name: "Questions" })
    expect(within(list).getByText("Is the cron idempotent?")).toBeVisible()
    expect(within(list).getByText("Not asked yet.")).toBeVisible()
    expect(ticket.questionRequests).toEqual([
      { text: "Is the cron idempotent?", actor_session_id: "human" },
    ])
    expect(box).toHaveValue("")
  })

  it('removes a question with actor "human" in the query', async () => {
    const user = userEvent.setup()
    const keep = makeQuestion({ text: "Which endpoint writes the timeline entry?" })
    const drop = makeQuestion({ text: "Is the cron idempotent?" })
    const ticket = renderQuestions(makeTicketDetail({ id: 7, questions: [keep, drop] }))
    const region = await section()

    await user.click(
      within(region).getByRole("button", { name: "Remove question: Is the cron idempotent?" }),
    )

    await waitFor(() => expect(within(region).queryByText("Is the cron idempotent?")).toBeNull())
    expect(within(region).getByText("Which endpoint writes the timeline entry?")).toBeVisible()
    expect(ticket.questionRemovals).toEqual([{ questionId: drop.id, actor: "human" }])
  })

  it("cannot ask when there are no questions", async () => {
    renderQuestions(makeTicketDetail({ id: 7 }))
    const region = await section()
    expect(within(region).getByRole("button", { name: "Ask questions" })).toBeDisabled()
  })

  it("asks the questions: reads Running, polls, and shows the answers when done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const question = makeQuestion({ text: "Is the cron idempotent?" })
    const ticket = renderQuestions(makeTicketDetail({ id: 7, questions: [question] }))
    const region = await section()
    const button = within(region).getByRole("button", { name: "Ask questions" })

    await user.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    expect(button).toHaveTextContent("Running…")
    expect(ticket.checkRunRequests).toEqual(["questions"])
    const started = ticket.current().check_runs.questions
    expect(started?.status).toBe("running")

    ticket.finishCheck(
      "questions",
      { summary: "1 question answered" },
      {
        questions: [
          { ...question, answers: [makeQuestionAnswer({ answer: "Yes, it joins the run." })] },
        ],
      },
    )
    await act(() => vi.advanceTimersByTimeAsync(5000))

    await waitFor(() => expect(region).toHaveTextContent(/last run .* · 1 question answered/i))
    expect(button).toBeEnabled()
    expect(button).toHaveTextContent("Ask questions")
    await openAnswer(user, rowOf("Is the cron idempotent?"))
    expect(within(region).getByText("Yes, it joins the run.")).toBeVisible()
  })

  it("lists a finished run's problems beside the button", async () => {
    renderQuestions(
      makeTicketDetail({
        id: 7,
        questions: [makeQuestion()],
        check_runs: {
          requirements: null,
          questions: makeAutomationRun({
            status: "finished",
            finished_at: "2026-09-13T12:05:00Z",
            problems: ["The session gave no answer to question 3."],
          }),
        },
      }),
    )
    const region = await section()
    expect(within(region).getByRole("alert")).toHaveTextContent(
      "The session gave no answer to question 3.",
    )
  })

  it("shows the backend's sentence when the list was emptied elsewhere before the press", async () => {
    const user = userEvent.setup()
    const question = makeQuestion({ text: "Is the cron idempotent?" })
    const ticket = renderQuestions(makeTicketDetail({ id: 7, questions: [question] }))
    const region = await section()

    await fetch(
      `${window.location.origin}/api/tickets/7/questions/${question.id}?actor_session_id=sess-1`,
      { method: "DELETE" },
    )
    await user.click(within(region).getByRole("button", { name: "Ask questions" }))

    expect(await within(region).findByRole("alert")).toHaveTextContent(
      "This ticket has no questions to ask.",
    )
    expect(ticket.checkRunRequests).toEqual(["questions"])
  })
})
