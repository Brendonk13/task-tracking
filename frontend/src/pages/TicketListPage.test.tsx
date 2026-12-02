import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useParams } from "react-router-dom"
import { TicketListPage } from "@/pages/TicketListPage"
import {
  DEFAULT_WORKTREE_DIRECTORY,
  filterTickets,
  makeAutomations,
  makeTicket,
  recordSearchParams,
  statefulTicketImport,
  statusesHandler,
  summaryHandler,
  ticketsHandler,
  worktreesHandler,
} from "@/test/handlers"
import { currentLocation, LocationProbe } from "@/test/location"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

const fixLogin = makeTicket({ id: 1, title: "Fix login", priority: "urgent", status: "blocked" })
const writeDocs = makeTicket({ id: 2, title: "Write docs", priority: "low", status: null })
const askVendor = makeTicket({
  id: 3,
  title: "Ask vendor",
  priority: "medium",
  status: "needs-help",
  needs_human_eyes: true,
})

// Layout convention: tickets render as cards in a grid, a <ul aria-label="Tickets"> with one
// <li> per ticket holding a role="article". Each card's accessible name is its Linear
// identifier followed by its title ("CON-7 Fix login"), or just the title when the ticket has
// no identifier, and cards are looked up by that name. The page renders exactly one article
// per ticket and none in the empty state.
//
// Identifier convention: a ticket's `linear_identifier` is shown as text on its card; a ticket
// without one shows no identifier and no placeholder.
//
// Status filter convention: a button named "Filter by status" opens a list of
// checkboxes, one per status from GET /api/statuses, labelled with the status name.
//
// Needs-human-eyes convention: a role="switch" named "Needs human eyes"; flagged cards
// contain an alert icon with aria-label "Needs human eyes", unflagged cards do not.
//
// Backlog convention: a role="switch" named "Show backlog", off by default. Off sends
// `backlog=false` so tickets whose Linear issue is in the backlog are hidden; on drops the
// param so every ticket comes back. On is kept in the URL as `show_backlog=true`.
//
// Sort convention: a native <select aria-label="Sort by"> whose option values are the API
// sort fields (created_at, updated_at, priority).
//
// Navigation convention: each card's title is a <Link to={`/tickets/${id}`}> (role link,
// accessible name = the title), and clicking anywhere on the card navigates there too.
//
// URL convention: filter state lives in the URL search params (useSearchParams), keys
// `status` (repeated), `needs_human_eyes`, `sort`, `order`. The first list request after a
// load already carries them, and changing a filter updates the URL.

/** Stand-in for the (not yet built) detail route so navigation has somewhere to land. */
function DetailProbe() {
  const { id } = useParams()
  return <p>detail probe for {id}</p>
}

describe("TicketListPage", () => {
  beforeEach(() => {
    server.use(ticketsHandler([fixLogin, writeDocs]), statusesHandler(), summaryHandler(0))
  })

  it('lists tickets with title, priority and status chip, showing "no status" when null', async () => {
    renderWithProviders(<TicketListPage />)

    await screen.findByText("Fix login")

    const fixLoginCard = screen.getByRole("article", { name: /fix login/i })
    expect(within(fixLoginCard).getByText(/urgent/i)).toBeInTheDocument()
    expect(within(fixLoginCard).getByText("blocked")).toBeInTheDocument()

    const writeDocsCard = screen.getByRole("article", { name: /write docs/i })
    expect(within(writeDocsCard).getByText(/low/i)).toBeInTheDocument()
    expect(within(writeDocsCard).getByText(/no status/i)).toBeInTheDocument()

    // One card per ticket, nothing else.
    expect(screen.getAllByRole("article")).toHaveLength(2)
  })

  it("filtering by status sends status query params and shows only returned tickets", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")
    server.use(ticketsHandler(filterTickets([fixLogin, writeDocs])))
    renderWithProviders(<TicketListPage />)

    // Unfiltered: both tickets are shown.
    await screen.findByText("Write docs")
    expect(screen.getByText("Fix login")).toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: /filter by status/i }))
    await user.click(await screen.findByRole("checkbox", { name: "blocked" }))

    // The request MSW received carries the filter...
    await waitFor(() => expect(queries.at(-1)?.getAll("status")).toEqual(["blocked"]))
    // ...and the list shows only what came back.
    await waitFor(() => expect(screen.queryByText("Write docs")).toBeNull())
    expect(screen.getByText("Fix login")).toBeInTheDocument()
  })

  it("multiple statuses can be selected and are sent as repeated params", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")
    server.use(ticketsHandler(filterTickets([fixLogin, writeDocs, askVendor])))
    renderWithProviders(<TicketListPage />)

    await screen.findByText("Write docs")

    await user.click(screen.getByRole("button", { name: /filter by status/i }))
    await user.click(await screen.findByRole("checkbox", { name: "blocked" }))
    await user.click(screen.getByRole("checkbox", { name: "needs-help" }))

    await waitFor(() => expect(queries.at(-1)?.getAll("status")).toEqual(["blocked", "needs-help"]))
    await waitFor(() => expect(screen.queryByText("Write docs")).toBeNull())
    expect(screen.getByText("Fix login")).toBeInTheDocument()
    expect(screen.getByText("Ask vendor")).toBeInTheDocument()
  })

  it("needs-human-eyes toggle sends needs_human_eyes=true and renders alert styling on cards", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")
    server.use(ticketsHandler(filterTickets([fixLogin, askVendor])))
    renderWithProviders(<TicketListPage />)

    // Before toggling: both cards shown; only the flagged one carries the alert icon.
    await screen.findByText("Fix login")
    const fixLoginCard = screen.getByRole("article", { name: /fix login/i })
    const askVendorCard = screen.getByRole("article", { name: /ask vendor/i })
    expect(within(askVendorCard).getByLabelText(/needs human eyes/i)).toBeInTheDocument()
    expect(within(fixLoginCard).queryByLabelText(/needs human eyes/i)).toBeNull()

    await user.click(screen.getByRole("switch", { name: /needs human eyes/i }))

    await waitFor(() => expect(queries.at(-1)?.get("needs_human_eyes")).toBe("true"))
    await waitFor(() => expect(screen.queryByText("Fix login")).toBeNull())

    const flaggedCard = screen.getByRole("article", { name: /ask vendor/i })
    expect(within(flaggedCard).getByLabelText(/needs human eyes/i)).toBeInTheDocument()
  })

  it("hides backlog tickets by default and the Show backlog toggle brings them back", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")
    const someday = makeTicket({
      id: 4,
      title: "Someday maybe",
      linear_state_name: "Backlog",
      linear_state_type: "backlog",
    })
    server.use(ticketsHandler(filterTickets([fixLogin, someday])))
    renderWithProviders(
      <>
        <TicketListPage />
        <LocationProbe />
      </>,
    )

    // The very first request already asks the backend to leave the backlog out.
    await screen.findByText("Fix login")
    expect(queries[0]?.get("backlog")).toBe("false")
    expect(screen.queryByText("Someday maybe")).toBeNull()
    const toggle = screen.getByRole("switch", { name: /show backlog/i })
    expect(toggle).not.toBeChecked()

    await user.click(toggle)

    await waitFor(() => expect(queries.at(-1)?.has("backlog")).toBe(false))
    expect(await screen.findByText("Someday maybe")).toBeInTheDocument()
    expect(screen.getByText("Fix login")).toBeInTheDocument()
    expect(currentLocation().params.get("show_backlog")).toBe("true")

    await user.click(toggle)

    await waitFor(() => expect(queries.at(-1)?.get("backlog")).toBe("false"))
    await waitFor(() => expect(screen.queryByText("Someday maybe")).toBeNull())
    expect(currentLocation().params.has("show_backlog")).toBe(false)
  })

  it("arriving with show_backlog=true in the URL shows the backlog from the first request", async () => {
    const queries = recordSearchParams("/api/tickets")
    renderWithProviders(<TicketListPage />, { route: "/?show_backlog=true" })

    await waitFor(() => expect(queries.length).toBeGreaterThan(0))
    expect(queries[0]?.has("backlog")).toBe(false)
    expect(screen.getByRole("switch", { name: /show backlog/i })).toBeChecked()
  })

  it("sorting by priority sends sort=priority", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")
    renderWithProviders(<TicketListPage />)

    await screen.findByText("Fix login")

    await user.selectOptions(screen.getByRole("combobox", { name: /sort by/i }), "priority")

    await waitFor(() => {
      const last = queries.at(-1)
      expect(last?.get("sort")).toBe("priority")
      expect(last?.get("order")).toBe("desc")
    })
  })

  it("clicking a ticket card navigates to its detail page", async () => {
    const user = userEvent.setup()
    renderWithProviders(
      <>
        <Routes>
          <Route path="/" element={<TicketListPage />} />
          <Route path="/tickets/:id" element={<DetailProbe />} />
        </Routes>
        <LocationProbe />
      </>,
      { route: "/" },
    )

    await screen.findByText("Fix login")
    expect(currentLocation().pathname).toBe("/")

    // The title is a real link to the detail page...
    const fixLoginCard = screen.getByRole("article", { name: /fix login/i })
    expect(within(fixLoginCard).getByRole("link", { name: "Fix login" })).toHaveAttribute(
      "href",
      "/tickets/1",
    )

    // ...and clicking elsewhere on the card (the priority badge) navigates there as well.
    await user.click(within(fixLoginCard).getByText(/urgent/i))

    expect(await screen.findByText("detail probe for 1")).toBeInTheDocument()
    expect(currentLocation().pathname).toBe("/tickets/1")
    expect(screen.queryByRole("article", { name: /write docs/i })).toBeNull()
  })

  it("filters are reflected in the URL so a reload keeps them", async () => {
    const user = userEvent.setup()
    const queries = recordSearchParams("/api/tickets")

    // (a) "Reload": arriving with filters in the URL applies them from the very first request...
    const reloaded = renderWithProviders(
      <>
        <TicketListPage />
        <LocationProbe />
      </>,
      { route: "/?status=blocked&needs_human_eyes=true&sort=priority" },
    )

    await waitFor(() => expect(queries.length).toBeGreaterThan(0))
    expect(queries[0]?.getAll("status")).toEqual(["blocked"])
    expect(queries[0]?.get("needs_human_eyes")).toBe("true")
    expect(queries[0]?.get("sort")).toBe("priority")

    // ...and the controls show the same state.
    expect(screen.getByRole("switch", { name: /needs human eyes/i })).toBeChecked()
    expect(screen.getByRole("combobox", { name: /sort by/i })).toHaveValue("priority")
    await user.click(screen.getByRole("button", { name: /filter by status/i }))
    expect(await screen.findByRole("checkbox", { name: "blocked" })).toBeChecked()
    expect(screen.getByRole("checkbox", { name: "needs-help" })).not.toBeChecked()

    reloaded.unmount()

    // (b) Picking a filter on a plain load writes it into the URL.
    renderWithProviders(
      <>
        <TicketListPage />
        <LocationProbe />
      </>,
      { route: "/" },
    )

    await screen.findByText("Fix login")
    expect(currentLocation().params.getAll("status")).toEqual([])

    await user.click(screen.getByRole("button", { name: /filter by status/i }))
    await user.click(await screen.findByRole("checkbox", { name: "needs-help" }))

    await waitFor(() => expect(currentLocation().params.getAll("status")).toEqual(["needs-help"]))
    expect(currentLocation().pathname).toBe("/")
  })

  // Automations convention: a card whose ticket has a schedule switched on carries a badge
  // reading "scheduled" whose title names what is on, by its label. Every schedule starts off,
  // so a ticket with none on shows no badge.
  it("marks a ticket with a schedule on, naming which on hover", async () => {
    const triaged = makeTicket({
      id: 4,
      title: "Busy ticket",
      automations: makeAutomations({ pr_triage: { enabled: true } }),
    })
    const both = makeTicket({
      id: 5,
      title: "Busier ticket",
      automations: makeAutomations({ pr_triage: { enabled: true }, explain_diff: { enabled: true } }),
    })
    server.use(ticketsHandler([fixLogin, triaged, both]))
    renderWithProviders(<TicketListPage />)

    await screen.findByText("Busy ticket")
    expect(
      within(screen.getByRole("article", { name: "Busy ticket" })).getByText("scheduled"),
    ).toHaveAttribute("title", "On: PR comment triage")
    expect(
      within(screen.getByRole("article", { name: "Busier ticket" })).getByText("scheduled"),
    ).toHaveAttribute("title", "On: PR comment triage, Diff explanations")
    const allOffCard = screen.getByRole("article", { name: /fix login/i })
    expect(within(allOffCard).queryByText("scheduled")).toBeNull()
  })

  it("shows each ticket's Linear identifier on its card and names the card by it", async () => {
    const withIdentifier = makeTicket({ id: 7, title: "Rotate keys", linear_identifier: "CON-7" })
    server.use(ticketsHandler([withIdentifier, writeDocs]))
    renderWithProviders(<TicketListPage />)

    await screen.findByText("Rotate keys")

    // The identifier leads the card's name, so the card can be found by it alone...
    const card = screen.getByRole("article", { name: /CON-7/ })
    expect(card).toHaveAccessibleName("CON-7 Rotate keys")
    expect(within(card).getByText("CON-7")).toBeInTheDocument()
    // ...while the title link is still named by the title only.
    expect(within(card).getByRole("link", { name: "Rotate keys" })).toHaveAttribute(
      "href",
      "/tickets/7",
    )

    // A ticket with no identifier is named by its title and shows no identifier at all.
    const plainCard = screen.getByRole("article", { name: "Write docs" })
    expect(within(plainCard).queryByText(/CON-/)).toBeNull()
    expect(screen.getAllByText(/CON-\d+/)).toHaveLength(1)
  })

  // Empty-state convention: when the list request returns no tickets the page shows the literal
  // "No tickets match these filters." and renders no ticket cards.
  it("shows an empty state when no tickets match", async () => {
    server.use(ticketsHandler([]))
    renderWithProviders(<TicketListPage />)

    expect(await screen.findByText("No tickets match these filters.")).toBeInTheDocument()
    expect(screen.queryAllByRole("article")).toHaveLength(0)
  })
})

// Import convention: a button named "Import ticket" beside the filters opens a popover
// (role="dialog", named "Import ticket") holding a textbox labelled "Linear URL", a working
// directory field, one checkbox per schedule ("PR comment triage", "Diff explanations") in a
// group named "Automations", all unticked (a brief has no schedule, so no box), and a submit
// button named "Import" that is disabled while the URL is blank. Submitting — the button, or
// Enter in the textbox — POSTs /api/tickets/import once with `urls: [the URL]`, `automations`
// naming only the ticked schedules as `true` (no `automations` key when none is ticked), and
// actor_session_id "human". The answer is shown in the popover: `imported` reads "Imported"
// with a link named "Open ticket" to /tickets/{id}, empties the form and refetches the list;
// `adopted` and `exists` say the automations and working directory were left as they were, with
// the same link; `invalid_url` and `not_found` show the backend's message as an alert; a refused
// request shows the backend's `detail` as an alert.
//
// Working directory convention: GET /api/worktrees is asked only once the popover is open (so the
// page's other tests need no handler for it). The field is a textbox labelled "Working
// directory" that starts on the answer's `default_directory`, plus a native <select> named
// "Worktree" with one option per worktree, value = its path, text "{name} — {branch}" ("no
// branch" when the branch is null). Picking one puts its path in the textbox; typing a path no
// worktree has makes the select read "Custom path". The trimmed textbox goes as
// `working_directory`, and a blank one sends no such key (the backend default). If the worktrees
// cannot be listed the textbox still works, with a line saying so.
describe("TicketListPage import", () => {
  const CON9_URL = "https://linear.app/avantos/issue/CON-9/retry-the-webhook"

  const LINT_WORKTREE = "/home/dev/worktrees/1_lint"

  beforeEach(() => {
    server.use(
      ticketsHandler([fixLogin]),
      statusesHandler(),
      summaryHandler(0),
      worktreesHandler(),
    )
  })

  async function openImport(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText("Fix login")
    await user.click(screen.getByRole("button", { name: "Import ticket" }))
    const dialog = await screen.findByRole("dialog", { name: "Import ticket" })
    // Wait for the worktrees, so a test that submits sends the default directory every time
    // rather than only when the request happened to win the race.
    await within(dialog).findByRole("combobox", { name: "Worktree" })
    return dialog
  }

  it("starts with every schedule unticked, no brief to tick, and nothing to import", async () => {
    const user = userEvent.setup()
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)

    const automations = within(dialog).getByRole("group", { name: "Automations" })
    expect(within(automations).getAllByRole("checkbox")).toHaveLength(2)
    expect(within(automations).getByRole("checkbox", { name: "PR comment triage" })).not.toBeChecked()
    expect(within(automations).getByRole("checkbox", { name: "Diff explanations" })).not.toBeChecked()
    expect(within(automations).queryByRole("checkbox", { name: "Ticket brief" })).toBeNull()
    expect(within(dialog).getByRole("textbox", { name: "Linear URL" })).toHaveValue("")
    expect(within(dialog).getByRole("button", { name: "Import" })).toBeDisabled()
  })

  it('sends only the ticked schedule, switched on, with the URL, as "human"', async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), `  ${CON9_URL} `)
    await user.click(within(dialog).getByRole("checkbox", { name: "Diff explanations" }))
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]).toEqual({
      urls: [CON9_URL],
      automations: { explain_diff: true },
      working_directory: DEFAULT_WORKTREE_DIRECTORY,
      actor_session_id: "human",
    })
  })

  it("sends no automations at all when no schedule is ticked", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]).toEqual({
      urls: [CON9_URL],
      working_directory: DEFAULT_WORKTREE_DIRECTORY,
      actor_session_id: "human",
    })
  })

  it("an imported ticket is linked, appears in the list, and the form starts over", async () => {
    const user = userEvent.setup()
    let rows = [fixLogin]
    const imports = statefulTicketImport(() => {
      rows = [makeTicket({ id: 9, title: "Retry the webhook" }), fixLogin]
      return { outcome: "imported", ticket_id: 9 }
    })
    server.use(ticketsHandler(() => rows), ...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const urlBox = within(dialog).getByRole("textbox", { name: "Linear URL" })
    const directoryBox = within(dialog).getByRole("textbox", { name: "Working directory" })
    await user.click(within(dialog).getByRole("checkbox", { name: "PR comment triage" }))
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Worktree" }), LINT_WORKTREE)
    // Enter in the textbox submits, the same as the button.
    await user.type(urlBox, `${CON9_URL}{Enter}`)

    const outcome = await within(dialog).findByRole("status")
    expect(outcome).toHaveTextContent(/imported/i)
    expect(within(outcome).getByRole("link", { name: "Open ticket" })).toHaveAttribute(
      "href",
      "/tickets/9",
    )
    expect(imports.requests).toHaveLength(1)
    expect(imports.requests[0]?.automations).toEqual({ pr_triage: true })
    expect(imports.requests[0]?.working_directory).toBe(LINT_WORKTREE)

    // The list is refetched, so the new ticket is there without a reload...
    expect(await screen.findByRole("article", { name: /retry the webhook/i })).toBeInTheDocument()
    // ...and the form is ready for the next one, switches and directory back where they start.
    expect(urlBox).toHaveValue("")
    expect(within(dialog).getByRole("checkbox", { name: "PR comment triage" })).not.toBeChecked()
    expect(directoryBox).toHaveValue(DEFAULT_WORKTREE_DIRECTORY)
    expect(within(dialog).getByRole("button", { name: "Import" })).toBeDisabled()
  })

  it.each(["exists", "adopted"] as const)(
    "a ticket that %s says its automations and directory were left alone and keeps the form",
    async (outcomeName) => {
      const user = userEvent.setup()
      const imports = statefulTicketImport({ outcome: outcomeName, ticket_id: 1 })
      server.use(...imports.handlers)
      renderWithProviders(<TicketListPage />)

      const dialog = await openImport(user)
      const urlBox = within(dialog).getByRole("textbox", { name: "Linear URL" })
      await user.type(urlBox, CON9_URL)
      await user.click(within(dialog).getByRole("checkbox", { name: "PR comment triage" }))
      await user.selectOptions(
        within(dialog).getByRole("combobox", { name: "Worktree" }),
        LINT_WORKTREE,
      )
      await user.click(within(dialog).getByRole("button", { name: "Import" }))

      const outcome = await within(dialog).findByRole("status")
      expect(outcome).toHaveTextContent(
        "Its automations and working directory were left as they were.",
      )
      expect(outcome).not.toHaveTextContent(/imported/i)
      expect(within(outcome).getByRole("link", { name: "Open ticket" })).toHaveAttribute(
        "href",
        "/tickets/1",
      )
      // Nothing was made, so what the person typed and chose is still there.
      expect(urlBox).toHaveValue(CON9_URL)
      expect(within(dialog).getByRole("checkbox", { name: "PR comment triage" })).toBeChecked()
      expect(within(dialog).getByRole("textbox", { name: "Working directory" })).toHaveValue(
        LINT_WORKTREE,
      )
    },
  )

  it("shows why Linear had no such issue, as an alert, and links nowhere", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({
      outcome: "not_found",
      ticket_id: null,
      message: "Linear has no issue CON-404.",
    })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    await user.type(
      within(dialog).getByRole("textbox", { name: "Linear URL" }),
      "https://linear.app/avantos/issue/CON-404/gone",
    )
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Linear has no issue CON-404.",
    )
    expect(within(dialog).queryByRole("link")).toBeNull()
    expect(within(dialog).queryByRole("status")).toBeNull()
  })

  it("shows the backend's own sentence when the import is refused with 502", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({
      status: 502,
      detail: "Linear could not be asked: boom",
    })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const urlBox = within(dialog).getByRole("textbox", { name: "Linear URL" })
    await user.type(urlBox, CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Linear could not be asked: boom",
    )
    expect(within(dialog).queryByRole("status")).toBeNull()
    // The URL is kept and the button is live again, so the same import can be sent again.
    expect(urlBox).toHaveValue(CON9_URL)
    expect(within(dialog).getByRole("button", { name: "Import" })).toBeEnabled()
  })

  it("starts on the default directory and sends it as the working directory", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    expect(within(dialog).getByRole("textbox", { name: "Working directory" })).toHaveValue(
      DEFAULT_WORKTREE_DIRECTORY,
    )
    // The default is a worktree here, so the select names it rather than "Custom path".
    expect(within(dialog).getByRole("combobox", { name: "Worktree" })).toHaveDisplayValue(
      "0_main — main",
    )
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]?.working_directory).toBe(DEFAULT_WORKTREE_DIRECTORY)
  })

  it("picking a worktree puts its path in the field and sends that path", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const select = within(dialog).getByRole("combobox", { name: "Worktree" })
    // Each worktree reads as its name and branch; a detached one says it has no branch.
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "0_main — main",
      "1_lint — no branch",
    ])
    await user.selectOptions(select, "1_lint — no branch")

    expect(within(dialog).getByRole("textbox", { name: "Working directory" })).toHaveValue(
      LINT_WORKTREE,
    )
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]?.working_directory).toBe(LINT_WORKTREE)
  })

  it("pads the worktree names so every branch starts in the same column", async () => {
    const user = userEvent.setup()
    server.use(
      worktreesHandler({
        default_directory: "/home/dev/worktrees/0_main",
        worktrees: [
          { name: "0_main", path: "/home/dev/worktrees/0_main", branch: "main" },
          { name: "12_long-name", path: "/home/dev/worktrees/12_long-name", branch: null },
        ],
      }),
    )
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const select = within(dialog).getByRole("combobox", { name: "Worktree" })
    // Non-breaking spaces, since an <option> collapses ordinary ones.
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual([
      `0_main${"\u00A0".repeat(6)} — main`,
      "12_long-name — no branch",
    ])
  })

  it('sends a hand-typed path, trimmed, and the select reads "Custom path"', async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const directoryBox = within(dialog).getByRole("textbox", { name: "Working directory" })
    await user.clear(directoryBox)
    await user.type(directoryBox, " /srv/elsewhere ")

    expect(within(dialog).getByRole("combobox", { name: "Worktree" })).toHaveDisplayValue(
      "Custom path",
    )
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]?.working_directory).toBe("/srv/elsewhere")
  })

  it("a cleared path sends no working directory, leaving the choice to the backend", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    await user.clear(within(dialog).getByRole("textbox", { name: "Working directory" }))
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]).not.toHaveProperty("working_directory")
  })

  it("shows the backend's sentence when the path is not a directory, and keeps the path", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({
      status: 400,
      detail: "/srv/nowhere is not a directory.",
    })
    server.use(...imports.handlers)
    renderWithProviders(<TicketListPage />)

    const dialog = await openImport(user)
    const directoryBox = within(dialog).getByRole("textbox", { name: "Working directory" })
    await user.clear(directoryBox)
    await user.type(directoryBox, "/srv/nowhere")
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "/srv/nowhere is not a directory.",
    )
    // Nothing was made, so the path is still there to be fixed.
    expect(directoryBox).toHaveValue("/srv/nowhere")
  })

  it("still takes a typed path when the worktrees cannot be listed", async () => {
    const user = userEvent.setup()
    const imports = statefulTicketImport({ outcome: "imported", ticket_id: 9 })
    server.use(worktreesHandler({ status: 500, detail: "boom" }), ...imports.handlers)
    renderWithProviders(<TicketListPage />)

    // Not openImport: it waits for the worktree select, which never comes here.
    await screen.findByText("Fix login")
    await user.click(screen.getByRole("button", { name: "Import ticket" }))
    const dialog = await screen.findByRole("dialog", { name: "Import ticket" })

    expect(await within(dialog).findByText(/could not list the worktrees/i)).toBeInTheDocument()
    expect(within(dialog).queryByRole("combobox", { name: "Worktree" })).toBeNull()
    const directoryBox = within(dialog).getByRole("textbox", { name: "Working directory" })
    expect(directoryBox).toHaveValue("")
    await user.type(directoryBox, "/srv/elsewhere")
    await user.type(within(dialog).getByRole("textbox", { name: "Linear URL" }), CON9_URL)
    await user.click(within(dialog).getByRole("button", { name: "Import" }))

    await waitFor(() => expect(imports.requests).toHaveLength(1))
    expect(imports.requests[0]?.working_directory).toBe("/srv/elsewhere")
  })
})
