import { http, HttpResponse } from "msw"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router-dom"
import type { components } from "@/api/schema.d.ts"
import { AlertsPage } from "@/pages/AlertsPage"
import {
  alertsHandler,
  cronsSummaryHandler,
  makeAlert,
  makeCronRun,
  recordRequests,
  statefulAlerts,
} from "@/test/handlers"
import { currentLocation, LocationProbe } from "@/test/location"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

type PullRequestItem = components["schemas"]["PullRequestItem"]
type CronsSummary = components["schemas"]["CronsSummary"]

// Layout convention: alerts render in a <table>; each alert is a role="row" (plus one header
// row). Rows are looked up by their accessible name (row text), so a row must contain the
// alert kind and message as visible text.
//
// Kind convention: the kind is shown verbatim, the way status names are elsewhere in this
// app ("needs-help"), so "pr_triaged" reads the same on screen as it does in the API.
//
// Ordering convention: rows appear in exactly the order GET /api/alerts returned them; the
// server sorts newest first (C5.6) and splits visible from hidden, so the page never re-sorts.
//
// Ticket convention: an alert with a `ticket` shows a <Link to={`/tickets/${id}`}> whose
// accessible name contains the ticket title — the only thing a person recognises it by.
//
// Pull-request convention: an alert with a `pull_request` shows an external link named
// "PR #<number>" pointing at the PR on GitHub. `Alert.pull_request` is only `{id, number}`
// (schemas.PullRequestRef), so the url has to come from GET /api/pull-requests, matched on
// the PR id. If the backend ever grows `PullRequestRef.url`, this handler can go away and
// the assertion stays exactly as it is.
//
// Resume convention (F3.5, components/sessions/ResumeSessionButton): an alert whose
// `session` has a directory gets a <button aria-label="Resume session <name>">; a session
// with no directory (a managed run that never had one) gets no button, because there is
// nowhere to cd to.

const GITHUB = "https://github.com/mosaic-avantos/avantos/pull"

/** A `PullRequestItem` as GET /api/pull-requests returns it; only id, number and url matter here. */
function makePullRequest(id: number, number: number): PullRequestItem {
  return {
    id,
    repo: "mosaic-avantos/avantos",
    number,
    url: `${GITHUB}/${number}`,
    title: `Pull request ${number}`,
    branch: `brendonkeirle/con-${number}`,
    head_sha: "0f1e2d3",
    state: "open",
    author: "Brendonk13",
    ticket_id: null,
    comment_count: 0,
    last_triage_session: null,
  }
}

describe("AlertsPage", () => {
  it("lists alerts newest first with kind, message, ticket link, PR link and session resume button", async () => {
    // Ids run 3, 1, 4, 2 while created_at runs newest → oldest: the only order that explains
    // the rows below is "exactly what the server sent".
    const cronError = makeAlert({
      id: 3,
      kind: "cron_error",
      message: "LINEAR_API_KEY is not set, so no tickets were imported",
      // A managed session that ran without a directory: nothing to resume into.
      session: { session_id: "sess-cron", name: "brisk-heron", directory: null },
      created_at: "2026-09-12T11:00:00Z",
    })
    const prTriaged = makeAlert({
      id: 1,
      kind: "pr_triaged",
      message: "PR #42 triaged: 3 comments judged, waiting on a human review",
      ticket: { id: 7, title: "Fix the login redirect" },
      pull_request: { id: 101, number: 42 },
      session: { session_id: "sess-1", name: "cool-willow", directory: "/home/dev/app" },
      created_at: "2026-09-12T10:30:00Z",
    })
    const prUnlinked = makeAlert({
      id: 4,
      kind: "pr_unlinked",
      message: "PR #43 matches no ticket: Bump the flaky timeout",
      pull_request: { id: 102, number: 43 },
      created_at: "2026-09-12T10:00:00Z",
    })
    const newTicket = makeAlert({
      id: 2,
      kind: "new_ticket",
      message: "CON-7 Import Linear issues",
      ticket: { id: 9, title: "Import Linear issues" },
      created_at: "2026-09-11T09:00:00Z",
    })
    server.use(
      alertsHandler([cronError, prTriaged, prUnlinked, newTicket]),
      http.get("/api/pull-requests", () =>
        HttpResponse.json([makePullRequest(101, 42), makePullRequest(102, 43)]),
      ),
    )
    renderWithProviders(<AlertsPage />)

    await screen.findByText(prTriaged.message)

    // Header row + four alert rows, in the server's order, each naming its kind.
    const [, ...alertRows] = screen.getAllByRole("row")
    expect(
      alertRows.map((row) => [
        ["cron_error", "pr_triaged", "pr_unlinked", "new_ticket"].find((kind) =>
          within(row).queryByText(kind),
        ),
        within(row).queryByText(/^(LINEAR_API_KEY|PR #4[23]|CON-7)/)?.textContent,
      ]),
    ).toEqual([
      ["cron_error", cronError.message],
      ["pr_triaged", prTriaged.message],
      ["pr_unlinked", prUnlinked.message],
      ["new_ticket", newTicket.message],
    ])

    // The ticket an alert is about is a link into this app.
    const triagedRow = screen.getByRole("row", { name: /triaged/i })
    expect(
      within(triagedRow).getByRole("link", { name: /Fix the login redirect/i }),
    ).toHaveAttribute("href", "/tickets/7")
    const newTicketRow = screen.getByRole("row", { name: /CON-7/ })
    expect(within(newTicketRow).getByRole("link", { name: /Import Linear issues/i })).toHaveAttribute(
      "href",
      "/tickets/9",
    )

    // The pull request is a link out to GitHub.
    expect(within(triagedRow).getByRole("link", { name: "PR #42" })).toHaveAttribute(
      "href",
      `${GITHUB}/42`,
    )
    const unlinkedRow = screen.getByRole("row", { name: /matches no ticket/i })
    expect(within(unlinkedRow).getByRole("link", { name: "PR #43" })).toHaveAttribute(
      "href",
      `${GITHUB}/43`,
    )

    // Only the alert whose session has a directory can be resumed.
    expect(
      within(triagedRow).getByRole("button", { name: "Resume session cool-willow" }),
    ).toBeInTheDocument()
    expect(screen.getAllByRole("button", { name: /^Resume session/ })).toHaveLength(1)
  })

  // Comment triage convention: a pr_triaged alert with a ticket is clickable anywhere on its
  // row and opens that ticket on its "Comment triage" tab (/tickets/<id>?tab=comments). The
  // message is a real link there too, so the keyboard can reach it. The row's own links and
  // buttons keep their own behaviour, and other kinds of alert are not clickable.
  it("clicking a comment triage alert opens its ticket on the comment triage tab", async () => {
    const user = userEvent.setup()
    const prTriaged = makeAlert({
      id: 1,
      kind: "pr_triaged",
      message: "PR #42 triaged: 3 comments judged, waiting on a human review",
      ticket: { id: 7, title: "Fix the login redirect" },
      pull_request: { id: 101, number: 42 },
    })
    const newTicket = makeAlert({
      id: 2,
      kind: "new_ticket",
      message: "CON-9 Import Linear issues",
      ticket: { id: 9, title: "Import Linear issues" },
    })
    const requests = recordRequests()
    server.use(
      alertsHandler([prTriaged, newTicket]),
      http.get("/api/pull-requests", () => HttpResponse.json([makePullRequest(101, 42)])),
      http.post("/api/alerts/:id/hide", () => HttpResponse.json({ ...prTriaged, hidden_at: "x" })),
    )
    renderWithProviders(
      <>
        <Routes>
          <Route path="/alerts" element={<AlertsPage />} />
          <Route path="/tickets/:id" element={<p>ticket page</p>} />
        </Routes>
        <LocationProbe />
      </>,
      { route: "/alerts" },
    )

    await screen.findByText(prTriaged.message)
    const triagedRow = screen.getByRole("row", { name: /triaged/i })
    expect(within(triagedRow).getByRole("link", { name: prTriaged.message })).toHaveAttribute(
      "href",
      "/tickets/7?tab=comments",
    )

    // A row of another kind is not clickable, and its message is plain text.
    const newTicketRow = screen.getByRole("row", { name: /CON-9/ })
    expect(within(newTicketRow).queryByRole("link", { name: newTicket.message })).toBeNull()
    await user.click(within(newTicketRow).getByText("new_ticket"))
    expect(currentLocation().pathname).toBe("/alerts")

    // The row's own Hide button hides; it does not navigate.
    await user.click(within(triagedRow).getByRole("button", { name: "Hide" }))
    await waitFor(() =>
      expect(requests).toContain("/api/alerts/1/hide"),
    )
    expect(currentLocation().pathname).toBe("/alerts")

    // Anywhere else on the row (here, the kind) opens the ticket's comment triage.
    await user.click(within(triagedRow).getByText("pr_triaged"))
    expect(currentLocation().pathname).toBe("/tickets/7")
    expect(currentLocation().params.get("tab")).toBe("comments")
  })

  // Hide convention: every row in the main view carries a control whose accessible name is
  // "Hide" (scoped per row, so a test finds it with `within(row)`). Clicking it posts to
  // /api/alerts/{id}/hide; the backend moves the alert to the hidden list, so the row leaves
  // the main view once the list is refetched and shows up under "Hidden".
  it("hide moves the alert to the hidden view via POST /api/alerts/{id}/hide", async () => {
    const user = userEvent.setup()
    const requests = recordRequests()
    const unlinked = makeAlert({
      id: 6,
      kind: "pr_unlinked",
      message: "PR #44 matches no ticket: Bump the flaky timeout",
      created_at: "2026-09-12T10:00:00Z",
    })
    const newTicket = makeAlert({
      id: 5,
      kind: "new_ticket",
      message: "CON-8 Import Linear issues",
      created_at: "2026-09-11T09:00:00Z",
    })
    const alerts = statefulAlerts([unlinked, newTicket])
    server.use(...alerts.handlers, http.get("/api/pull-requests", () => HttpResponse.json([])))
    renderWithProviders(<AlertsPage />)

    const row = await screen.findByRole("row", { name: /matches no ticket/i })
    await user.click(within(row).getByRole("button", { name: /^hide$/i }))

    // The hide went to this alert's own endpoint, as a POST.
    await waitFor(() => expect(alerts.hideRequests).toEqual([6]))
    expect(requests).toContain("/api/alerts/6/hide")

    // ...the row leaves the main view, while the alert nobody hid stays.
    await waitFor(() => expect(screen.queryByText(unlinked.message)).toBeNull())
    expect(screen.getByText(newTicket.message)).toBeInTheDocument()

    // ...and the hidden view lists it, with no hide control of its own.
    await user.click(screen.getByRole("button", { name: /^hidden$/i }))
    const hiddenRow = await screen.findByRole("row", { name: /matches no ticket/i })
    expect(within(hiddenRow).queryByRole("button", { name: /^hide$/i })).toBeNull()
    expect(screen.queryByText(newTicket.message)).toBeNull()
  })

  it("mark all viewed keeps every alert listed, bounded by the newest id shown", async () => {
    const user = userEvent.setup()
    // Ids 9 and 4 out of order: the bound must be the max id, not the first row's.
    const older = makeAlert({ id: 4, message: "CON-4 older", created_at: "2026-09-12T11:00:00Z" })
    const newer = makeAlert({ id: 9, message: "CON-9 newer", created_at: "2026-09-11T09:00:00Z" })
    const alerts = statefulAlerts([older, newer])
    server.use(...alerts.handlers, http.get("/api/pull-requests", () => HttpResponse.json([])))
    renderWithProviders(<AlertsPage />)

    await screen.findByText(older.message)
    expect(screen.getAllByRole("img", { name: "Unviewed" })).toHaveLength(2)
    await user.click(screen.getByRole("button", { name: /mark all viewed/i }))

    await waitFor(() => expect(alerts.viewAllRequests).toEqual([9]))
    // The alerts stay on the page; they are just no longer marked unviewed.
    await waitFor(() => expect(screen.queryAllByRole("img", { name: "Unviewed" })).toHaveLength(0))
    expect(screen.getByText(older.message)).toBeInTheDocument()
    expect(screen.getByText(newer.message)).toBeInTheDocument()
    // Nothing left unviewed, so the button goes away.
    expect(screen.queryByRole("button", { name: /mark all viewed/i })).toBeNull()
  })

  it("opens on the hidden log at ?view=hidden and asks the backend for hidden alerts", async () => {
    const hidden = makeAlert({
      id: 3,
      message: "CON-3 long gone",
      viewed_at: "2026-09-12T10:00:00Z",
      hidden_at: "2026-09-12T10:00:00Z",
    })
    const visible = makeAlert({ id: 7, message: "CON-7 still here" })
    const alerts = statefulAlerts([hidden, visible])
    server.use(...alerts.handlers, http.get("/api/pull-requests", () => HttpResponse.json([])))
    renderWithProviders(<AlertsPage />, { route: "/alerts?view=hidden" })

    expect(await screen.findByText(hidden.message)).toBeInTheDocument()
    expect(screen.queryByText(visible.message)).toBeNull()
    expect(screen.getByRole("button", { name: /^hidden$/i })).toHaveAttribute("aria-pressed", "true")
    expect(screen.queryByRole("button", { name: /mark all viewed/i })).toBeNull()
  })

  // Import convention: the alerts page carries the one control that starts an import of new
  // tickets from Linear and pull requests from GitHub, because a new ticket is what raises an
  // alert. The control is a <button> named "Import", and the state of the imports lives beside
  // it in a single role="status" element, so a person (and a test) reads one sentence rather
  // than assembling one:
  //   never run   -> "No imports yet"
  //   not running -> "Last import: finished <relative time of finished_at>"
  //   running     -> "Importing since <relative time of started_at>"
  // The button is disabled while an import is in flight — the backend would only join it, so
  // offering the click would be a lie.
  //
  // Freshness convention: the page polls GET /api/crons/summary while an import is going, but a
  // click must not wait for the next poll — after POST /api/crons/import succeeds the summary is
  // re-read at once, which is why the assertions below hold within the default waitFor window.
  describe("import", () => {
    // Frozen "now" for deterministic relative times, as in SessionsPage.test.tsx.
    const NOW = new Date("2026-09-12T12:00:00Z")

    beforeEach(() => {
      vi.setSystemTime(NOW)
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    it("the import button posts to /api/crons/import and shows importing, then how the last one ended", async () => {
      const user = userEvent.setup()
      const requests = recordRequests()
      const lastRun = makeCronRun({
        id: 11,
        status: "finished",
        trigger: "command",
        summary: "2 tickets imported, 1 pull request found",
        started_at: "2026-09-12T09:55:00Z",
        created_at: "2026-09-12T09:55:00Z",
        finished_at: "2026-09-12T10:00:00Z", // 2 hours before NOW
      })
      const newRun = makeCronRun({
        id: 12,
        status: "running",
        trigger: "api",
        pid: 4242,
        started_at: "2026-09-12T11:30:00Z", // 30 minutes before NOW
        created_at: "2026-09-12T11:30:00Z",
        finished_at: null,
      })
      // The summary the "server" would give right now. POSTing an import changes it, exactly as
      // starting one changes it on the backend, so every later poll sees the import in flight.
      let summary: CronsSummary = { running: false, last_run: lastRun }
      const runRequests: string[] = []
      server.use(
        alertsHandler([]),
        http.get("/api/pull-requests", () => HttpResponse.json([])),
        cronsSummaryHandler(() => summary),
        http.post("/api/crons/import", ({ request }) => {
          runRequests.push(request.method)
          summary = { running: true, last_run: newRun }
          return HttpResponse.json(newRun, { status: 202 })
        }),
      )
      renderWithProviders(<AlertsPage />)

      // Nothing is running: the page says how the last import ended and when, and offers one.
      const status = await screen.findByRole("status")
      await waitFor(() => expect(status).toHaveTextContent(/last import: finished 2 hours ago/i))
      const button = screen.getByRole("button", { name: "Import" })
      expect(button).toBeEnabled()

      await user.click(button)

      // The click asked the backend to start an import — as a POST, to the import endpoint.
      await waitFor(() => expect(runRequests).toEqual(["POST"]))
      expect(requests).toContain("/api/crons/import")

      // ...and with an import in flight the page says so, and stops offering a second one.
      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(/importing since 30 minutes ago/i),
      )
      expect(screen.getByRole("button", { name: "Import" })).toBeDisabled()
    })

    it("says there have been no imports yet, and offers one", async () => {
      server.use(
        alertsHandler([]),
        http.get("/api/pull-requests", () => HttpResponse.json([])),
        cronsSummaryHandler({ running: false, last_run: null }),
      )
      renderWithProviders(<AlertsPage />)

      const status = await screen.findByRole("status")
      await waitFor(() => expect(status).toHaveTextContent("No imports yet"))
      expect(screen.getByRole("button", { name: "Import" })).toBeEnabled()
    })
  })
})
