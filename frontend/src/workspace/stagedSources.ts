import { isApiRequestError } from "../lib/toolkitApi";

export type StagedSourceId = string | null;

export class WorkspaceSourceRemovedError extends Error {
  constructor() {
    super("The image was removed before it could be submitted.");
    this.name = "WorkspaceSourceRemovedError";
  }
}

export function canFallbackToDirectUpload(error: unknown): boolean {
  if (isApiRequestError(error)) return error.status >= 500 && error.status <= 599;
  return error instanceof TypeError || (error instanceof Error && error.name === "TimeoutError");
}

function isUnknownSource(error: unknown): boolean {
  return isApiRequestError(error) && error.status === 404;
}

async function submitWithHolds<T>(
  sourceIds: readonly StagedSourceId[],
  retain: (sourceId: string) => () => void,
  submit: (sourceIds: readonly StagedSourceId[]) => Promise<T>,
): Promise<T> {
  const releases: Array<() => void> = [];
  try {
    const uniqueIds = new Set(sourceIds.filter((sourceId): sourceId is string => !!sourceId));
    for (const sourceId of uniqueIds) releases.push(retain(sourceId));
    return await submit(sourceIds);
  } finally {
    for (const release of releases) {
      try {
        release();
      } catch {
        // A failed best-effort remote release must not skip later local releases.
      }
    }
  }
}

export async function withSourceHolds<T>(
  sourceIds: readonly StagedSourceId[],
  retain: (sourceId: string) => () => void,
  submit: (sourceIds: readonly StagedSourceId[]) => Promise<T>,
  refresh: (sourceIds: readonly StagedSourceId[]) => Promise<readonly StagedSourceId[]>,
): Promise<T> {
  try {
    return await submitWithHolds(sourceIds, retain, submit);
  } catch (error) {
    if (!isUnknownSource(error) || !sourceIds.some((sourceId) => !!sourceId)) throw error;
    const refreshedIds = await refresh(sourceIds);
    if (refreshedIds.length !== sourceIds.length)
      throw new Error("The refreshed source list did not match the submitted batch.");
    return submitWithHolds(refreshedIds, retain, submit);
  }
}
