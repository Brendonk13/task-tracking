import { Download } from "lucide-react";
import {
  useCronsSummary,
  useStartImport,
  type CronsSummary,
} from "@/api/hooks/crons";
import { Button } from "@/components/ui/button";
import { formatRelativeTime } from "@/lib/time";

/** One sentence about the imports: what is happening now, or how the last one ended. */
function describe(summary: CronsSummary | undefined): string {
  if (summary === undefined) return "";
  const lastRun = summary.last_run;
  if (lastRun === null) return "No imports yet";
  if (summary.running)
    return `Importing since ${formatRelativeTime(lastRun.started_at)}`;
  const ended = lastRun.finished_at ?? lastRun.started_at;
  return `Last import: ${lastRun.status} ${formatRelativeTime(ended)}`;
}

/**
 * Reads Linear and GitHub for new tickets and pull requests, and says how the imports are
 * going. Nothing else ever starts one — the scheduled work runs on its own clock — so this is
 * how new work reaches the tracker. The button is disabled while an import is in flight,
 * because the backend would only join it.
 */
export function ImportButton() {
  const summary = useCronsSummary();
  const startImport = useStartImport();
  const isRunning = summary.data?.running === true;

  return (
    <div className="flex items-center gap-3">
      <Button
        type="button"
        variant="outline"
        size="sm"
        title="Import new tickets from Linear and pull requests from GitHub"
        disabled={isRunning || startImport.isPending}
        onClick={() => startImport.mutate()}
      >
        <Download aria-hidden="true" />
        Import
      </Button>
      <span role="status" className="text-sm text-muted-foreground">
        {describe(summary.data)}
      </span>
    </div>
  );
}
