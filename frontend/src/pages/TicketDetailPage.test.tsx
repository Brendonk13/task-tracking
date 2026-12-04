import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, vi } from "vitest"
import { useState } from "react"
import { Route, Routes } from "react-router-dom"
import { useTicket } from "@/api/hooks/tickets"
import type { components } from "@/api/schema.d.ts"
import { AppShell } from "@/components/layout/AppShell"
import { TicketAutomations } from "@/components/tickets/TicketAutomations"
import { TicketDetailPage } from "@/pages/TicketDetailPage"
import {
  BUILT_IN_STATUSES,
  HUMAN_ACTOR,
  commentTriageHandler,
  makeCommentTriage,
  makeTriageComment,
  makeTriagePullRequest,
  makeAutomationRun,
  makeAutomations,
  makeTask,
  makeTaskHistoryEntry,
  makeTicket,
  makePullRequest,
  makeTicketDetail,
  makeTimelineEntry,
  recordRequests,
  statefulPullRequests,
  statefulTicketDetail,
  statusesHandler,
  ticketDetailHandler,
  worktreesHandler,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"
import { LocationProbe, currentLocation } from "@/test/location"

type PullRequestItem = components["schemas"]["PullRequestItem"]

// The page reads the ticket id from the `/tickets/:id` route param, so it is rendered
// inside a matching <Route>; App.tsx wiring is not under test here.
// Pass `tab` to open a tab other than Ticket, as a `?tab=…` link does.
function renderDetail(id: number, tab?: string) {
  return renderWithProviders(
    <Routes>
      <Route path="/tickets/:id" element={<TicketDetailPage />} />
    </Routes>,
    { route: tab === undefined ? `/tickets/${id}` : `/tickets/${id}?tab=${tab}` },
  )
}

// Header convention: the ticket title is the page's only level-1 heading. Priority, status chip, project tag and label tags are plain visible text (Badges for
// the chips/tags); tests find them with getByText, no aria-labels required.
describe("TicketDetailPage", () => {
  // The status form lists the statuses from GET /api/statuses; default to the built-ins so
  // every test has that request handled.
  beforeEach(() => {
    server.use(statusesHandler())
  })

  it("shows title, priority, current status, project tag and label tags, but not the description", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          description: "Users get 500 on login",
          priority: "high",
          status: "blocked",
          project: "backend",
          labels: ["auth", "infra"],
        }),
      ),
    )
    renderDetail(7)

    expect(await screen.findByRole("heading", { level: 1, name: "Fix login" })).toBeInTheDocument()
    // The description lives on Linear, so the page leaves it out.
    expect(screen.queryByText("Users get 500 on login")).toBeNull()
    expect(screen.getByText(/^high$/i)).toBeInTheDocument()
    expect(screen.getByText("blocked")).toBeInTheDocument()
    expect(screen.getByText("backend")).toBeInTheDocument()
    expect(screen.getByText("auth")).toBeInTheDocument()
    expect(screen.getByText("infra")).toBeInTheDocument()
  })

  // Working-directory convention: the header shows "Working directory" and the path, verbatim,
  // or "default checkout" when `working_directory` is blank. "Change working directory" opens the
  // import form's path box and worktree select, starting on the ticket's own path.
  it("shows the working directory, or the default checkout when it is blank", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          working_directory: "/home/dev/worktrees/1_lint",
        }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 8, title: "Write docs", working_directory: "" })),
    )
    const { unmount } = renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByText("/home/dev/worktrees/1_lint")).toBeInTheDocument()
    expect(screen.getByText(/working directory/i)).toBeInTheDocument()
    unmount()

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(screen.getByText(/default checkout/i)).toBeInTheDocument()
  })

  it("changes the working directory to a worktree picked from the list", async () => {
    const user = userEvent.setup()
    const bodies: unknown[] = []
    let ticket = makeTicketDetail({ id: 7, title: "Fix login", working_directory: "" })
    server.use(
      worktreesHandler(),
      http.get("/api/tickets/7", () => HttpResponse.json(ticket)),
      http.patch("/api/tickets/7", async ({ request }) => {
        const body = (await request.json()) as { working_directory: string }
        bodies.push(body)
        ticket = { ...ticket, working_directory: body.working_directory }
        return HttpResponse.json(ticket)
      }),
    )
    renderDetail(7)

    await user.click(await screen.findByRole("button", { name: "Change working directory" }))
    const select = await screen.findByRole("combobox", { name: "Worktree" })
    expect(within(select).getAllByRole("option")).toHaveLength(3) // Custom path + 2 worktrees
    await user.selectOptions(select, "/home/dev/worktrees/1_lint")
    expect(screen.getByLabelText("Working directory")).toHaveValue("/home/dev/worktrees/1_lint")
    await user.click(screen.getByRole("button", { name: "Save working directory" }))

    expect(await screen.findByText("/home/dev/worktrees/1_lint")).toBeInTheDocument()
    expect(screen.queryByRole("combobox", { name: "Worktree" })).toBeNull()
    expect(bodies).toEqual([
      { working_directory: "/home/dev/worktrees/1_lint", actor_session_id: HUMAN_ACTOR.session_id },
    ])
  })

  it("keeps the editor open with the backend's reason when the path is refused", async () => {
    const user = userEvent.setup()
    server.use(
      worktreesHandler(),
      ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login", working_directory: "" })),
      http.patch("/api/tickets/7", () =>
        HttpResponse.json({ detail: "/nope is not a directory on this machine." }, { status: 400 }),
      ),
    )
    renderDetail(7)

    await user.click(await screen.findByRole("button", { name: "Change working directory" }))
    await user.type(screen.getByLabelText("Working directory"), "/nope")
    await user.click(screen.getByRole("button", { name: "Save working directory" }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "/nope is not a directory on this machine.",
    )
    expect(screen.getByLabelText("Working directory")).toHaveValue("/nope")
  })

  // Timeline convention: <ol aria-label="Timeline"> rendered in API order (oldest first),
  // one <li data-kind="comment|status_change|flag_change|field_change"> per entry.
  // A comment's body is a bubble: an element with role="article" inside its <li>.
  // Status changes are plain event lines (no article).
  it("renders timeline oldest first with comments and status changes styled differently", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          status: "planning",
          timeline: [
            makeTimelineEntry({
              id: 1,
              kind: "status_change",
              body: "cool-willow set status to blocked",
              to_status: "blocked",
              reason: "waiting on vendor",
              created_at: "2026-09-12T10:00:00Z",
            }),
            makeTimelineEntry({
              id: 2,
              kind: "comment",
              body: "Pinged the vendor",
              created_at: "2026-09-12T10:05:00Z",
            }),
            makeTimelineEntry({
              id: 3,
              kind: "status_change",
              body: "cool-willow changed status from blocked to planning",
              from_status: "blocked",
              to_status: "planning",
              reason: "vendor replied",
              created_at: "2026-09-12T10:10:00Z",
            }),
          ],
        }),
      ),
    )
    renderDetail(7)

    const timeline = await screen.findByRole("list", { name: /timeline/i })
    const items = within(timeline).getAllByRole("listitem")
    expect(items).toHaveLength(3)

    // Oldest first, as returned by the API.
    expect(items[0]).toHaveTextContent("cool-willow set status to blocked")
    expect(items[1]).toHaveTextContent("Pinged the vendor")
    expect(items[2]).toHaveTextContent("cool-willow changed status from blocked to planning")

    // Each entry is marked with its kind, and only comments render as a bubble.
    expect(items[0]).toHaveAttribute("data-kind", "status_change")
    expect(items[1]).toHaveAttribute("data-kind", "comment")
    expect(items[2]).toHaveAttribute("data-kind", "status_change")
    expect(within(items[1]!).getByRole("article")).toHaveTextContent("Pinged the vendor")
    expect(within(items[0]!).queryByRole("article")).toBeNull()
    expect(within(items[2]!).queryByRole("article")).toBeNull()
  })

  // Reason convention: a status change's `reason` is rendered as its own element inside the
  // <li>, whose text is exactly the reason string (any "Reason" label lives in a sibling).
  it('status change event reads "<name> changed status from X to Y" and shows the reason; first-ever change reads "<name> set status to Y"', async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          status: "planning",
          timeline: [
            makeTimelineEntry({
              id: 1,
              kind: "status_change",
              body: "cool-willow set status to blocked",
              from_status: null,
              to_status: "blocked",
              reason: "waiting on vendor",
              created_at: "2026-09-12T10:00:00Z",
            }),
            makeTimelineEntry({
              id: 2,
              kind: "status_change",
              body: "cool-willow changed status from blocked to planning",
              from_status: "blocked",
              to_status: "planning",
              reason: "vendor replied",
              created_at: "2026-09-12T10:10:00Z",
            }),
          ],
        }),
      ),
    )
    renderDetail(7)

    const timeline = await screen.findByRole("list", { name: /timeline/i })
    const [first, second] = within(timeline).getAllByRole("listitem")

    expect(first).toHaveTextContent("cool-willow set status to blocked")
    expect(within(first!).getByText("waiting on vendor")).toBeVisible()

    expect(second).toHaveTextContent("cool-willow changed status from blocked to planning")
    expect(within(second!).getByText("vendor replied")).toBeVisible()
  })

  // Actor convention: every <li> shows the actor's session name in an element marked
  // data-slot="timeline-actor" (separate from the body, which may also contain the name).
  // The human actor renders as "human".
  it("each timeline entry shows the actor session name", async () => {
    const actor = { selector: "[data-slot='timeline-actor']" }
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          status: "blocked",
          timeline: [
            makeTimelineEntry({
              id: 1,
              kind: "comment",
              actor: { session_id: "sess-1", name: "cool-willow", directory: "/home/dev/app" },
              body: "Looking into it",
              created_at: "2026-09-12T10:00:00Z",
            }),
            makeTimelineEntry({
              id: 2,
              kind: "status_change",
              actor: { session_id: "sess-2", name: "brave-otter", directory: "/home/dev/other" },
              body: "brave-otter set status to blocked",
              to_status: "blocked",
              reason: "repro found",
              created_at: "2026-09-12T10:05:00Z",
            }),
            makeTimelineEntry({
              id: 3,
              kind: "comment",
              actor: { session_id: "human", name: "human", directory: null },
              body: "Thanks, taking over",
              created_at: "2026-09-12T10:10:00Z",
            }),
          ],
        }),
      ),
    )
    renderDetail(7)

    const timeline = await screen.findByRole("list", { name: /timeline/i })
    const items = within(timeline).getAllByRole("listitem")
    expect(items).toHaveLength(3)

    expect(within(items[0]!).getByText("cool-willow", actor)).toBeVisible()
    expect(within(items[1]!).getByText("brave-otter", actor)).toBeVisible()
    expect(within(items[2]!).getByText("human", actor)).toBeVisible()
  })

  // Resume convention: an entry whose actor has a directory shows a button whose accessible
  // name matches /resume session/i (suggested: "Resume session <name>"). Clicking it writes
  // `cd <directory> && claude --resume <session_id>` to the clipboard. Entries whose actor
  // has `directory: null` (the human actor) render no such button (memo A1).
  // Clipboard: userEvent.setup() installs a navigator.clipboard stub; the test reads it back.
  it('resume-session button on an entry copies "cd <dir> && claude --resume <id>" to clipboard', async () => {
    const user = userEvent.setup()
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          timeline: [
            makeTimelineEntry({
              id: 1,
              kind: "comment",
              actor: { session_id: "sess-42", name: "cool-willow", directory: "/home/dev/app" },
              body: "Looking into it",
              created_at: "2026-09-12T10:00:00Z",
            }),
            makeTimelineEntry({
              id: 2,
              kind: "comment",
              actor: HUMAN_ACTOR,
              body: "Thanks, taking over",
              created_at: "2026-09-12T10:05:00Z",
            }),
          ],
        }),
      ),
    )
    renderDetail(7)

    const timeline = await screen.findByRole("list", { name: /timeline/i })
    const [bySession, byHuman] = within(timeline).getAllByRole("listitem")

    await user.click(within(bySession!).getByRole("button", { name: /resume session/i }))
    expect(await navigator.clipboard.readText()).toBe("cd /home/dev/app && claude --resume sess-42")

    expect(within(byHuman!).queryByRole("button", { name: /resume/i })).toBeNull()
  })

  // Comment form convention: a textbox with accessible name matching /comment/i and a submit
  // button named /post comment/i. Posting sends {body, actor_session_id: "human"}, the new
  // entry appears at the end of the timeline, and the textbox is cleared.
  it('human can post a comment; request carries actor_session_id "human" and timeline refreshes', async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Fix login",
        timeline: [
          makeTimelineEntry({
            id: 1,
            kind: "comment",
            body: "Looking into it",
            created_at: "2026-09-12T10:00:00Z",
          }),
        ],
      }),
    )
    server.use(...ticket.handlers)
    renderDetail(7)

    const timeline = await screen.findByRole("list", { name: /timeline/i })
    expect(within(timeline).getAllByRole("listitem")).toHaveLength(1)

    const box = screen.getByRole("textbox", { name: "Comment" })
    await user.type(box, "Looks good")
    await user.click(screen.getByRole("button", { name: /post comment/i }))

    await waitFor(() =>
      expect(ticket.commentRequests).toEqual([{ body: "Looks good", actor_session_id: "human" }]),
    )

    // The timeline shows the new comment as its newest entry, by the human actor.
    await waitFor(() =>
      expect(within(screen.getByRole("list", { name: /timeline/i })).getAllByRole("listitem")).toHaveLength(2),
    )
    const [, posted] = within(screen.getByRole("list", { name: /timeline/i })).getAllByRole("listitem")
    expect(posted).toHaveAttribute("data-kind", "comment")
    expect(within(posted!).getByRole("article")).toHaveTextContent("Looks good")
    expect(within(posted!).getByText("human", { selector: "[data-slot='timeline-actor']" })).toBeVisible()

    expect(screen.getByRole("textbox", { name: "Comment" })).toHaveValue("")
  })

  // Status form convention: a native <select> with accessible name "Status" whose <option>s are
  // the names from GET /api/statuses (built-ins then customs, option text = value = name), plus
  // a final "Other…" option that reveals a textbox named "New status" for typing a brand-new
  // one (not exercised here). A textbox named "Reason" (must not match /comment/i) and a button
  // "Change status". Submitting posts {status, reason, actor_session_id: "human"}.
  // The header's current-status chip is a Badge: getByText(name, { selector: "[data-slot='badge']" }).
  it('human can change status via a select + reason field; request carries {status, reason, actor_session_id:"human"}', async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", status: "blocked", timeline: [] }),
    )
    server.use(
      ...ticket.handlers,
      statusesHandler([...BUILT_IN_STATUSES, { name: "waiting-on-vendor", is_builtin: false }]),
    )
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByText("blocked", { selector: "[data-slot='badge']" })).toBeInTheDocument()

    // Built-ins and customs from /api/statuses are both offered.
    const select = await screen.findByRole("combobox", { name: /^status$/i })
    expect(within(select).getByRole("option", { name: "blocked" })).toBeInTheDocument()
    expect(within(select).getByRole("option", { name: "waiting-on-vendor" })).toBeInTheDocument()

    await user.selectOptions(select, "waiting-on-vendor")
    await user.type(screen.getByRole("textbox", { name: /reason/i }), "vendor replied")
    await user.click(screen.getByRole("button", { name: /change status/i }))

    await waitFor(() =>
      expect(ticket.statusRequests).toEqual([
        { status: "waiting-on-vendor", reason: "vendor replied", actor_session_id: "human" },
      ]),
    )

    // The header chip and the timeline both reflect the change.
    expect(
      await screen.findByText("waiting-on-vendor", { selector: "[data-slot='badge']" }),
    ).toBeInTheDocument()
    const timeline = screen.getByRole("list", { name: /timeline/i })
    const [event] = within(timeline).getAllByRole("listitem")
    expect(event).toHaveAttribute("data-kind", "status_change")
    expect(event).toHaveTextContent("human changed status from blocked to waiting-on-vendor")
    expect(within(event!).getByText("vendor replied")).toBeVisible()
  })

  // Flag convention: a role="switch" named "Needs human eyes" in the header, checked iff
  // ticket.needs_human_eyes. Toggling posts {value, actor_session_id: "human"} (reason optional).
  it("human can toggle needs human eyes", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", needs_human_eyes: false, timeline: [] }),
    )
    server.use(...ticket.handlers)
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    const toggle = screen.getByRole("switch", { name: /needs human eyes/i })
    expect(toggle).not.toBeChecked()

    await user.click(toggle)

    await waitFor(() => expect(ticket.flagRequests).toHaveLength(1))
    expect(ticket.flagRequests[0]).toMatchObject({ value: true, actor_session_id: "human" })

    await waitFor(() =>
      expect(screen.getByRole("switch", { name: /needs human eyes/i })).toBeChecked(),
    )
    const timeline = screen.getByRole("list", { name: /timeline/i })
    const [event] = within(timeline).getAllByRole("listitem")
    expect(event).toHaveAttribute("data-kind", "flag_change")
    expect(event).toHaveTextContent("human flagged needs human eyes")
  })

  // Linear convention: when `linear_url` is set, the header shows an anchor with visible text
  // "Open in Linear" (accessible name matches /linear/i), href = the URL verbatim,
  // target="_blank", rel including "noopener". When null, no such link is rendered at all.
  it("linear url renders as an external link when present", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          linear_url: "https://linear.app/acme/issue/ENG-123",
        }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 8, title: "Write docs", linear_url: null })),
    )

    const withUrl = renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })

    const link = screen.getByRole("link", { name: /linear/i })
    expect(link).toHaveAttribute("href", "https://linear.app/acme/issue/ENG-123")
    expect(link).toHaveAttribute("target", "_blank")
    expect(link.getAttribute("rel")).toMatch(/\bnoopener\b/)

    withUrl.unmount()

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(screen.queryByRole("link", { name: /linear/i })).toBeNull()
  })

  // Header PR convention: beside "Open in Linear" the header has one external link per PR on
  // the ticket, named "PR #<number>", href = the PR url, new tab. Open PRs come first; a PR
  // that is not open adds its state to the link name ("PR #42 (merged)"). The PR section
  // further down also links each PR as "#<number>", so these tests look for the "PR #" prefix.
  function headerPullRequestLinks() {
    return screen.queryAllByRole("link", { name: /^PR #\d+/ })
  }

  it("header links the ticket's open pull request on GitHub", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          pull_requests: [
            {
              id: 101,
              number: 13406,
              url: "https://github.com/mosaic-avantos/avantos/pull/13406",
              state: "open",
            },
          ],
        }),
      ),
      ...statefulPullRequests([makePullRequest({ id: 101, number: 13406 })]).handlers,
    )
    renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })

    const links = headerPullRequestLinks()
    expect(links).toHaveLength(1)
    const link = links[0]!
    expect(link).toHaveAccessibleName("PR #13406")
    expect(link).toHaveAttribute("href", "https://github.com/mosaic-avantos/avantos/pull/13406")
    expect(link).toHaveAttribute("target", "_blank")
    expect(link.getAttribute("rel")).toMatch(/\bnoopener\b/)
  })

  it("header lists open pull requests before merged ones and marks the merged ones", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          pull_requests: [
            {
              id: 101,
              number: 42,
              url: "https://github.com/mosaic-avantos/avantos/pull/42",
              state: "merged",
            },
            {
              id: 102,
              number: 43,
              url: "https://github.com/mosaic-avantos/avantos/pull/43",
              state: "open",
            },
          ],
        }),
      ),
      ...statefulPullRequests([
        makePullRequest({ id: 101, number: 42, state: "merged" }),
        makePullRequest({ id: 102, number: 43 }),
      ]).handlers,
    )
    renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })

    const links = headerPullRequestLinks()
    expect(links.map((link) => link.textContent)).toEqual(["PR #43", "PR #42 (merged)"])
    expect(links[0]).toHaveAccessibleName("PR #43")
    expect(links[0]).toHaveAttribute("href", "https://github.com/mosaic-avantos/avantos/pull/43")
    expect(links[1]).toHaveAccessibleName("PR #42 (merged)")
    expect(links[1]).toHaveAttribute("href", "https://github.com/mosaic-avantos/avantos/pull/42")
  })

  it("header shows no pull request link when the ticket has none", async () => {
    server.use(
      ticketDetailHandler(makeTicketDetail({ id: 8, title: "Write docs", pull_requests: [] })),
    )
    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })

    expect(headerPullRequestLinks()).toHaveLength(0)
  })

  // Identifier convention: a ticket imported from Linear carries `linear_identifier`
  // ("CON-7"). The header shows it verbatim as its own element beside the title (a Badge is
  // the obvious choice), so its text is exactly the identifier and nothing else. A ticket
  // raised here has `linear_identifier: null` and shows no identifier at all.
  it("header shows the linear identifier when present", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({ id: 7, title: "Fix login", linear_identifier: "CON-7" }),
      ),
      ticketDetailHandler(
        makeTicketDetail({ id: 8, title: "Write docs", linear_identifier: null }),
      ),
    )

    const withIdentifier = renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByText("CON-7")).toBeVisible()

    withIdentifier.unmount()

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(screen.queryByText(/\bCON-\d+\b/)).toBeNull()
  })

  // Tab title convention: while a ticket is open the browser tab is named after its Linear
  // identifier, or its title when it has none; leaving the page restores the previous title.
  it("names the browser tab after the linear identifier, falling back to the title", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({ id: 7, title: "Fix login", linear_identifier: "CON-2978" }),
      ),
      ticketDetailHandler(
        makeTicketDetail({ id: 8, title: "Write docs", linear_identifier: null }),
      ),
    )
    document.title = "Task Tracking"

    const withIdentifier = renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(document.title).toBe("CON-2978")

    withIdentifier.unmount()
    expect(document.title).toBe("Task Tracking")

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(document.title).toBe("Write docs")
  })

  // Brief convention: when the ticket has a `brief`, the header shows an anchor beside the
  // Linear link whose accessible name matches /brief/i (suggested text "Open brief"), with
  // href="/api/tickets/{id}/brief" and target="_blank" so the HTML opens in a new tab. A
  // ticket with `brief: null` renders no such link.
  it("shows an open-brief link to /api/tickets/{id}/brief when the ticket has a brief and nothing otherwise", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          brief: {
            md_path: "/home/dev/ticket-briefs/2026-09-17-CON-7.md",
            html_path: "/home/dev/ticket-briefs/2026-09-17-CON-7.html",
          },
        }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 8, title: "Write docs", brief: null })),
    )

    const withBrief = renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })

    const link = screen.getByRole("link", { name: /brief/i })
    expect(link).toHaveAttribute("href", "/api/tickets/7/brief")
    expect(link).toHaveAttribute("target", "_blank")

    withBrief.unmount()

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(screen.queryByRole("link", { name: /brief/i })).toBeNull()
  })

  // Pull-request convention: when the ticket has PRs, a "Pull requests" section renders
  // <ul aria-label="Pull requests">, one <li> per entry in API order. Each row shows an
  // external anchor named "#<number>" (href = pr.url verbatim, target="_blank", rel with
  // noopener), the PR state, how many comments it has ("<n> comments") and the name of the
  // session that last triaged it, marked data-slot="pr-triage-session" (the same shape as
  // timeline-actor); a PR nobody has triaged shows no session name. `TicketDetail.pull_requests`
  // (schemas.TicketPullRequest) carries only {id, number, url, state}, so the count and the
  // triage session come from GET /api/pull-requests, matched on the PR id — exactly the join
  // AlertsPage already does. That request is only worth making when the ticket has PRs, so a
  // ticket with `pull_requests: []` must not fire it (every other test here would otherwise
  // need a new handler under MSW's onUnhandledRequest: "error"); it shows "No pull requests."
  // instead. If the backend ever grows these fields on TicketPullRequest, the handler can go
  // away and the assertions stay exactly as they are.
  it("lists pull requests with number, state, comment count and last triage session", async () => {
    const pullRequest = (
      overrides: Partial<PullRequestItem> & { id: number; number: number },
    ): PullRequestItem => ({
      repo: "mosaic-avantos/avantos",
      url: `https://github.com/mosaic-avantos/avantos/pull/${overrides.number}`,
      title: `Pull request ${overrides.number}`,
      branch: `brendonkeirle/con-${overrides.number}`,
      head_sha: "0f1e2d3",
      state: "open",
      author: "Brendonk13",
      ticket_id: 7,
      comment_count: 0,
      last_triage_session: null,
      ...overrides,
    })

    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          pull_requests: [
            {
              id: 101,
              number: 42,
              url: "https://github.com/mosaic-avantos/avantos/pull/42",
              state: "merged",
            },
            {
              id: 102,
              number: 43,
              url: "https://github.com/mosaic-avantos/avantos/pull/43",
              state: "open",
            },
          ],
        }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 8, title: "Write docs", pull_requests: [] })),
      http.get("/api/pull-requests", () =>
        HttpResponse.json([
          pullRequest({
            id: 101,
            number: 42,
            state: "merged",
            comment_count: 3,
            last_triage_session: {
              session_id: "sess-9",
              name: "cool-willow",
              directory: "/home/dev/app",
            },
          }),
          pullRequest({ id: 102, number: 43 }),
        ]),
      ),
    )

    const withPrs = renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })

    const list = await screen.findByRole("list", { name: /^pull requests$/i })
    const rows = within(list).getAllByRole("listitem")
    expect(rows).toHaveLength(2)

    const link = within(rows[0]!).getByRole("link", { name: /#42/ })
    expect(link).toHaveAttribute("href", "https://github.com/mosaic-avantos/avantos/pull/42")
    expect(link).toHaveAttribute("target", "_blank")
    expect(link.getAttribute("rel")).toMatch(/\bnoopener\b/)
    expect(rows[0]).toHaveTextContent("merged")
    expect(rows[0]).toHaveTextContent(/3 comments/i)
    expect(
      within(rows[0]!).getByText("cool-willow", { selector: "[data-slot='pr-triage-session']" }),
    ).toBeVisible()

    expect(within(rows[1]!).getByRole("link", { name: /#43/ })).toHaveAttribute(
      "href",
      "https://github.com/mosaic-avantos/avantos/pull/43",
    )
    expect(rows[1]).toHaveTextContent("open")
    expect(rows[1]).toHaveTextContent(/0 comments/i)
    expect(within(rows[1]!).queryByText("cool-willow")).toBeNull()
    expect(screen.queryByText("No pull requests.")).toBeNull()

    withPrs.unmount()

    renderDetail(8)
    await screen.findByRole("heading", { level: 1, name: "Write docs" })
    expect(await screen.findByText("No pull requests.")).toBeInTheDocument()
    expect(screen.queryByRole("list", { name: /^pull requests$/i })).toBeNull()
  })

  // Explain-diff convention: each PR row also shows "pushed <relative time>" from the listing's
  // `last_pushed_at` inside a <time> whose title is the absolute moment (hidden when null), and
  // an "Explanation" link to /api/pull-requests/{id}/explanation (new tab) when the listing has
  // an `explanation`, with an "outdated" badge when that explanation's head_sha is not the PR's
  // own. When explanations are written is the ticket's schedule, not the PR's.
  function ticketWithPullRequests(...ids: [id: number, number: number][]) {
    return ticketDetailHandler(
      makeTicketDetail({
        id: 7,
        title: "Fix login",
        pull_requests: ids.map(([id, number]) => ({
          id,
          number,
          url: `https://github.com/mosaic-avantos/avantos/pull/${number}`,
          state: "open",
        })),
      }),
    )
  }

  async function pullRequestRows() {
    renderDetail(7)
    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    const list = await screen.findByRole("list", { name: /^pull requests$/i })
    return within(list).getAllByRole("listitem")
  }

  it("shows when each PR was last pushed, with the exact moment on hover", async () => {
    const pushedAt = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString()
    const prs = statefulPullRequests([
      makePullRequest({ id: 101, number: 42, last_pushed_at: pushedAt }),
      makePullRequest({ id: 102, number: 43, last_pushed_at: null }),
    ])
    server.use(ticketWithPullRequests([101, 42], [102, 43]), ...prs.handlers)

    const rows = await pullRequestRows()

    expect(rows[0]).toHaveTextContent("pushed 2 hours ago")
    const time = within(rows[0]!).getByText("2 hours ago")
    expect(time.tagName).toBe("TIME")
    expect(time).toHaveAttribute("dateTime", pushedAt)
    expect(time).toHaveAttribute("title", new Date(pushedAt).toLocaleString())
    expect(rows[1]).not.toHaveTextContent(/pushed/i)
  })

  it("links each explanation and marks it outdated once the branch has moved on", async () => {
    const explanation = (head_sha: string) => ({
      head_sha,
      updated_at: "2026-09-21T12:00:00Z",
      session: { session_id: "sess-3", name: "neat-finch", directory: "/home/dev/app" },
    })
    const prs = statefulPullRequests([
      makePullRequest({ id: 101, number: 42, head_sha: "aaa111", explanation: explanation("aaa111") }),
      makePullRequest({ id: 102, number: 43, head_sha: "bbb222", explanation: explanation("aaa111") }),
      makePullRequest({ id: 103, number: 44 }),
    ])
    server.use(ticketWithPullRequests([101, 42], [102, 43], [103, 44]), ...prs.handlers)

    const rows = await pullRequestRows()

    const current = within(rows[0]!).getByRole("link", { name: /^explanation$/i })
    expect(current).toHaveAttribute("href", "/api/pull-requests/101/explanation")
    expect(current).toHaveAttribute("target", "_blank")
    expect(current.getAttribute("rel")).toMatch(/\bnoopener\b/)
    expect(within(rows[0]!).queryByText("outdated")).toBeNull()

    expect(within(rows[1]!).getByRole("link", { name: /^explanation$/i })).toHaveAttribute(
      "href",
      "/api/pull-requests/102/explanation",
    )
    expect(within(rows[1]!).getByText("outdated")).toBeVisible()

    expect(within(rows[2]!).queryByRole("link", { name: /^explanation$/i })).toBeNull()
  })

  // ---- Reviewer pins (end of F3/F4) ----

  it("flagging needs human eyes from the detail page updates the sidebar badge", async () => {
    const user = userEvent.setup()
    const requests = recordRequests()
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", needs_human_eyes: false, timeline: [] }),
    )
    server.use(...ticket.handlers, ticket.summaryHandler)
    renderWithProviders(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="tickets/:id" element={<TicketDetailPage />} />
        </Route>
      </Routes>,
      { route: "/tickets/7" },
    )

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    // Settled zero: the summary has been fetched and there is no badge.
    await waitFor(() => expect(requests).toContain("/api/tickets/summary"))
    const nav = screen.getByRole("navigation")
    expect(within(nav).queryByRole("status")).toBeNull()

    await user.click(screen.getByRole("switch", { name: /needs human eyes/i }))

    expect(
      await within(nav).findByRole("status", { name: /1 ticket needs human eyes/i }),
    ).toHaveTextContent("1")
  })

  it("human can type a new status via the Other option", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", status: "blocked", timeline: [] }),
    )
    // Stateful statuses: after the POST, GET /api/statuses lists the new custom status.
    server.use(...ticket.handlers, ticket.statusesHandler)
    renderDetail(7)

    const select = await screen.findByRole("combobox", { name: /^status$/i })
    await user.selectOptions(select, within(select).getByRole("option", { name: /^other/i }))
    await user.type(screen.getByRole("textbox", { name: /new status/i }), "waiting-on-vendor")
    await user.type(screen.getByRole("textbox", { name: /reason/i }), "vendor replied")
    await user.click(screen.getByRole("button", { name: /change status/i }))

    await waitFor(() =>
      expect(ticket.statusRequests).toEqual([
        { status: "waiting-on-vendor", reason: "vendor replied", actor_session_id: "human" },
      ]),
    )
    expect(
      await screen.findByText("waiting-on-vendor", { selector: "[data-slot='badge']" }),
    ).toBeInTheDocument()

    // The new custom status is now a real option and the select shows it as current.
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: /^status$/i })).toHaveValue("waiting-on-vendor"),
    )
    expect(
      within(screen.getByRole("combobox", { name: /^status$/i })).getByRole("option", {
        name: "waiting-on-vendor",
      }),
    ).toBeInTheDocument()
  })

  it("a failed comment post shows an error and keeps the draft", async () => {
    const user = userEvent.setup()
    server.use(
      http.post("/api/tickets/7/comments", () =>
        HttpResponse.json({ detail: "unknown actor" }, { status: 400 }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login", timeline: [] })),
    )
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    await user.type(screen.getByRole("textbox", { name: "Comment" }), "Looks good")
    await user.click(screen.getByRole("button", { name: /post comment/i }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent?.trim()).not.toBe("")
    expect(screen.getByRole("textbox", { name: "Comment" })).toHaveValue("Looks good")
  })

  it("focus returns to the comment box after posting", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", timeline: [] }),
    )
    server.use(...ticket.handlers)
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    await user.type(screen.getByRole("textbox", { name: "Comment" }), "Looks good")
    await user.click(screen.getByRole("button", { name: /post comment/i }))

    // Post completed and the form reset...
    await waitFor(() => expect(ticket.commentRequests).toHaveLength(1))
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Comment" })).toHaveValue(""))
    // ...and the keyboard user is back in the box, ready for the next comment.
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Comment" })).toHaveFocus())
  })

  // A background refetch (window focus, invalidation after another mutation, polling) is
  // simulated by invalidating the detail query on the test's QueryClient — the same code path
  // react-query's refetchOnWindowFocus takes, without relying on jsdom visibility events.
  it("status select follows the ticket when a background refetch changes the status", async () => {
    const ticket = statefulTicketDetail(
      makeTicketDetail({ id: 7, title: "Fix login", status: "blocked", timeline: [] }),
    )
    server.use(...ticket.handlers)
    const { queryClient } = renderWithProviders(
      <Routes>
        <Route path="/tickets/:id" element={<TicketDetailPage />} />
      </Routes>,
      { route: "/tickets/7" },
    )

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    // Options arrive from /api/statuses separately, so wait for the select to settle on "blocked".
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: /^status$/i })).toHaveValue("blocked"),
    )

    // A Claude session moves the ticket on; the page refetches.
    ticket.setStatus("planning", "starting work")
    await queryClient.invalidateQueries({ queryKey: ["tickets", "detail", 7] })

    expect(
      await screen.findByText("planning", { selector: "[data-slot='badge']" }),
    ).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: /^status$/i })).toHaveValue("planning"),
    )
  })

  // Empty-timeline convention: the text "No activity yet." replaces (or accompanies an empty)
  // Timeline list when the ticket has no entries.
  it("shows an empty timeline message when there is no activity", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login", timeline: [] })))
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(await screen.findByText("No activity yet.")).toBeInTheDocument()

    const timeline = screen.queryByRole("list", { name: /timeline/i })
    if (timeline !== null) expect(within(timeline).queryAllByRole("listitem")).toHaveLength(0)
  })

  // Parent/child convention: a sub-ticket says "Sub-ticket of <parent title>" above the
  // heading; a parent lists its children in a "Sub-tickets" list. Both link to the detail
  // page of the other ticket. A ticket with neither shows no sub-ticket UI at all.
  it("links to the parent when the ticket is a sub-ticket", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Write the migration",
          parent_id: 3,
          parent: { id: 3, title: "Ship auth" },
        }),
      ),
    )
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Write the migration" })
    expect(screen.getByText(/sub-ticket of/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Ship auth" })).toHaveAttribute(
      "href",
      "/tickets/3",
    )
    expect(screen.queryByRole("list", { name: /sub-tickets/i })).not.toBeInTheDocument()
  })

  it("lists the sub-tickets with their status and flags them when they need human eyes", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 3,
          title: "Ship auth",
          children: [
            makeTicket({ id: 7, title: "Write the migration", status: "blocked" }),
            makeTicket({ id: 8, title: "Wire the frontend", needs_human_eyes: true }),
          ],
        }),
      ),
    )
    renderDetail(3)

    await screen.findByRole("heading", { level: 1, name: "Ship auth" })
    const subTickets = screen.getByRole("list", { name: /sub-tickets/i })
    const rows = within(subTickets).getAllByRole("listitem")
    expect(rows).toHaveLength(2)

    expect(within(rows[0]).getByRole("link", { name: "Write the migration" })).toHaveAttribute(
      "href",
      "/tickets/7",
    )
    expect(within(rows[0]).getByText("blocked")).toBeInTheDocument()
    expect(within(rows[0]).queryByLabelText(/needs human eyes/i)).not.toBeInTheDocument()
    expect(within(rows[1]).getByLabelText(/needs human eyes/i)).toBeInTheDocument()
    expect(screen.queryByText(/sub-ticket of/i)).not.toBeInTheDocument()
  })

  it("shows no sub-ticket UI for a standalone ticket", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetail(7)

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.queryByText(/sub-ticket of/i)).not.toBeInTheDocument()
    expect(screen.queryByRole("list", { name: /sub-tickets/i })).not.toBeInTheDocument()
  })

  // The two lists a session can be asked about share a tab, questions first; what each section
  // does is tested beside its component.
  it("shows the questions then the requirements on their own tab", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetail(7, "questions")

    const questions = await screen.findByRole("region", { name: "Questions" })
    const requirements = screen.getByRole("region", { name: "Requirements" })
    expect(
      questions.compareDocumentPosition(requirements) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(screen.queryByRole("region", { name: "Tasks" })).toBeNull()
    expect(screen.queryByRole("region", { name: "Timeline" })).toBeNull()
  })
})

// Tasks convention: a "Tasks" section with <ul aria-label="Tasks">, one <li data-state=...
// data-blocked=...> per task, oldest first. Each row shows the title (a button that toggles the
// task's history), a state chip, a "blocked" badge when `blocked_by` is non-empty, and a
// <select aria-label="State of <title>"> for the human to change the state. "No tasks yet."
// replaces the list when empty. The add form is a textbox "New task", an optional multi-select
// "Depends on" (only when the ticket already has tasks) and a button "Add task".
describe("TicketDetailPage tasks", () => {
  beforeEach(() => {
    server.use(statusesHandler())
  })

  it("lists the tasks with their state, dependencies and blocked badge", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Ship tasks",
          tasks: [
            makeTask({ id: 1, ticket_id: 7, title: "Write the migration", state: "in_progress" }),
            makeTask({
              id: 2,
              ticket_id: 7,
              title: "Expose the API",
              depends_on: [1],
              blocked_by: [1],
            }),
            makeTask({ id: 3, ticket_id: 7, title: "Write docs", state: "done" }),
          ],
        }),
      ),
    )
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Ship tasks" })
    const list = screen.getByRole("list", { name: /^tasks$/i })
    const rows = within(list).getAllByRole("listitem")
    expect(rows).toHaveLength(3)

    expect(rows[0]).toHaveAttribute("data-state", "in_progress")
    expect(rows[0]).toHaveAttribute("data-blocked", "false")
    expect(within(rows[0]!).getByText("in progress", { selector: "[data-slot='badge']" })).toBeVisible()
    expect(within(rows[0]!).queryByText("blocked")).toBeNull()

    expect(rows[1]).toHaveAttribute("data-blocked", "true")
    expect(within(rows[1]!).getByText("blocked", { selector: "[data-slot='badge']" })).toBeVisible()
    expect(rows[1]).toHaveTextContent(/depends on:\s*Write the migration/i)

    expect(rows[2]).toHaveAttribute("data-state", "done")
    expect(within(rows[2]!).getByRole("combobox", { name: "State of Write docs" })).toHaveValue("done")
    expect(screen.queryByText("No tasks yet.")).toBeNull()
  })

  it("shows an empty message and no dependency picker when the ticket has no tasks", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByText("No tasks yet.")).toBeInTheDocument()
    expect(screen.queryByRole("list", { name: /^tasks$/i })).toBeNull()
    expect(screen.getByRole("textbox", { name: /new task/i })).toBeInTheDocument()
    expect(screen.queryByRole("listbox", { name: /depends on/i })).toBeNull()
  })

  it('human can add a task with dependencies; request carries {title, depends_on, actor_session_id:"human"} and the list refreshes', async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Ship tasks",
        tasks: [makeTask({ id: 1, ticket_id: 7, title: "Write the migration" })],
      }),
    )
    server.use(...ticket.handlers)
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Ship tasks" })
    await user.type(screen.getByRole("textbox", { name: /new task/i }), "Expose the API")
    await user.selectOptions(screen.getByRole("listbox", { name: /depends on/i }), "1")
    await user.click(screen.getByRole("button", { name: /add task/i }))

    await waitFor(() =>
      expect(ticket.taskRequests).toEqual([
        { title: "Expose the API", depends_on: [1], actor_session_id: "human" },
      ]),
    )

    const list = await screen.findByRole("list", { name: /^tasks$/i })
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(2))
    const [, added] = within(list).getAllByRole("listitem")
    expect(added).toHaveTextContent("Expose the API")
    expect(added).toHaveAttribute("data-blocked", "true")
    expect(screen.getByRole("textbox", { name: /new task/i })).toHaveValue("")
  })

  it("human can change a task's state; dependents unblock when it is done", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Ship tasks",
        tasks: [
          makeTask({ id: 1, ticket_id: 7, title: "Write the migration" }),
          makeTask({ id: 2, ticket_id: 7, title: "Expose the API", depends_on: [1], blocked_by: [1] }),
        ],
      }),
    )
    server.use(...ticket.handlers)
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Ship tasks" })
    await user.selectOptions(
      screen.getByRole("combobox", { name: "State of Write the migration" }),
      "done",
    )

    await waitFor(() =>
      expect(ticket.taskStateRequests).toEqual([
        { taskId: 1, body: { state: "done", actor_session_id: "human" } },
      ]),
    )
    const list = screen.getByRole("list", { name: /^tasks$/i })
    await waitFor(() => {
      const [first, second] = within(list).getAllByRole("listitem")
      expect(first).toHaveAttribute("data-state", "done")
      expect(second).toHaveAttribute("data-blocked", "false")
    })
  })

  // History convention: clicking the task title toggles an <ol aria-label="History of <title>">
  // loaded from GET /api/tasks/:id, one <li data-kind=...> per entry with the actor in
  // data-slot="history-actor", the body, and the reason when present. "No changes yet." when empty.
  it("expanding a task loads and shows its history", async () => {
    const user = userEvent.setup()
    const requests = recordRequests()
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Ship tasks",
        tasks: [makeTask({ id: 1, ticket_id: 7, title: "Write the migration", state: "done" })],
      }),
    )
    ticket.seedTaskHistory(1, [
      makeTaskHistoryEntry({
        id: 1,
        body: "cool-willow changed state from todo to in_progress",
        reason: "starting",
        created_at: "2026-09-12T10:00:00Z",
      }),
      makeTaskHistoryEntry({
        id: 2,
        actor: HUMAN_ACTOR,
        body: "human changed state from in_progress to done",
        from_state: "in_progress",
        to_state: "done",
        created_at: "2026-09-12T10:05:00Z",
      }),
    ])
    server.use(...ticket.handlers)
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Ship tasks" })
    expect(requests).not.toContain("/api/tasks/1")
    expect(screen.queryByRole("list", { name: /history of/i })).toBeNull()

    await user.click(screen.getByRole("button", { name: /write the migration/i }))

    const history = await screen.findByRole("list", { name: "History of Write the migration" })
    const items = within(history).getAllByRole("listitem")
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveAttribute("data-kind", "state_change")
    expect(items[0]).toHaveTextContent("cool-willow changed state from todo to in_progress")
    expect(within(items[0]!).getByText("starting")).toBeVisible()
    expect(within(items[1]!).getByText("human", { selector: "[data-slot='history-actor']" })).toBeVisible()

    await user.click(screen.getByRole("button", { name: /write the migration/i }))
    expect(screen.queryByRole("list", { name: /history of/i })).toBeNull()
  })

  it("a failed task add shows an error and keeps the draft", async () => {
    const user = userEvent.setup()
    server.use(
      http.post("/api/tickets/7/tasks", () =>
        HttpResponse.json({ detail: "unknown actor" }, { status: 400 }),
      ),
      ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })),
    )
    renderDetail(7, "tasks")

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    await user.type(screen.getByRole("textbox", { name: /new task/i }), "Expose the API")
    await user.click(screen.getByRole("button", { name: /add task/i }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent?.trim()).not.toBe("")
    expect(screen.getByRole("textbox", { name: /new task/i })).toHaveValue("Expose the API")
  })
})

// Automations convention: an "Automations" section (heading level 2) with one row (a listitem)
// per automation: "Ticket brief", then "PR comment triage" and "Diff explanations". The brief
// has no schedule, so its row has no checkbox and no cron, only its Run now. Each of the other
// two has a checkbox labelled by its name (checked means its schedule is on; every schedule
// starts off), and a monospace textbox named "Cron schedule for {label}" holding its cron
// expression, editable on or off. Ticking the box PATCHes /api/tickets/{id}/automations at once
// with only `{ [key]: { enabled } }` plus actor_session_id "human". The cron is sent — as
// `{ [key]: { cron } }` — only on Enter or the "Save cron schedule for {label}" button, which is
// enabled only while the text differs from the saved expression. A 422 shows its reason (the
// first `detail[].msg`, less pydantic's "Value error, ") as an alert under the field, which is
// marked invalid and described by it. A schedule that is on lists its `next_runs` as
// "Next run at <time>", one per line, in a list named "Next runs of {label}" — the Eastern
// time of day, with the date only when it is not today in Eastern; one that is off says "Off".
// The ticket is re-read two seconds after the soonest next run of either schedule passes.
describe("TicketDetailPage automations", () => {
  // 4:42 PM EST on Dec 1, so 5 and 6 PM are today and 9 AM is tomorrow.
  const NOW = new Date("2026-12-01T21:42:00Z")
  const TODAY_5PM = "2026-12-01T22:00:00Z"
  const TODAY_6PM = "2026-12-01T23:00:00Z"
  const TOMORROW_9AM = "2026-12-02T14:00:00Z"

  beforeEach(() => {
    server.use(statusesHandler())
    vi.setSystemTime(NOW)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  async function automationsSection() {
    return screen.findByRole("region", { name: "Automations" })
  }

  async function scheduleRow(label: string) {
    const section = await automationsSection()
    return within(section).getByRole("checkbox", { name: label }).closest("li")!
  }

  function nextRunLines(row: HTMLElement) {
    const list = within(row).queryByRole("list", { name: /^next runs of/i })
    return list === null ? [] : within(list).getAllByRole("listitem").map((item) => item.textContent)
  }

  it("shows both schedules off at their default expressions, and the brief with no schedule", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetail(7, "settings")

    const section = await automationsSection()
    expect(within(section).getAllByRole("checkbox")).toHaveLength(2)
    for (const [label, cron] of [
      ["PR comment triage", "*/10 * * * *"],
      ["Diff explanations", "0 * * * *"],
    ] as const) {
      const row = await scheduleRow(label)
      expect(within(row).getByRole("checkbox", { name: label })).not.toBeChecked()
      expect(within(row).getByRole("textbox", { name: `Cron schedule for ${label}` })).toHaveValue(cron)
      expect(row).toHaveTextContent(/\boff\b/i)
      expect(nextRunLines(row)).toEqual([])
      expect(row).not.toHaveTextContent(/next run at/i)
    }

    const briefRow = within(section).getByRole("button", { name: "Run Ticket brief now" }).closest("li")!
    expect(briefRow).toHaveTextContent("Ticket brief")
    expect(briefRow).toHaveTextContent(/only when asked/i)
    expect(within(briefRow).queryByRole("checkbox")).toBeNull()
    expect(within(briefRow).queryByRole("textbox")).toBeNull()
  })

  it("lists a schedule's next three runs in Eastern time, dating only the ones not today", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          automations: makeAutomations({
            pr_triage: { enabled: true, next_runs: [TODAY_5PM, TODAY_6PM, TOMORROW_9AM] },
          }),
        }),
      ),
    )
    renderDetail(7, "settings")

    const row = await scheduleRow("PR comment triage")
    expect(within(row).getByRole("checkbox", { name: "PR comment triage" })).toBeChecked()
    expect(nextRunLines(row)).toEqual([
      "Next run at 5:00 PM EST",
      "Next run at 6:00 PM EST",
      "Next run at Dec 2, 9:00 AM EST",
    ])
    expect(within(row).getByText("5:00 PM EST")).toHaveAttribute("dateTime", TODAY_5PM)
    // The schedule that is off lists nothing.
    expect(nextRunLines(await scheduleRow("Diff explanations"))).toEqual([])
  })

  it('ticking a schedule turns it on with only `enabled`, as "human", and lists its next runs', async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }), {
      nextRuns: () => [TODAY_5PM, TODAY_6PM, TOMORROW_9AM],
    })
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await scheduleRow("Diff explanations")
    await user.click(within(row).getByRole("checkbox", { name: "Diff explanations" }))

    await waitFor(() => expect(ticket.automationRequests).toHaveLength(1))
    expect(ticket.automationRequests[0]).toEqual({
      explain_diff: { enabled: true },
      actor_session_id: "human",
    })
    await waitFor(() => expect(nextRunLines(row)).toHaveLength(3))
    expect(nextRunLines(row)[0]).toBe("Next run at 5:00 PM EST")
    expect(within(row).getByRole("checkbox", { name: "Diff explanations" })).toBeChecked()
    expect(within(await scheduleRow("PR comment triage")).getByRole("checkbox")).not.toBeChecked()
    // The change is recorded on the timeline, on the Ticket tab.
    await user.click(screen.getByRole("tab", { name: "Ticket" }))
    const timeline = await screen.findByRole("list", { name: /timeline/i })
    const [event] = within(timeline).getAllByRole("listitem")
    expect(event).toHaveAttribute("data-kind", "field_change")
    expect(event).toHaveTextContent("human turned on diff explanations (0 * * * *)")
  })

  it("unticking a schedule turns it off, and its next runs go with it", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Fix login",
        automations: makeAutomations({
          pr_triage: { enabled: true, next_runs: [TODAY_5PM, TODAY_6PM, TOMORROW_9AM] },
        }),
      }),
    )
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await scheduleRow("PR comment triage")
    expect(nextRunLines(row)).toHaveLength(3)
    await user.click(within(row).getByRole("checkbox", { name: "PR comment triage" }))

    await waitFor(() =>
      expect(within(row).getByRole("checkbox", { name: "PR comment triage" })).not.toBeChecked(),
    )
    expect(ticket.automationRequests).toEqual([
      { pr_triage: { enabled: false }, actor_session_id: "human" },
    ])
    expect(nextRunLines(row)).toEqual([])
    expect(row).not.toHaveTextContent(/next run at/i)
    expect(row).toHaveTextContent(/\boff\b/i)
  })

  it("saves a cron only when asked — Save or Enter — and only once it differs from the saved one", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await scheduleRow("PR comment triage")
    const field = within(row).getByRole("textbox", { name: "Cron schedule for PR comment triage" })
    const save = within(row).getByRole("button", { name: "Save cron schedule for PR comment triage" })
    expect(save).toBeDisabled()

    // Typing sends nothing, and typing the saved expression back is not a change.
    await user.clear(field)
    await user.type(field, "*/5 * * * *")
    expect(save).toBeEnabled()
    await user.clear(field)
    await user.type(field, "*/10 * * * *")
    expect(save).toBeDisabled()
    expect(ticket.automationRequests).toEqual([])

    // The schedule is off, and its expression can be changed all the same.
    await user.clear(field)
    await user.type(field, "*/5 * * * *")
    await user.click(save)
    await waitFor(() => expect(ticket.automationRequests).toHaveLength(1))
    expect(ticket.automationRequests[0]).toEqual({
      pr_triage: { cron: "*/5 * * * *" },
      actor_session_id: "human",
    })
    await waitFor(() => expect(save).toBeDisabled())
    expect(field).toHaveValue("*/5 * * * *")
    expect(within(row).getByRole("checkbox", { name: "PR comment triage" })).not.toBeChecked()

    await user.clear(field)
    await user.type(field, "0 9 * * 1-5{Enter}")
    await waitFor(() => expect(ticket.automationRequests).toHaveLength(2))
    expect(ticket.automationRequests[1]).toEqual({
      pr_triage: { cron: "0 9 * * 1-5" },
      actor_session_id: "human",
    })
    await waitFor(() => expect(save).toBeDisabled())
    // Enter on an unchanged field sends nothing more.
    await user.type(field, "{Enter}")
    expect(ticket.automationRequests).toHaveLength(2)
    expect(ticket.current().automations.explain_diff.cron).toBe("0 * * * *")
  })

  it("shows the backend's reason for refusing a cron under the field, and keeps what was typed", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }), {
      answerCron: (_automation, cron) => (cron.startsWith("61") ? { refuse: "bad minute" } : undefined),
    })
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await scheduleRow("Diff explanations")
    const field = within(row).getByRole("textbox", { name: "Cron schedule for Diff explanations" })
    await user.clear(field)
    await user.type(field, "61 * * * *{Enter}")

    const alert = await within(row).findByRole("alert")
    expect(alert).toHaveTextContent(/^bad minute$/)
    expect(field).toHaveAttribute("aria-invalid", "true")
    expect(field.getAttribute("aria-describedby")?.split(" ")).toContain(alert.id)
    expect(field).toHaveValue("61 * * * *")
    // Nothing was saved, so the typed text still differs from the schedule and can be retried.
    expect(
      within(row).getByRole("button", { name: "Save cron schedule for Diff explanations" }),
    ).toBeEnabled()
    expect(ticket.current().automations.explain_diff.cron).toBe("0 * * * *")

    // Fixed and saved again, the reason goes.
    await user.clear(field)
    await user.type(field, "30 * * * *{Enter}")
    await waitFor(() => expect(within(row).queryByRole("alert")).toBeNull())
    expect(field).not.toHaveAttribute("aria-invalid")
    expect(ticket.current().automations.explain_diff.cron).toBe("30 * * * *")
  })

  it("re-reads the ticket a moment after the soonest next run passes, so the list moves on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
    // What the backend would answer, as the clock passes 5 PM.
    let triageRuns = [TODAY_5PM, TODAY_6PM, TOMORROW_9AM]
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Fix login",
        automations: makeAutomations({ pr_triage: { enabled: true }, explain_diff: { enabled: true } }),
      }),
      {
        nextRuns: (automation) =>
          automation === "pr_triage"
            ? triageRuns
            : ["2026-12-02T00:00:00Z", "2026-12-02T01:00:00Z", "2026-12-02T02:00:00Z"],
      },
    )
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await scheduleRow("PR comment triage")
    expect(nextRunLines(row)[0]).toBe("Next run at 5:00 PM EST")
    expect(ticket.detailReads()).toBe(1)

    // Up to 5 PM the list is still true, so nothing is asked.
    await act(() => vi.advanceTimersByTimeAsync(18 * 60 * 1000 - 1000))
    expect(ticket.detailReads()).toBe(1)

    triageRuns = [TODAY_6PM, TOMORROW_9AM, "2026-12-02T15:00:00Z"]
    await act(() => vi.advanceTimersByTimeAsync(4000))

    await waitFor(() => expect(nextRunLines(row)[0]).toBe("Next run at 6:00 PM EST"))
    expect(ticket.detailReads()).toBe(2)
    expect(nextRunLines(row)).toEqual([
      "Next run at 6:00 PM EST",
      "Next run at Dec 2, 9:00 AM EST",
      "Next run at Dec 2, 10:00 AM EST",
    ])
  })

  it("waits for nothing when every schedule is off", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    await scheduleRow("PR comment triage")
    await act(() => vi.advanceTimersByTimeAsync(3 * 60 * 60 * 1000))
    expect(ticket.detailReads()).toBe(1)
  })

  it("stops waiting for the next run once the section is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const ticket = statefulTicketDetail(
      makeTicketDetail({
        id: 7,
        title: "Fix login",
        automations: makeAutomations({ pr_triage: { enabled: true } }),
      }),
      { nextRuns: () => [TODAY_5PM, TODAY_6PM, TOMORROW_9AM] },
    )
    server.use(...ticket.handlers)
    // The ticket query stays in use after the section goes, so a timer left behind would still
    // be able to make it refetch: only clearing the timer keeps the count at one.
    function Harness() {
      const { data } = useTicket(7)
      const [shown, setShown] = useState(true)
      return (
        <>
          <button type="button" onClick={() => setShown(false)}>
            Hide
          </button>
          {shown && data !== undefined && <TicketAutomations ticket={data} />}
        </>
      )
    }
    renderWithProviders(<Harness />)

    await scheduleRow("PR comment triage")
    await user.click(screen.getByRole("button", { name: "Hide" }))
    expect(screen.queryByRole("region", { name: "Automations" })).toBeNull()

    await act(() => vi.advanceTimersByTimeAsync(60 * 60 * 1000))
    expect(ticket.detailReads()).toBe(1)
  })
})

// Run-now convention: each automation's row (a listitem in the "Automations" region) has a
// button named "Run {label} now" reading "Run now". Pressing it POSTs
// /api/tickets/{id}/automations/{automation}/run with no body — whether or not a schedule is on,
// and for the brief, which has none — and the answer (the ticket, with the run in flight) makes the button read "Running…" and
// disabled. The ticket is polled while a run is in flight; when it ends the row says "Last run
// {when} · {summary}", and anything that went wrong (`problems`, or `error` for a run that
// failed) is shown as an alert in that row. A refused run shows the backend's `detail` there too.
//
// Latest explanation convention: when `latest_explanation` is not null, the "Diff explanations"
// row has a link named "View latest explanation" to /api/tickets/{id}/explanation (new tab), and
// says when it ran and on which commit — the short sha, linking to that commit on the PR.
describe("TicketDetailPage run automation now", () => {
  beforeEach(() => {
    server.use(statusesHandler())
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  // Found by its Run now button, which every row has; the brief has no checkbox to go by.
  async function automationRow(label: string) {
    const section = await screen.findByRole("region", { name: "Automations" })
    return within(section).getByRole("button", { name: `Run ${label} now` }).closest("li")!
  }

  it("offers a Run now button for every automation, and none has run yet", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetail(7, "settings")

    const section = await screen.findByRole("region", { name: "Automations" })
    for (const label of ["Ticket brief", "PR comment triage", "Diff explanations"]) {
      const button = within(section).getByRole("button", { name: `Run ${label} now` })
      expect(button).toBeEnabled()
      expect(button).toHaveTextContent("Run now")
    }
    expect(section).not.toHaveTextContent(/last run/i)
    expect(within(section).queryByRole("link", { name: /latest explanation/i })).toBeNull()
  })

  it("runs the brief, which has no schedule, reads Running, then says how it ended", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await automationRow("Ticket brief")
    expect(screen.queryByRole("link", { name: /open brief/i })).toBeNull()
    await user.click(within(row).getByRole("button", { name: "Run Ticket brief now" }))

    await waitFor(() =>
      expect(within(row).getByRole("button", { name: "Run Ticket brief now" })).toBeDisabled(),
    )
    expect(within(row).getByRole("button", { name: "Run Ticket brief now" })).toHaveTextContent(
      "Running…",
    )
    expect(ticket.runRequests).toEqual(["ticket_brief"])
    // Only the row that was pressed is running.
    expect(screen.getByRole("button", { name: "Run PR comment triage now" })).toBeEnabled()

    // The worker finishes on its own; the ticket is polled, so the next poll shows it.
    ticket.finishRun(
      "ticket_brief",
      { summary: "1 brief" },
      { brief: { md_path: "/briefs/CON-7.md", html_path: "/briefs/CON-7.html" } },
    )
    await act(() => vi.advanceTimersByTimeAsync(5000))

    await waitFor(() => expect(row).toHaveTextContent(/last run .* · 1 brief/i))
    expect(within(row).getByRole("button", { name: "Run Ticket brief now" })).toBeEnabled()
    expect(within(row).getByRole("button", { name: "Run Ticket brief now" })).toHaveTextContent(
      "Run now",
    )
    expect(within(row).queryByRole("alert")).toBeNull()
    // What the run produced arrived with the same poll.
    expect(screen.getByRole("link", { name: /open brief/i })).toBeInTheDocument()
  })

  it("shows what went wrong during a run that finished, in the row that ran it", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          automation_runs: {
            ticket_brief: makeAutomationRun({
              status: "finished",
              finished_at: "2026-09-13T12:05:00Z",
              problems: ["Brief for CON-7 failed: exited 1: credit balance too low"],
            }),
            pr_triage: null,
            explain_diff: makeAutomationRun({
              status: "failed",
              finished_at: "2026-09-13T12:05:00Z",
              error: "Worker process 4243 is gone; the run was abandoned.",
            }),
          },
        }),
      ),
    )
    renderDetail(7, "settings")

    const briefRow = await automationRow("Ticket brief")
    expect(within(briefRow).getByRole("alert")).toHaveTextContent(
      "Brief for CON-7 failed: exited 1: credit balance too low",
    )
    expect(within(briefRow).getByRole("button", { name: "Run Ticket brief now" })).toBeEnabled()

    const explainRow = await automationRow("Diff explanations")
    expect(explainRow).toHaveTextContent(/last run failed/i)
    expect(within(explainRow).getByRole("alert")).toHaveTextContent(
      "Worker process 4243 is gone; the run was abandoned.",
    )
    expect(within(await automationRow("PR comment triage")).queryByRole("alert")).toBeNull()
  })

  // Run session convention: under a row's Run now button, each session the last run started
  // that has a directory reads as `cd <directory> && claude --resume <session_id>` in a
  // <code>, followed by a "Resume session <name>" button that copies that same command.
  it("shows the command that opens the session a running run started, and copies it", async () => {
    const user = userEvent.setup()
    const directory = "/home/brendon/Documents/work/Jobs/avantos/code/worktrees/0_main"
    const command = `cd ${directory} && claude --resume sess-run-1`
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          automation_runs: {
            ticket_brief: null,
            pr_triage: makeAutomationRun({
              sessions: [{ session_id: "sess-run-1", name: "calm-heron", directory }],
            }),
            explain_diff: null,
          },
        }),
      ),
    )
    renderDetail(7, "settings")

    const row = await automationRow("PR comment triage")
    const shown = within(row).getByText(command)
    expect(shown.tagName).toBe("CODE")

    await user.click(within(row).getByRole("button", { name: "Resume session calm-heron" }))
    expect(await navigator.clipboard.readText()).toBe(command)
    // The other rows' runs have not started a session.
    expect(await automationRow("Ticket brief")).not.toHaveTextContent(/claude --resume/)
  })

  it("shows no command until the worker has started a session, then shows it on the next poll", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await automationRow("Ticket brief")
    await user.click(within(row).getByRole("button", { name: "Run Ticket brief now" }))
    await waitFor(() =>
      expect(within(row).getByRole("button", { name: "Run Ticket brief now" })).toBeDisabled(),
    )
    expect(row).not.toHaveTextContent(/claude --resume/)
    expect(within(row).queryByRole("button", { name: /resume session/i })).toBeNull()

    ticket.startRunSession("ticket_brief", {
      session_id: "sess-brief-1",
      name: "brave-otter",
      directory: "/home/dev/app",
    })
    await act(() => vi.advanceTimersByTimeAsync(5000))

    expect(
      await within(row).findByText("cd /home/dev/app && claude --resume sess-brief-1"),
    ).toBeInTheDocument()

    // The command stays once the run has ended: the transcript is how its work is read.
    ticket.finishRun("ticket_brief", { summary: "1 brief" })
    await act(() => vi.advanceTimersByTimeAsync(5000))
    await waitFor(() => expect(row).toHaveTextContent(/last run .* · 1 brief/i))
    expect(within(row).getByText("cd /home/dev/app && claude --resume sess-brief-1")).toBeVisible()
  })

  it("shows no command for a run that ended without starting a session", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          automation_runs: {
            ticket_brief: null,
            pr_triage: makeAutomationRun({
              status: "finished",
              finished_at: "2026-09-13T12:05:00Z",
              summary: "nothing to triage",
              sessions: [],
            }),
            explain_diff: null,
          },
        }),
      ),
    )
    renderDetail(7, "settings")

    const row = await automationRow("PR comment triage")
    expect(row).toHaveTextContent(/last run .* · nothing to triage/i)
    expect(row).not.toHaveTextContent(/claude --resume/)
    expect(within(row).queryByRole("button", { name: /resume session/i })).toBeNull()
  })

  it("shows one command per session of a finished run, skipping a session with no directory", async () => {
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          automation_runs: {
            ticket_brief: null,
            pr_triage: null,
            explain_diff: makeAutomationRun({
              status: "finished",
              finished_at: "2026-09-13T12:05:00Z",
              sessions: [
                { session_id: "sess-pr-41", name: "cool-willow", directory: "/home/dev/wt-41" },
                { session_id: "sess-nowhere", name: "lost-lark", directory: null },
                { session_id: "sess-pr-42", name: "brave-otter", directory: "/home/dev/wt-42" },
              ],
            }),
          },
        }),
      ),
    )
    renderDetail(7, "settings")

    const row = await automationRow("Diff explanations")
    const commands = within(row)
      .getAllByText(/claude --resume/)
      .map((element) => element.textContent)
    expect(commands).toEqual([
      "cd /home/dev/wt-41 && claude --resume sess-pr-41",
      "cd /home/dev/wt-42 && claude --resume sess-pr-42",
    ])
    expect(within(row).getByRole("button", { name: "Resume session cool-willow" })).toBeVisible()
    expect(within(row).getByRole("button", { name: "Resume session brave-otter" })).toBeVisible()
    expect(within(row).queryByRole("button", { name: "Resume session lost-lark" })).toBeNull()
    expect(row).not.toHaveTextContent("sess-nowhere")
  })

  it("shows the backend's reason when a run is refused, and nothing starts", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, title: "Fix login" }), {
      refuseRun: () => "This ticket has no open pull request to triage.",
    })
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const row = await automationRow("PR comment triage")
    await user.click(within(row).getByRole("button", { name: "Run PR comment triage now" }))

    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "This ticket has no open pull request to triage.",
    )
    expect(ticket.runRequests).toEqual(["pr_triage"])
    expect(within(row).getByRole("button", { name: "Run PR comment triage now" })).toBeEnabled()
    expect(within(row).getByRole("button", { name: "Run PR comment triage now" })).toHaveTextContent(
      "Run now",
    )
  })

  it("links the ticket's latest diff explanation, with when it ran and on which commit", async () => {
    const headSha = "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c"
    const pullRequestUrl = "https://github.com/mosaic-avantos/avantos/pull/42"
    server.use(
      ticketDetailHandler(
        makeTicketDetail({
          id: 7,
          title: "Fix login",
          latest_explanation: {
            pull_request_id: 101,
            pull_request_number: 42,
            pull_request_url: pullRequestUrl,
            head_sha: headSha,
            explained_at: "2026-09-13T12:05:00Z",
          },
        }),
      ),
    )
    renderDetail(7, "settings")

    const row = await automationRow("Diff explanations")
    const view = within(row).getByRole("link", { name: /view latest explanation/i })
    expect(view).toHaveAttribute("href", "/api/tickets/7/explanation")
    expect(view).toHaveAttribute("target", "_blank")
    expect(view.getAttribute("rel")).toMatch(/\bnoopener\b/)

    const commit = within(row).getByRole("link", { name: "0f1e2d3" })
    expect(commit).toHaveAttribute("href", `${pullRequestUrl}/commits/${headSha}`)
    const ran = within(row).getByText(/^ran /i)
    expect(ran).toHaveTextContent(/ran .* on commit 0f1e2d3 of PR #42/i)
    expect(ran.querySelector("time")).toHaveAttribute("datetime", "2026-09-13T12:05:00Z")
    // Only the explain-diff row has it.
    expect(
      within(await automationRow("Ticket brief")).queryByRole("link", { name: /explanation/i }),
    ).toBeNull()
  })
})


// Brief sections convention: under the brief's Run now, a list named "Sections" with one row
// (a listitem) per tab of the brief — "Background", "Bug report", "API calls", "Next steps" — each
// with a "Run" button named "Run <section> brief now". Pressing it POSTs
// /api/tickets/{id}/brief-sections/{section}/run, and the row reads "Running…" until the run
// ends, then "Last run {when} · {summary}". Once `brief_sections[section]` is set the row has a
// "View" link (named "View <section>") to /api/tickets/{id}/brief-sections/{section}, new tab.
describe("TicketDetailPage brief sections", () => {
  beforeEach(() => {
    server.use(statusesHandler())
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  async function sectionsList() {
    const region = await screen.findByRole("region", { name: "Automations" })
    return within(region).getByRole("list", { name: "Sections" })
  }

  it("offers a Run button per section and no View link until one is written", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, linear_identifier: "CON-7" })))
    renderDetail(7, "settings")

    const list = await sectionsList()
    const rows = within(list).getAllByRole("listitem")
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("Background"),
      expect.stringContaining("Bug report"),
      expect.stringContaining("API calls"),
      expect.stringContaining("Next steps"),
    ])
    for (const label of ["Background", "Bug report", "API calls", "Next steps"]) {
      const button = within(list).getByRole("button", { name: `Run ${label} brief now` })
      expect(button).toBeEnabled()
      expect(button).toHaveTextContent("Run")
    }
    expect(within(list).queryByRole("link")).toBeNull()
  })

  it("runs one section, reads Running, then links the page it wrote", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, linear_identifier: "CON-7" }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const list = await sectionsList()
    const button = within(list).getByRole("button", { name: "Run Bug report brief now" })
    await user.click(button)

    await waitFor(() => expect(button).toBeDisabled())
    expect(button).toHaveTextContent("Running…")
    expect(ticket.briefSectionRequests).toEqual(["brief_bug_report"])
    // Only the section that was pressed is running; the full brief is not.
    expect(within(list).getByRole("button", { name: "Run Background brief now" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Run Ticket brief now" })).toBeEnabled()

    ticket.finishBriefSection(
      "brief_bug_report",
      { summary: "1 brief" },
      {
        brief_sections: {
          ...ticket.current().brief_sections,
          brief_bug_report: { created_at: "2026-09-13T12:10:00Z" },
        },
      },
    )
    await act(() => vi.advanceTimersByTimeAsync(5000))

    const row = button.closest("li")!
    await waitFor(() => expect(row).toHaveTextContent(/last run .* · 1 brief/i))
    expect(button).toBeEnabled()
    const view = within(row).getByRole("link", { name: "View Bug report" })
    expect(view).toHaveAttribute("href", "/api/tickets/7/brief-sections/brief_bug_report")
    expect(view).toHaveAttribute("target", "_blank")
    expect(view).toHaveTextContent("View")
    expect(within(list).getAllByRole("link")).toHaveLength(1)
    // The full brief's own link is a different page.
    expect(screen.queryByRole("link", { name: /open brief/i })).toBeNull()
  })

  it("shows the backend's reason in the row when a section is refused", async () => {
    const user = userEvent.setup()
    const ticket = statefulTicketDetail(makeTicketDetail({ id: 7, linear_identifier: null }))
    server.use(...ticket.handlers)
    renderDetail(7, "settings")

    const list = await sectionsList()
    const button = within(list).getByRole("button", { name: "Run API calls brief now" })
    await user.click(button)

    const row = button.closest("li")!
    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "This ticket has no Linear issue to write a brief section about.",
    )
    expect(ticket.briefSectionRequests).toEqual(["brief_api_calls"])
    expect(button).toBeEnabled()
  })
})

describe("TicketDetailPage custom prompt", () => {
  beforeEach(() => {
    server.use(statusesHandler())
  })

  it("shows the custom prompt section on the Ticket tab, before the status form", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7 })))
    renderDetail(7)

    const prompt = await screen.findByRole("region", { name: "Custom prompt" })
    const status = screen.getByRole("region", { name: "Change status" })
    expect(prompt.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(prompt).getByRole("button", { name: "Start session" })).toBeDisabled()
  })
})

// Tabs convention: below the header, a tab list named "Ticket sections" with "Ticket" (status,
// timeline, comments, and every section without a tab of its own), "Questions & requirements",
// "Settings" (the automations), "Tasks" and "Comment triage". The open tab is in the URL as
// `?tab=questions|settings|tasks|comments`; Ticket, the default, leaves the param off.
describe("TicketDetailPage tabs", () => {
  beforeEach(() => {
    server.use(statusesHandler())
  })

  function renderDetailAt(route: string) {
    return renderWithProviders(
      <>
        <Routes>
          <Route path="/tickets/:id" element={<TicketDetailPage />} />
        </Routes>
        <LocationProbe />
      </>,
      { route },
    )
  }

  it("opens on Ticket, and switches to the comment triage, keeping the choice in the URL", async () => {
    const user = userEvent.setup()
    const requests = recordRequests()
    server.use(
      ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })),
      commentTriageHandler(
        7,
        makeCommentTriage({
          pull_requests: [
            makeTriagePullRequest({
              id: 1,
              number: 12,
              comments: [makeTriageComment({ author: "alice", body: "Make this strict." })],
            }),
          ],
        }),
      ),
    )
    renderDetailAt("/tickets/7")

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByRole("tab", { name: "Ticket" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByRole("region", { name: "Timeline" })).toBeInTheDocument()
    // The comments are read only once their tab is opened.
    expect(requests).not.toContain("/api/tickets/7/comment-triage")

    await user.click(screen.getByRole("tab", { name: "Comment triage" }))

    expect(await screen.findByText("Make this strict.")).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Timeline" })).toBeNull()
    expect(currentLocation().params.get("tab")).toBe("comments")

    await user.click(screen.getByRole("tab", { name: "Ticket" }))
    expect(screen.getByRole("region", { name: "Timeline" })).toBeInTheDocument()
    expect(currentLocation().search).toBe("")
  })

  it("opens the comment triage directly from ?tab=comments", async () => {
    server.use(
      ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })),
      commentTriageHandler(7),
    )
    renderDetailAt("/tickets/7?tab=comments")

    expect(await screen.findByText("No pull requests are linked to this ticket.")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Comment triage" })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("region", { name: "Timeline" })).toBeNull()
  })

  it.each([
    ["Questions & requirements", "questions", "Questions"],
    ["Settings", "settings", "Automations"],
    ["Tasks", "tasks", "Tasks"],
  ])("the %s tab holds its sections, and only those", async (name, param, region) => {
    const user = userEvent.setup()
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetailAt("/tickets/7")

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.queryByRole("region", { name: region })).toBeNull()

    await user.click(screen.getByRole("tab", { name }))

    expect(await screen.findByRole("region", { name: region })).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Timeline" })).toBeNull()
    expect(currentLocation().params.get("tab")).toBe(param)
  })

  it("keeps the status form, timeline, comments, pull requests and custom prompt on the Ticket tab", async () => {
    server.use(ticketDetailHandler(makeTicketDetail({ id: 7, title: "Fix login" })))
    renderDetailAt("/tickets/7")

    await screen.findByRole("heading", { level: 1, name: "Fix login" })
    expect(screen.getByRole("region", { name: "Change status" })).toBeInTheDocument()
    expect(screen.getByRole("region", { name: "Timeline" })).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Comment" })).toBeInTheDocument()
    expect(screen.getByRole("region", { name: "Custom prompt" })).toBeInTheDocument()
    expect(await screen.findByText("No pull requests.")).toBeInTheDocument()
  })
})
