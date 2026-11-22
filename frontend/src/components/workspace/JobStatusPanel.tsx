import type { ProcessingJob } from "../../types/toolkit";

interface JobStatusPanelProps {
  job: ProcessingJob | null;
  message: string;
  isResults: boolean;
  savedPollingError: string;
  busy: boolean;
  onRetryStatus: () => void;
}

export function JobStatusPanel({
  job,
  message,
  isResults,
  savedPollingError,
  busy,
  onRetryStatus,
}: JobStatusPanelProps) {
  return (
    <>
      {message && (
        <div className="notice" role="status">
          {message}
          {isResults && (
            <button className="ml-3 underline" onClick={onRetryStatus}>
              Retry status
            </button>
          )}
        </div>
      )}
      {savedPollingError && isResults && (
        <div className="notice" role="status">
          Status checks stopped: {savedPollingError}
          <button className="ml-3 underline" disabled={busy} onClick={onRetryStatus}>
            Retry status
          </button>
        </div>
      )}
      {job && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-[var(--fg-secondary)]">
            <span>
              Status: <b className="capitalize text-[var(--fg-primary)]">{job.status}</b>
              {job.status === "failed" && job.error ? ` · ${job.error}` : ""}
            </span>
            {job.status === "succeeded" && (
              <span>
                {job.outputs.length} output{job.outputs.length === 1 ? "" : "s"} ·{" "}
                <a className="underline" href={job.results_page_url}>
                  Open saved results
                </a>
              </span>
            )}
          </div>
          {(job.status === "queued" || job.status === "running") && (
            <div
              className="h-1.5 overflow-hidden rounded-full bg-[var(--bg-subtle)]"
              aria-label="Processing in progress"
            >
              <div className="h-full w-1/3 animate-pulse rounded-full bg-[var(--accent-brand)]" />
            </div>
          )}
        </div>
      )}
    </>
  );
}
