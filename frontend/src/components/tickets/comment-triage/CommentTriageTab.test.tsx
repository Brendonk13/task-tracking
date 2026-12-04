import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import type { components } from "@/api/schema.d.ts"
import { CommentTriageTab } from "@/components/tickets/comment-triage/CommentTriageTab"
import {
  makeCommentFix,
  makeCommentTriage,
  makeCommentTriageJudgement,
  makeTriageComment,
  makeTriagePullRequest,
  statefulCommentTriage,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

type TicketCommentTriage = components["schemas"]["TicketCommentTriage"]

// Comment triage convention: one section per pull request, named by its "#N title" heading,
// with a "Select all comments on #N" box and a "Fix N selected" button. Each comment is an
// <article> named "Comment by <author>" with a "Select comment by <author>" box and a
// "Fix & reply" button. The toolbar has a "Model" select, a "Show answered" switch and a
// "Refresh from GitHub" button. A refused request's `detail` is an alert.

const TICKET_ID = 7

function renderTab(
  triage: TicketCommentTriage,
  options: Parameters<typeof statefulCommentTriage>[2] = {},
) {
  const state = statefulCommentTriage(TICKET_ID, triage, options)
  server.use(...state.handlers)
  renderWithProviders(<CommentTriageTab ticketId={TICKET_ID} />)
  return state
}

async function prSection(name: string | RegExp) {
  return screen.findByRole("region", { name })
}

function card(author: string) {
  return screen.getByRole("article", { name: `Comment by ${author}` })
}

describe("CommentTriageTab", () => {
  it("shows each comment with its code, its triage and its replies", async () => {
    renderTab(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({
            id: 1,
            number: 12,
            title: "Strict loading",
            comments: [
              makeTriageComment({
                author: "alice",
                body: "This should be strict.",
                triage: makeCommentTriageJudgement({
                  verdict: "partially-valid",
                  confidence: 72,
                  suggested_comment: "Good catch, fixed.",
                }),
                replies: [
                  { id: 50, author: "Brendonk13", body: "Looking", url: "https://x/50", is_mine: true },
                ],
              }),
              makeTriageComment({ author: "bob", kind: "issue_comment", path: "", line: null, diff_hunk: "" }),
            ],
          }),
        ],
      }),
    )

    const section = await prSection(/#12 Strict loading/)
    expect(within(section).getByRole("link", { name: /#12 Strict loading/ })).toHaveAttribute(
      "href",
      "https://github.com/mosaic-avantos/avantos/pull/12",
    )
    const alice = card("alice")
    expect(within(alice).getByText("This should be strict.")).toBeInTheDocument()
    expect(within(alice).getByText("api/views.py:13")).toBeInTheDocument()
    expect(within(alice).getByText("Partially valid")).toBeInTheDocument()
    expect(within(alice).getByText("72% confident")).toBeInTheDocument()
    expect(within(alice).getByText("Needs code change")).toBeInTheDocument()
    expect(within(within(alice).getByRole("list", { name: "Fix plan" })).getAllByRole("listitem")).toHaveLength(2)
    expect(within(alice).getByText("Good catch, fixed.")).toBeInTheDocument()
    expect(within(within(alice).getByRole("list", { name: "Replies" })).getByText("you")).toBeInTheDocument()

    const diff = within(alice).getByRole("group", { name: "Code for api/views.py:13" })
    expect(within(diff).getByText("@@ -10,4 +10,5 @@ def handler(request):")).toHaveAttribute(
      "data-kind",
      "header",
    )
    const added = within(diff).getByText("+ data = load(user, strict=True)")
    expect(added).toHaveAttribute("data-kind", "add")
    expect(within(diff).getByText("return data")).toHaveAttribute("data-anchor")

    const bob = card("bob")
    expect(within(bob).getByText("Conversation")).toBeInTheDocument()
    expect(within(bob).getByText("Not triaged yet")).toBeInTheDocument()
    expect(within(bob).queryByRole("group")).toBeNull()
  })

  it("hides answered comments until asked, and says how many are hidden", async () => {
    const user = userEvent.setup()
    renderTab(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({
            id: 1,
            number: 12,
            comments: [
              makeTriageComment({ author: "alice" }),
              makeTriageComment({ author: "bob", answered: true }),
            ],
          }),
        ],
      }),
    )

    await prSection(/#12/)
    expect(card("alice")).toBeInTheDocument()
    expect(screen.queryByRole("article", { name: "Comment by bob" })).toBeNull()
    expect(screen.getByText("1 answered hidden")).toBeInTheDocument()

    await user.click(screen.getByRole("switch", { name: "Show answered" }))
    expect(within(card("bob")).getByText("Answered")).toBeInTheDocument()
    expect(screen.queryByText("1 answered hidden")).toBeNull()
  })

  it("fixes one comment with the chosen model and shows it running", async () => {
    const user = userEvent.setup()
    const comment = makeTriageComment({ author: "alice" })
    const state = renderTab(
      makeCommentTriage({
        pull_requests: [makeTriagePullRequest({ id: 1, number: 12, comments: [comment] })],
      }),
    )
    await prSection(/#12/)
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("opus")

    await user.selectOptions(screen.getByRole("combobox", { name: "Model" }), "sonnet")
    await user.click(within(card("alice")).getByRole("button", { name: "Fix & reply" }))

    await waitFor(() => expect(card("alice")).toHaveTextContent(/fixing with sonnet · started/i))
    expect(state.fixRequests).toEqual([{ comment_ids: [comment.id], model: "sonnet" }])
    expect(screen.getByText(/a fix session is running/i)).toBeInTheDocument()
    expect(within(card("alice")).getByRole("button", { name: "Fix & reply" })).toBeDisabled()
  })

  it("fixes the selected comments of one pull request in one run", async () => {
    const user = userEvent.setup()
    const first = makeTriageComment({ author: "alice" })
    const second = makeTriageComment({ author: "bob" })
    const state = renderTab(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({ id: 1, number: 12, comments: [first, second] }),
          makeTriagePullRequest({ id: 2, number: 13, comments: [makeTriageComment({ author: "carol" })] }),
        ],
      }),
    )
    const section = await prSection(/#12/)
    const fixSelected = within(section).getByRole("button", { name: /^Fix \d+ selected$/ })
    expect(fixSelected).toHaveTextContent("Fix 0 selected")
    expect(fixSelected).toBeDisabled()

    await user.click(within(section).getByRole("checkbox", { name: "Select comment by alice" }))
    expect(fixSelected).toHaveTextContent("Fix 1 selected")
    await user.click(within(section).getByRole("checkbox", { name: "Select all comments on #12" }))
    expect(fixSelected).toHaveTextContent("Fix 2 selected")
    // The other PR's button counts only its own.
    expect(
      within(await prSection(/#13/)).getByRole("button", { name: /^Fix \d+ selected$/ }),
    ).toHaveTextContent("Fix 0 selected")

    await user.click(fixSelected)

    await waitFor(() => expect(state.fixRequests).toHaveLength(1))
    expect(state.fixRequests[0]).toEqual({ comment_ids: [first.id, second.id], model: "opus" })
    await waitFor(() => expect(fixSelected).toHaveTextContent("Fix 0 selected"))
    expect(within(section).getByRole("checkbox", { name: "Select comment by alice" })).toBeDisabled()
  })

  it("offers no fix while one is already running on the ticket", async () => {
    renderTab(
      makeCommentTriage({
        fix_running: true,
        pull_requests: [
          makeTriagePullRequest({
            id: 1,
            number: 12,
            comments: [
              makeTriageComment({ author: "alice", fix: makeCommentFix({ status: "running" }) }),
              makeTriageComment({ author: "bob" }),
            ],
          }),
        ],
      }),
    )
    const section = await prSection(/#12/)

    expect(within(card("alice")).getByRole("button", { name: "Fix & reply" })).toBeDisabled()
    expect(within(card("bob")).getByRole("button", { name: "Fix & reply" })).toBeDisabled()
    expect(within(card("bob")).getByRole("button", { name: "Fix & reply" })).toHaveAttribute(
      "title",
      expect.stringMatching(/already running/i),
    )
    expect(within(section).getByRole("button", { name: /^Fix \d+ selected$/ })).toBeDisabled()
    expect(screen.getByText(/a fix session is running/i)).toBeInTheDocument()
  })

  it("says nothing can be fixed without a working directory", async () => {
    renderTab(
      makeCommentTriage({
        working_directory: null,
        pull_requests: [
          makeTriagePullRequest({ id: 1, number: 12, comments: [makeTriageComment({ author: "alice" })] }),
        ],
      }),
    )
    await prSection(/#12/)

    expect(screen.getByText(/no working directory/i)).toBeInTheDocument()
    expect(within(card("alice")).getByRole("button", { name: "Fix & reply" })).toBeDisabled()
  })

  it("shows the backend's reason when a fix is refused", async () => {
    const user = userEvent.setup()
    const detail = "A fix is already running on this ticket."
    renderTab(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({ id: 1, number: 12, comments: [makeTriageComment({ author: "alice" })] }),
        ],
      }),
      { refuseFix: () => ({ status: 409, detail }) },
    )
    const section = await prSection(/#12/)

    await user.click(within(card("alice")).getByRole("button", { name: "Fix & reply" }))

    expect(await within(section).findByRole("alert")).toHaveTextContent(detail)
    expect(within(card("alice")).getByRole("button", { name: "Fix & reply" })).toBeEnabled()
  })

  it("links a fixed comment's commit and reply, and shows the session's note", async () => {
    const sha = "abcdef1234567890abcdef1234567890abcdef12"
    renderTab(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({
            id: 1,
            number: 12,
            comments: [
              makeTriageComment({
                author: "alice",
                fix: makeCommentFix({
                  status: "fixed",
                  commit_sha: sha,
                  reply_url: "https://github.com/mosaic-avantos/avantos/pull/12#discussion_r1",
                  note: "Made the loader strict.",
                  session: { session_id: "sess-fix-1", name: "brave-owl", directory: "/home/dev/wt" },
                }),
              }),
            ],
          }),
        ],
      }),
    )
    await prSection(/#12/)
    const alice = card("alice")

    expect(within(alice).getByRole("link", { name: "abcdef1" })).toHaveAttribute(
      "href",
      `https://github.com/mosaic-avantos/avantos/pull/12/commits/${sha}`,
    )
    expect(within(alice).getByRole("link", { name: "reply" })).toHaveAttribute(
      "href",
      "https://github.com/mosaic-avantos/avantos/pull/12#discussion_r1",
    )
    expect(within(alice).getByText("Made the loader strict.")).toBeInTheDocument()
    expect(within(alice).getByRole("button", { name: "Resume session brave-owl" })).toBeInTheDocument()
  })

  it("refreshes from GitHub, and shows why when a pull request could not be read", async () => {
    const user = userEvent.setup()
    let refuse: string | undefined = "gh: HTTP 502 for #12"
    const state = renderTab(
      makeCommentTriage({
        pull_requests: [makeTriagePullRequest({ id: 1, number: 12 })],
      }),
      { refuseRefresh: () => refuse },
    )
    await prSection(/#12/)
    const refresh = screen.getByRole("button", { name: "Refresh from GitHub" })

    await user.click(refresh)
    expect(await screen.findByRole("alert")).toHaveTextContent("gh: HTTP 502 for #12")

    refuse = undefined
    state.set(
      makeCommentTriage({
        pull_requests: [
          makeTriagePullRequest({ id: 1, number: 12, comments: [makeTriageComment({ author: "dana" })] }),
        ],
      }),
    )
    await user.click(refresh)

    expect(await screen.findByRole("article", { name: "Comment by dana" })).toBeInTheDocument()
    expect(screen.queryByRole("alert")).toBeNull()
    expect(state.refreshCount()).toBe(2)
  })

  it("says so when the ticket has no pull requests", async () => {
    renderTab(makeCommentTriage())
    expect(await screen.findByText("No pull requests are linked to this ticket.")).toBeInTheDocument()
  })
})
