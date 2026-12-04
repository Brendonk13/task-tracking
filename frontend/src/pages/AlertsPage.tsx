import type { MouseEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { CheckCheck, ExternalLink, EyeOff } from "lucide-react";
import { useAlerts, useHideAlert, useViewAllAlerts } from "@/api/hooks/alerts";
import { usePullRequests } from "@/api/hooks/pull-requests";
import { ImportButton } from "@/components/crons/ImportButton";
import { ResumeSessionButton } from "@/components/sessions/ResumeSessionButton";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { components } from "@/api/schema.d.ts";
import { formatRelativeTime } from "@/lib/time";
import { cn } from "@/lib/utils";

type Alert = components["schemas"]["Alert"];

/**
 * Where clicking an alert's row takes you, or `undefined` when the row is not clickable.
 *
 * A comment triage alert is a ticket waiting on a human review of its PR comments, so it
 * opens the ticket straight on the "Comment triage" tab, where those judgements are.
 */
function alertDestination(alert: Alert): string | undefined {
  if (alert.kind === "pr_triaged" && alert.ticket !== null) {
    return `/tickets/${alert.ticket.id}?tab=comments`;
  }
  return undefined;
}

/**
 * Whether a click on a clickable row was meant for the row itself.
 *
 * The row holds its own links and buttons (ticket, PR, resume, hide), which keep doing
 * what they do. React also bubbles clicks out of portals (the resume dialog), so a click
 * whose target is not inside the row in the DOM is not the row's either.
 */
function isRowClick(event: MouseEvent<HTMLTableRowElement>): boolean {
  const target = event.target as Element;
  if (!event.currentTarget.contains(target)) return false;
  return target.closest("a, button, input, select, textarea, [role='dialog']") === null;
}

export function AlertsPage() {
  const navigate = useNavigate();
  // The hidden log lives at ?view=hidden, so it can be linked to and survives a reload.
  const [searchParams, setSearchParams] = useSearchParams();
  const showHidden = searchParams.get("view") === "hidden";
  const alerts = useAlerts(showHidden);
  // An alert only names its pull request (id and number), so the GitHub url comes from
  // the pull request listing, matched on id.
  const pullRequests = usePullRequests();
  const hide = useHideAlert();
  const viewAll = useViewAllAlerts();
  const isPending = alerts.isPending || pullRequests.isPending;
  const isError = alerts.isError || pullRequests.isError;
  const urlByPullRequestId = new Map(
    pullRequests.data?.map((pr) => [pr.id, pr.url]),
  );
  const hasUnviewed =
    !showHidden && (alerts.data ?? []).some((a) => a.viewed_at === null);

  return (
    <section aria-labelledby="alerts-heading" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-4">
        <h1
          id="alerts-heading"
          className="text-2xl font-semibold tracking-tight"
        >
          Alerts
        </h1>
        <div className="flex items-center gap-3">
          {/* An import is what raises new-ticket alerts, so the control that starts one lives here. */}
          <ImportButton />
          {/* Ids only grow, so the newest id on screen bounds "all" to what was actually seen. */}
          {hasUnviewed && alerts.data !== undefined && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={viewAll.isPending}
              onClick={() =>
                viewAll.mutate(Math.max(...alerts.data.map((a) => a.id)))
              }
            >
              <CheckCheck aria-hidden="true" />
              Mark all viewed
            </Button>
          )}
        </div>
      </div>

      <div
        role="group"
        aria-label="Alert view"
        className="flex w-fit gap-1 rounded-md border p-1"
      >
        <Button
          type="button"
          size="sm"
          variant={showHidden ? "ghost" : "secondary"}
          aria-pressed={!showHidden}
          onClick={() => setSearchParams({})}
        >
          Alerts
        </Button>
        <Button
          type="button"
          size="sm"
          variant={showHidden ? "secondary" : "ghost"}
          aria-pressed={showHidden}
          onClick={() => setSearchParams({ view: "hidden" })}
        >
          Hidden
        </Button>
      </div>

      {isPending && (
        <p className="text-sm text-muted-foreground">Loading alerts…</p>
      )}
      {isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not load alerts.
        </p>
      )}

      {alerts.data && !isPending && alerts.data.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {showHidden ? "No hidden alerts." : "No alerts."}
        </p>
      )}

      {/* The server sorts newest first and splits visible from hidden, so rows go out as they came in. */}
      {alerts.data && !isPending && alerts.data.length > 0 && (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-36">Kind</TableHead>
              <TableHead>Alert</TableHead>
              <TableHead className="w-56">Ticket</TableHead>
              <TableHead className="w-28">Pull request</TableHead>
              <TableHead className="w-36">Raised</TableHead>
              {showHidden && <TableHead className="w-36">Hidden</TableHead>}
              <TableHead className="w-24">
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {alerts.data.map((alert) => {
              const pullRequestUrl =
                alert.pull_request === null
                  ? undefined
                  : urlByPullRequestId.get(alert.pull_request.id);
              // Unviewed alerts stand out; viewed ones stay listed but recede.
              const unviewed = alert.viewed_at === null;
              const destination = alertDestination(alert);
              return (
                <TableRow
                  key={alert.id}
                  data-viewed={unviewed ? "false" : "true"}
                  className={cn(
                    !unviewed && "text-muted-foreground",
                    destination !== undefined && "cursor-pointer",
                  )}
                  // The message below is the keyboard-reachable link; the row just widens the target.
                  onClick={
                    destination === undefined
                      ? undefined
                      : (event) => {
                          if (isRowClick(event)) navigate(destination);
                        }
                  }
                >
                  <TableCell className="font-mono text-xs text-muted-foreground">
                    <span className="inline-flex items-center gap-2">
                      {unviewed && (
                        <span
                          aria-label="Unviewed"
                          role="img"
                          className="size-2 shrink-0 rounded-full bg-primary"
                        />
                      )}
                      {alert.kind}
                    </span>
                  </TableCell>
                  <TableCell className={cn(unviewed && "font-medium")}>
                    {destination === undefined ? (
                      alert.message
                    ) : (
                      <Link
                        to={destination}
                        className="underline-offset-4 hover:underline"
                      >
                        {alert.message}
                      </Link>
                    )}
                  </TableCell>
                  <TableCell>
                    {alert.ticket !== null && (
                      <Link
                        to={`/tickets/${alert.ticket.id}`}
                        className="underline-offset-4 hover:underline"
                      >
                        {alert.ticket.title}
                      </Link>
                    )}
                  </TableCell>
                  <TableCell>
                    {alert.pull_request !== null &&
                      pullRequestUrl !== undefined && (
                        // The column header already says "pull request", so the cell shows just
                        // the number; the accessible name keeps it readable out of context.
                        <a
                          href={pullRequestUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          aria-label={`PR #${alert.pull_request.number}`}
                          className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
                        >
                          #{alert.pull_request.number}
                          <ExternalLink aria-hidden="true" className="size-3" />
                        </a>
                      )}
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    <time dateTime={alert.created_at}>
                      {formatRelativeTime(alert.created_at)}
                    </time>
                  </TableCell>
                  {showHidden && (
                    <TableCell className="text-muted-foreground">
                      {alert.hidden_at !== null && (
                        <time dateTime={alert.hidden_at}>
                          {formatRelativeTime(alert.hidden_at)}
                        </time>
                      )}
                    </TableCell>
                  )}
                  <TableCell className="flex items-center justify-end gap-1">
                    {/* A managed run with no directory has nowhere to cd to (F3.5). */}
                    {alert.session !== null &&
                      alert.session.directory !== null && (
                        <ResumeSessionButton
                          sessionId={alert.session.session_id}
                          directory={alert.session.directory}
                          name={alert.session.name}
                        />
                      )}
                    {!showHidden && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        aria-label="Hide"
                        title="Hide"
                        onClick={() => hide.mutate(alert.id)}
                      >
                        <EyeOff aria-hidden="true" />
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
    </section>
  );
}
