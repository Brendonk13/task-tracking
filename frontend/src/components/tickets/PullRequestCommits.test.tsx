import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { PullRequestCommits } from "@/components/tickets/PullRequestCommits"
import {
  PR_BASE_SHA,
  commitSha,
  makeCommitRangeExplanation,
  recordRequests,
  statefulCommits,
} from "@/test/handlers"
import { server } from "@/test/msw"
import { renderWithProviders } from "@/test/render"

const PR_ID = 101

// Commits convention: under each PR a "Commits" toggle (collapsed, so GitHub is not asked until
// it is opened) reveals a bounded, scrollable list labelled "Commits", newest first, one row per
// commit with its short sha, headline, relative time, a "Compare" link to GitHub (new tab) and a
// button for explaining just that commit: "Explain" → "Queued…"/"Explaining…" (disabled) → a
// "View explanation" link, or "Retry" (error in its title) when it failed. Below the list a form
// labelled "Explain a commit range" takes a start and end commit; a refused range shows the
// backend's message inline. Ranges that are not one commit's own change are listed separately.

async function openCommits({ fakeTimers = false } = {}) {
  // With fake timers the user's own pauses have to run on the fake clock too.
  const user = userEvent.setup(fakeTimers ? { advanceTimers: vi.advanceTimersByTime } : {})
  renderWithProviders(<PullRequestCommits pullRequestId={PR_ID} />)
  await user.click(screen.getByRole("button", { name: /commits/i }))
  const list = await screen.findByRole("list", { name: "Commits" })
  return { user, list }
}

function rowFor(list: HTMLElement, index: number) {
  const short = commitSha(index).slice(0, 7)
  return within(list).getByText(short).closest("li")!
}

describe("PullRequestCommits", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("asks GitHub for nothing until opened, then lists commits newest first a page at a time", async () => {
    const commits = statefulCommits(PR_ID, { count: 25 })
    server.use(...commits.handlers)
    const requested = recordRequests()
    const user = userEvent.setup()

    renderWithProviders(<PullRequestCommits pullRequestId={PR_ID} />)
    const toggle = screen.getByRole("button", { name: /commits/i })
    expect(toggle).toHaveAttribute("aria-expanded", "false")
    expect(requested).toEqual([])

    await user.click(toggle)
    expect(toggle).toHaveAttribute("aria-expanded", "true")
    const list = await screen.findByRole("list", { name: "Commits" })
    expect(list.className).toMatch(/max-h-/)
    expect(list.className).toMatch(/overflow-y-auto/)

    const rows = within(list).getAllByRole("listitem")
    // 20 commits and the "Load more" row.
    expect(rows).toHaveLength(21)
    expect(rows[0]).toHaveTextContent(commitSha(24).slice(0, 7))
    expect(rows[0]).toHaveTextContent("Commit number 24")
    expect(rows[0]).toHaveTextContent("1 hour ago")
    const compare = within(rows[0]!).getByRole("link", { name: /compare .* on github/i })
    expect(compare).toHaveAttribute(
      "href",
      `https://github.com/mosaic-avantos/avantos/compare/${commitSha(23)}...${commitSha(24)}`,
    )
    expect(compare).toHaveAttribute("target", "_blank")
    expect(compare.getAttribute("rel")).toMatch(/\bnoopener\b/)
    expect(compare.getAttribute("rel")).toMatch(/\bnoreferrer\b/)
    expect(commits.pageRequests).toEqual([{ offset: 0, limit: 20 }])

    await user.click(within(list).getByRole("button", { name: "Load more" }))
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(25))
    expect(commits.pageRequests).toEqual([
      { offset: 0, limit: 20 },
      { offset: 20, limit: 20 },
    ])
    expect(within(list).queryByRole("button", { name: "Load more" })).toBeNull()
    expect(rowFor(list, 0)).toHaveTextContent("Commit number 0")
  })

  it("moves one commit's button from Explain to Queued, Explaining and View explanation", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const commits = statefulCommits(PR_ID, { count: 3 })
    server.use(...commits.handlers)
    const { user, list } = await openCommits({ fakeTimers: true })

    const newest = rowFor(list, 2)
    await user.click(within(newest).getByRole("button", { name: /^explain commit/i }))

    await waitFor(() =>
      expect(within(newest).getByRole("button", { name: /^queued/i })).toBeDisabled(),
    )
    expect(commits.requests).toEqual([{ base_sha: commitSha(1), head_sha: commitSha(2) }])
    // Only the row that asked changed.
    expect(within(rowFor(list, 1)).getByRole("button", { name: /^explain commit/i })).toBeEnabled()

    // The cron picks it up; the pending row is polled, so the next poll shows it.
    const [row] = commits.current()
    commits.update(row!.id, { status: "running" })
    await act(() => vi.advanceTimersByTimeAsync(5000))
    await waitFor(() =>
      expect(within(newest).getByRole("button", { name: /^explaining/i })).toBeDisabled(),
    )

    commits.update(row!.id, { status: "done" })
    await act(() => vi.advanceTimersByTimeAsync(5000))
    const view = await within(newest).findByRole("link", { name: /view explanation/i })
    expect(view).toHaveAttribute("href", `/api/pull-requests/${PR_ID}/commit-explanations/${row!.id}`)
    expect(view).toHaveAttribute("target", "_blank")
    expect(view.getAttribute("rel")).toMatch(/\bnoopener\b/)
  })

  it("offers a failed explanation as Retry, with its error on hover, and retrying queues it", async () => {
    const commits = statefulCommits(PR_ID, {
      count: 2,
      explanations: [
        makeCommitRangeExplanation({
          id: 9,
          base_sha: PR_BASE_SHA,
          head_sha: commitSha(0),
          status: "failed",
          error: "exited 1: credit balance too low",
        }),
      ],
    })
    server.use(...commits.handlers)
    const { user, list } = await openCommits()

    const oldest = rowFor(list, 0)
    const retry = await within(oldest).findByRole("button", { name: /^retry/i })
    expect(retry).toHaveAttribute("title", "exited 1: credit balance too low")

    await user.click(retry)

    await waitFor(() =>
      expect(within(oldest).getByRole("button", { name: /^queued/i })).toBeDisabled(),
    )
    expect(commits.requests).toEqual([{ base_sha: PR_BASE_SHA, head_sha: commitSha(0) }])
    expect(commits.current()).toHaveLength(1)
  })

  it("shows why a range was refused, and lists a wider range once it is asked for", async () => {
    const refusal = "base is not an ancestor of head in this PR: head comes before base"
    const commits = statefulCommits(PR_ID, {
      count: 4,
      refuse: (range) =>
        range.base_sha === commitSha(3) && range.head_sha === commitSha(1) ? refusal : undefined,
    })
    server.use(...commits.handlers)
    const { user } = await openCommits()

    const form = screen.getByRole("form", { name: "Explain a commit range" })
    const start = within(form).getByLabelText("Start commit")
    const end = within(form).getByLabelText("End commit")
    // The PR base is a start, so a range can reach back before the first commit.
    expect(start).toHaveValue(PR_BASE_SHA)
    expect(within(start).getByRole("option", { name: /\(PR base\)/ })).toBeInTheDocument()
    expect(end).toHaveValue(commitSha(3))

    await user.selectOptions(start, commitSha(3))
    await user.selectOptions(end, commitSha(1))
    await user.click(within(form).getByRole("button", { name: "Explain range" }))

    expect(await within(form).findByRole("alert")).toHaveTextContent(refusal)
    expect(commits.current()).toEqual([])

    await user.selectOptions(start, PR_BASE_SHA)
    await user.selectOptions(end, commitSha(2))
    await user.click(within(form).getByRole("button", { name: "Explain range" }))

    const ranges = await screen.findByRole("list", { name: "Range explanations" })
    const range = `${PR_BASE_SHA.slice(0, 7)}..${commitSha(2).slice(0, 7)}`
    expect(ranges).toHaveTextContent(range)
    expect(within(ranges).getByRole("button", { name: /^queued/i })).toBeDisabled()
    await waitFor(() => expect(within(form).queryByRole("alert")).toBeNull())
  })
})
