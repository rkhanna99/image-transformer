import { useState } from "react";
import { submitBorderBatch } from "../../lib/toolkitApi";
import { fingerprint } from "../../lib/fingerprint";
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
    const stagedIds = await Promise.all(
      chosen.map(async (source) => {
        if (source.previewSourceId) return source.previewSourceId;
        try {
          return await ensurePreviewSource(source);
        } catch {
          return null;
        }
      }),
    );
    const buildSubmission = () => {
      const files: File[] = [];
      const sourceIds = chosen.map((source, index) => {
        const sourceId = stagedIds[index];
        if (sourceId) return sourceId;
        files.push(source.file);
        return null;
      });
      return {
        files,
        payload: {
          clientImageIds: chosen.map((source) => source.id),
          sourceIds,
          borderSize,
          aspectRatio: borderRatio,
        },
      };
    };
    let releaseHolds: Array<() => void> = [];
    try {
      const submit = () => {
        releaseHolds = [...new Set(stagedIds.filter((value): value is string => !!value))].map(
          (sourceId) => retainPreviewSource(sourceId),
        );
        const submission = buildSubmission();
        return submitBorderBatch(submission.files, submission.payload);
      };
      let job: ProcessingJob;
      try {
        job = await submit();
      } catch (error) {
        if ((error as { status?: number }).status !== 404) throw error;
        releaseHolds.forEach((release) => release());
        releaseHolds = [];
        for (let index = 0; index < chosen.length; index += 1) {
          if (!stagedIds[index]) continue;
          try {
            stagedIds[index] = await ensurePreviewSource(chosen[index], true);
          } catch {
            stagedIds[index] = null;
          }
        }
        job = await submit();
      }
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
    } finally {
      releaseHolds.forEach((release) => release());
    }
  };
  const reset = () => {
    setBorderSize(10);
    setBorderRatio("4:5");
  };
  return { borderSize, borderRatio, setBorderSize, setBorderRatio, generate, reset };
}
