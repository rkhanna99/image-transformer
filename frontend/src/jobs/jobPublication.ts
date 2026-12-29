import type { ProcessingJob, ToolId } from "../types/toolkit";

export type JobSnapshotMember = Readonly<{ id: string; key: string }>;

export type PendingJobPublication = Readonly<{
  order: number;
  tool: ToolId;
  entries: readonly JobSnapshotMember[];
}>;

export type JobPublicationCandidate = Readonly<{
  job: ProcessingJob;
  index: number;
  fingerprint: string;
  imageId: string;
  tool: ToolId;
  batch: readonly JobSnapshotMember[];
  order: number;
}>;

export type JobPublicationOutcome = Readonly<{
  accepted: readonly JobPublicationCandidate[];
  superseded: readonly JobPublicationCandidate[];
  removed: readonly JobPublicationCandidate[];
  unmatched: readonly JobSnapshotMember[];
}>;

const destinationKey = (tool: ToolId, imageId: string) => `${tool}:${imageId}`;

function buildCandidates(
  job: ProcessingJob,
  pending: PendingJobPublication,
): { candidates: JobPublicationCandidate[]; unmatched: JobSnapshotMember[] } {
  const candidates: JobPublicationCandidate[] = [];
  const unmatched: JobSnapshotMember[] = [];

  for (const entry of pending.entries) {
    const outputIndex = job.outputs.findIndex((output) => output.client_image_id === entry.id);
    const index =
      outputIndex >= 0
        ? outputIndex
        : pending.entries.length === 1 && job.outputs.length === 1
          ? 0
          : -1;
    if (index < 0) {
      unmatched.push(entry);
      continue;
    }
    candidates.push({
      job,
      index,
      fingerprint: entry.key,
      imageId: entry.id,
      tool: pending.tool,
      batch: pending.entries,
      order: pending.order,
    });
  }

  return { candidates, unmatched };
}

export function publishCompletedJob(
  job: ProcessingJob,
  pending: PendingJobPublication,
  currentSourceIds: ReadonlySet<string>,
  lastPublishedOrder: Map<string, number>,
): JobPublicationOutcome {
  if (job.status !== "succeeded") {
    return { accepted: [], superseded: [], removed: [], unmatched: [] };
  }

  const { candidates, unmatched } = buildCandidates(job, pending);
  const accepted: JobPublicationCandidate[] = [];
  const superseded: JobPublicationCandidate[] = [];
  const removed: JobPublicationCandidate[] = [];

  for (const candidate of candidates) {
    if (!currentSourceIds.has(candidate.imageId)) {
      removed.push(candidate);
      continue;
    }

    const key = destinationKey(candidate.tool, candidate.imageId);
    const previousOrder = lastPublishedOrder.get(key);
    if (previousOrder !== undefined && candidate.order < previousOrder) {
      superseded.push(candidate);
      continue;
    }

    lastPublishedOrder.set(key, candidate.order);
    accepted.push(candidate);
  }

  return { accepted, superseded, removed, unmatched };
}
