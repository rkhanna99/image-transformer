import { useCallback, useEffect, useRef, useState } from "react";
import { getJob, refreshJob } from "../lib/toolkitApi";
import type { ProcessingJob, ToolId, WorkspaceImage } from "../types/toolkit";

export type JobArtifact = {
  job: ProcessingJob;
  index: number;
  fingerprint: string;
  imageId?: string;
  tool?: ToolId;
  batch?: readonly JobSnapshotMember[];
};

export type JobSnapshotMember = Readonly<{ id: string; key: string }>;

interface UseJobManagerOptions {
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  tool: ToolId;
  pathname: string;
}

export function useJobManager({ sourcesRef, mountedRef, tool, pathname }: UseJobManagerOptions) {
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
  const pollers = useRef(
    new Map<
      string,
      { promise: Promise<ProcessingJob>; subscribers: Set<(job: ProcessingJob) => void> }
    >(),
  );
  const pollControllers = useRef(new Map<string, AbortController>());
  const pendingJobs = useRef(
    new Map<string, { tool: ToolId; entries: readonly JobSnapshotMember[] }>(),
  );

  const updateArtifact = useCallback((targetTool: ToolId, id: string, artifact: JobArtifact) => {
    setArtifacts((previous) => ({ ...previous, [`${targetTool}:${id}`]: artifact }));
  }, []);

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
          current = await refreshJob(current.status_url, controller.signal);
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
    setBusy(true);
    setMessage("");
    pendingJobs.current.set(initial.id, { tool: targetTool, entries: batch });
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
      for (const entry of batch) {
        const index = completed.outputs.findIndex((output) => output.client_image_id === entry.id);
        const resolved = index >= 0 ? index : batch.length === 1 ? 0 : -1;
        if (resolved >= 0 && sourcesRef.current.some((source) => source.id === entry.id))
          updateArtifact(targetTool, entry.id, {
            job: completed,
            index: resolved,
            fingerprint: entry.key,
            imageId: entry.id,
            tool: targetTool,
            batch,
          });
      }
      pendingJobs.current.delete(initial.id);
      setActiveArtifact(null);
      setRecoveryJobs((previous) => {
        const next = { ...previous };
        delete next[initial.id];
        return next;
      });
      setMessage(
        `Generated ${completed.outputs.length} image${completed.outputs.length === 1 ? "" : "s"}.`,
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
    if (!recovery || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const latest = await refreshJob(recovery.job.status_url);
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
      if (result.status === "failed") {
        pendingJobs.current.delete(result.id);
        setActiveArtifact((active) =>
          active?.job.id === result.id ? { ...active, job: result } : active,
        );
        setRecoveryJobs((previous) => {
          const next = { ...previous };
          delete next[jobId];
          return next;
        });
        throw new Error(result.error || "Processing failed");
      }
      const pending = pendingJobs.current.get(result.id);
      if (pending) {
        for (const entry of pending.entries) {
          const outputIndex = result.outputs.findIndex(
            (output) => output.client_image_id === entry.id,
          );
          const index = outputIndex >= 0 ? outputIndex : pending.entries.length === 1 ? 0 : -1;
          if (index >= 0 && sourcesRef.current.some((source) => source.id === entry.id))
            updateArtifact(pending.tool, entry.id, {
              job: result,
              index,
              fingerprint: entry.key,
              imageId: entry.id,
              tool: pending.tool,
              batch: pending.entries,
            });
        }
        pendingJobs.current.delete(result.id);
      }
      setRecoveryJobs((previous) => {
        const next = { ...previous };
        delete next[jobId];
        return next;
      });
      setActiveArtifact((active) => (active?.job.id === result.id ? null : active));
      setMessage("Status updated. Outputs are ready.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Status check failed.");
    } finally {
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
    updateArtifact,
    poll,
    startJob,
    retryJob,
  };
}
