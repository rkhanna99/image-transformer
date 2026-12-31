import { useState } from "react";
import { submitBorderBatch } from "../../lib/toolkitApi";
import { fingerprint } from "../../lib/fingerprint";
import {
  canFallbackToDirectUpload,
  withSourceHolds,
  WorkspaceSourceRemovedError,
} from "../../workspace/stagedSources";
import type { ProcessingJob, WorkspaceImage } from "../../types/toolkit";

interface UseBorderGenerationOptions {
  sources: WorkspaceImage[];
  selectedSource: WorkspaceImage | null;
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  startJob: (
    job: ProcessingJob,
    tool: "border",
    entries: Array<{ id: string; key: string }>,
  ) => Promise<void>;
  setBusy: (busy: boolean) => void;
  setMessage: (message: string) => void;
}

export function useBorderFeature({
  sources,
  selectedSource,
  ensurePreviewSource,
  retainPreviewSource,
  startJob,
  setBusy,
  setMessage,
}: UseBorderGenerationOptions) {
  const [borderSize, setBorderSize] = useState(10);
  const [borderRatio, setBorderRatio] = useState("4:5");
  const generate = async (all: boolean) => {
    const chosen = all ? sources : selectedSource ? [selectedSource] : [];
    if (!chosen.length) return;
    setBusy(true);
    setMessage("");
    try {
      const stagedIds: Array<string | null> = [];
      for (const source of chosen) {
        if (source.previewSourceId) {
          stagedIds.push(source.previewSourceId);
          continue;
        }
        try {
          const sourceId = await ensurePreviewSource(source);
          if (!sourceId) throw new WorkspaceSourceRemovedError();
          stagedIds.push(sourceId);
        } catch (error) {
          if (!canFallbackToDirectUpload(error)) throw error;
          stagedIds.push(null);
        }
      }

      const buildSubmission = (sourceIds: readonly (string | null)[]) => {
        const files: File[] = [];
        sourceIds.forEach((sourceId, index) => {
          if (!sourceId) files.push(chosen[index].file);
        });
        return {
          files,
          payload: {
            clientImageIds: chosen.map((source) => source.id),
            sourceIds: [...sourceIds],
            borderSize,
            aspectRatio: borderRatio,
          },
        };
      };
      const sourceByHandle = new Map<string, WorkspaceImage>();
      stagedIds.forEach((sourceId, index) => {
        if (sourceId && !sourceByHandle.has(sourceId)) sourceByHandle.set(sourceId, chosen[index]);
      });
      const refreshSources = async (sourceIds: readonly (string | null)[]) => {
        const replacements = new Map<string, string | null>();
        for (const sourceId of new Set(sourceIds.filter((id): id is string => !!id))) {
          const source = sourceByHandle.get(sourceId);
          if (!source) {
            replacements.set(sourceId, null);
            continue;
          }
          try {
            const replacement = await ensurePreviewSource(source, true);
            if (!replacement) throw new WorkspaceSourceRemovedError();
            replacements.set(sourceId, replacement);
          } catch (error) {
            if (!canFallbackToDirectUpload(error)) throw error;
            replacements.set(sourceId, null);
          }
        }
        return sourceIds.map((sourceId) => (sourceId ? replacements.get(sourceId) ?? null : null));
      };

      const job: ProcessingJob = await withSourceHolds(
        stagedIds,
        retainPreviewSource,
        (sourceIds) => {
          const submission = buildSubmission(sourceIds);
          return submitBorderBatch(submission.files, submission.payload);
        },
        refreshSources,
      );
      await startJob(
        job,
        "border",
        chosen.map((source) => ({
          id: source.id,
          key: fingerprint(source.id, { borderSize, borderRatio }),
        })),
      );
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Border generation failed.");
    }
  };
  const reset = () => {
    setBorderSize(10);
    setBorderRatio("4:5");
  };
  return { borderSize, borderRatio, setBorderSize, setBorderRatio, generate, reset };
}
