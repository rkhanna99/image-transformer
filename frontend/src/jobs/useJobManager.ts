import { useCallback, useEffect, useRef, useState } from "react";
import { getJob, refreshJob } from "../lib/toolkitApi";
import type { ProcessingJob, ToolId, WorkspaceImage } from "../types/toolkit";
import {
  publishCompletedJob,
  type JobSnapshotMember,
  type PendingJobPublication,
} from "./jobPublication";

export type { JobSnapshotMember } from "./jobPublication";

export type JobArtifact = {
  job: ProcessingJob;
  index: number;
  fingerprint: string;
  imageId?: string;
  tool?: ToolId;
  batch?: readonly JobSnapshotMember[];
};

interface UseJobManagerOptions {
  sources: WorkspaceImage[];
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  tool: ToolId;
  pathname: string;
}

export function useJobManager({ sources, sourcesRef, mountedRef, tool, pathname }: UseJobManagerOptions) {
  const [artifacts, setArtifacts] = useState<Record<string, JobArtifact>>({});
  const [activeArtifact, setActiveArtifact] = useState<JobArtifact | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [savedJob, setSavedJob] = useState<ProcessingJob | null>(null);
  const [savedIndex, setSavedIndex] = useState(0);
  const [statusRetry, setStatusRetry] = useState(0);
  const [savedLoading, setSavedLoading] = useState(location.pathname.startsWith("/results/"));
  const [savedError, setSavedError] = useState("");
  const [savedPollingError, setSavedPollingError] = useState("");
  const [recoveryJobs, setRecoveryJobs] = useState<
    Record<string, { job: ProcessingJob; tool: ToolId }>
  >({});
  const [recoveryLinks, setRecoveryLinks] = useState<
    Record<string, { tool: ToolId; url: string }>
  >({});
  const pollers = useRef(
    new Map<
      string,
      { promise: Promise<ProcessingJob>; subscribers: Set<(job: ProcessingJob) => void> }
    >(),
  );
  const pollControllers = useRef(new Map<string, AbortController>());
  const pendingJobs = useRef(new Map<string, PendingJobPublication>());
  const nextSubmissionOrder = useRef(0);
  const lastPublishedOrder = useRef(new Map<string, number>());
  const retryingJobs = useRef(new Set<string>());

  const updateArtifact = useCallback((targetTool: ToolId, id: string, artifact: JobArtifact) => {
    setArtifacts((previous) => ({ ...previous, [`${targetTool}:${id}`]: artifact }));
  }, []);

  const publishCompletion = useCallback(
    (job: ProcessingJob, pending: PendingJobPublication) => {
      const outcome = publishCompletedJob(
        job,
        pending,
        new Set(sourcesRef.current.map((source) => source.id)),
        lastPublishedOrder.current,
      );
      for (const candidate of outcome.accepted) {
        updateArtifact(candidate.tool, candidate.imageId, {
          job: candidate.job,
          index: candidate.index,
          fingerprint: candidate.fingerprint,
          imageId: candidate.imageId,
          tool: candidate.tool,
          batch: candidate.batch,
        });
      }
      return outcome;
    },
    [sourcesRef, updateArtifact],
  );

  const dismissRecoveryLink = useCallback((jobId: string) => {
    setRecoveryLinks((previous) => {
      if (!previous[jobId]) return previous;
      const next = { ...previous };
      delete next[jobId];
      return next;
    });
  }, []);

  const finishSuccessfulJob = useCallback(
    (job: ProcessingJob, pending: PendingJobPublication) => {
      const publication = publishCompletion(job, pending);
      pendingJobs.current.delete(job.id);
      setRecoveryJobs((previous) => {
        if (!previous[job.id]) return previous;
        const next = { ...previous };
        delete next[job.id];
        return next;
      });
      setRecoveryLinks((previous) => {
        if (publication.superseded.length)
          return {
            ...previous,
            [job.id]: { tool: pending.tool, url: job.results_page_url },
          };
        if (!previous[job.id]) return previous;
        const next = { ...previous };
        delete next[job.id];
        return next;
      });
      return publication;
    },
    [publishCompletion],
  );

  useEffect(() => {
    const liveSourceIds = new Set(sources.map((source) => source.id));
    for (const key of lastPublishedOrder.current.keys()) {
      const sourceId = key.slice(key.indexOf(":") + 1);
      if (!liveSourceIds.has(sourceId)) lastPublishedOrder.current.delete(key);
    }
  }, [sources]);

  useEffect(
    () => () => {
      pollControllers.current.forEach((controller) => controller.abort());
      pollControllers.current.clear();
    },
    [],
  );

  const poll = useCallback(
    (job: ProcessingJob, onUpdate?: (job: ProcessingJob) => void): Promise<ProcessingJob> => {
      const existing = pollers.current.get(job.id);
      if (existing) {
        if (onUpdate) existing.subscribers.add(onUpdate);
        return existing.promise;
      }
      const controller = new AbortController();
      pollControllers.current.set(job.id, controller);
      const subscribers = new Set<(job: ProcessingJob) => void>();
      if (onUpdate) subscribers.add(onUpdate);
      const polling = (async () => {
        let current = job;
        while (current.status === "queued" || current.status === "running") {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          if (controller.signal.aborted) throw new DOMException("Polling stopped", "AbortError");
          const refreshed = await refreshJob(current.status_url, controller.signal);
          if (refreshed.id !== job.id)
            throw new Error("Status response did not match the requested job.");
          current = refreshed;
          subscribers.forEach((subscriber) => subscriber(current));
        }
        return current;
      })();
      pollers.current.set(job.id, { promise: polling, subscribers });
      void polling.then(
        () => {
          pollers.current.delete(job.id);
          pollControllers.current.delete(job.id);
        },
        () => {
          pollers.current.delete(job.id);
          pollControllers.current.delete(job.id);
        },
      );
      return polling;
    },
    [],
  );

  const startJob = async (
    initial: ProcessingJob,
    targetTool: ToolId,
    entries: Array<{ id: string; key: string }>,
  ) => {
    const batch = Object.freeze(
      entries.map(({ id, key }) => Object.freeze({ id, key })),
    );
    const pending: PendingJobPublication = {
      order: ++nextSubmissionOrder.current,
      tool: targetTool,
      entries: batch,
    };
    setBusy(true);
    setMessage("");
    pendingJobs.current.set(initial.id, pending);
    if (batch[0])
      setActiveArtifact({
        job: initial,
        index: 0,
        fingerprint: batch[0].key,
        imageId: batch[0].id,
        tool: targetTool,
        batch,
      });
    let terminalFailure = false;
    try {
      const publishStatus = (job: ProcessingJob) => {
        if (mountedRef.current)
          setActiveArtifact((active) => (active?.job.id === job.id ? { ...active, job } : active));
      };
      const completed =
        initial.status === "queued" || initial.status === "running"
          ? await poll(initial, publishStatus)
          : initial;
      if (completed.status === "failed") {
        terminalFailure = true;
        pendingJobs.current.delete(initial.id);
        setActiveArtifact({
          job: completed,
          index: 0,
          fingerprint: batch[0]?.key || "",
          imageId: batch[0]?.id,
          tool: targetTool,
          batch,
        });
        throw new Error(completed.error || "Processing failed");
      }
      const publication = finishSuccessfulJob(completed, pending);
      setActiveArtifact(null);
      const generated = `Generated ${completed.outputs.length} image${completed.outputs.length === 1 ? "" : "s"}.`;
      setMessage(
        publication.superseded.length
          ? `${generated} Newer results were kept for ${publication.superseded.length} source${publication.superseded.length === 1 ? "" : "s"}.`
          : generated,
      );
    } catch (error) {
      if (mountedRef.current) {
        const detail =
          error instanceof Error ? error.message : "Unable to check processing status.";
        if (!terminalFailure) {
          setRecoveryJobs((previous) => ({
            ...previous,
            [initial.id]: { job: initial, tool: targetTool },
          }));
          setMessage(`${detail} Job: ${initial.id}`);
        } else setMessage(detail);
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const retryJob = async (jobId: string) => {
    const recovery = recoveryJobs[jobId];
    if (!recovery || !pendingJobs.current.has(jobId) || busy || retryingJobs.current.has(jobId))
      return;
    retryingJobs.current.add(jobId);
    setBusy(true);
    setMessage("");
    try {
      const latest = await refreshJob(recovery.job.status_url);
      if (latest.id !== jobId)
        throw new Error("Status response did not match the requested recovery job.");
      const result =
        latest.status === "queued" || latest.status === "running"
          ? await poll(latest, (job) => {
              if (mountedRef.current)
                setRecoveryJobs((previous) =>
                  previous[jobId]
                    ? { ...previous, [jobId]: { ...previous[jobId], job } }
                    : previous,
                );
            })
          : latest;
      if (result.id !== jobId)
        throw new Error("Status response did not match the requested recovery job.");
      if (result.status === "failed") {
        pendingJobs.current.delete(result.id);
        setActiveArtifact((active) =>
          active?.job.id === result.id || active?.job.status === "failed" ? null : active,
        );
        setRecoveryJobs((previous) => {
          const next = { ...previous };
          delete next[jobId];
          return next;
        });
        throw new Error(result.error || "Processing failed");
      }
      const pending = pendingJobs.current.get(result.id);
      const publication = pending
        ? finishSuccessfulJob(result, pending)
        : { accepted: [], superseded: [], removed: [], unmatched: [] };
      if (!pending) {
        setRecoveryJobs((previous) => {
          const next = { ...previous };
          delete next[jobId];
          return next;
        });
      }
      setActiveArtifact(null);
      setMessage(
        publication.superseded.length
          ? `Status updated. Newer results were kept for ${publication.superseded.length} source${publication.superseded.length === 1 ? "" : "s"}.`
          : "Status updated. Outputs are ready.",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Status check failed.");
    } finally {
      retryingJobs.current.delete(jobId);
      setBusy(false);
    }
  };

  useEffect(() => {
    const match = pathname.match(/^\/results\/([^/]+)$/);
    if (!match) return;
    let live = true;
    let hasLoadedJob = false;
    setSavedLoading(true);
    setSavedError("");
    setSavedPollingError("");
    setSavedJob(null);
    const load = async () => {
      try {
        const job = await getJob(match[1]);
        if (!live) return;
        hasLoadedJob = true;
        setSavedJob(job);
        setSavedIndex(0);
        setSavedLoading(false);
        if (job.status === "queued" || job.status === "running") {
          const terminal = await poll(job, (status) => {
            if (live) setSavedJob(status);
          });
          if (live) {
            setSavedJob(terminal);
            setSavedPollingError("");
          }
        }
      } catch (error) {
        if (!live) return;
        const detail = error instanceof Error ? error.message : "Unable to load this job.";
        if (hasLoadedJob) setSavedPollingError(detail);
        else setSavedError(detail);
        setSavedLoading(false);
      }
    };
    void load();
    return () => {
      live = false;
    };
  }, [pathname, poll, statusRetry]);

  return {
    artifacts,
    setArtifacts,
    activeArtifact,
    setActiveArtifact,
    message,
    setMessage,
    busy,
    setBusy,
    savedJob,
    setSavedJob,
    savedIndex,
    setSavedIndex,
    statusRetry,
    setStatusRetry,
    savedLoading,
    setSavedLoading,
    savedError,
    setSavedError,
    savedPollingError,
    setSavedPollingError,
    recoveryJobs,
    setRecoveryJobs,
    recoveryLinks,
    dismissRecoveryLink,
    updateArtifact,
    poll,
    startJob,
    retryJob,
  };
}
