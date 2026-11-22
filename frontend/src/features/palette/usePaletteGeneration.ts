import { submitPalette } from "../../lib/toolkitApi";
import { fingerprint } from "../../lib/fingerprint";
import type { JobArtifact } from "../../jobs/useJobManager";
import type { ProcessingJob, WorkspaceImage } from "../../types/toolkit";

interface UsePaletteGenerationOptions {
  selectedSource: WorkspaceImage | null;
  sourcesRef: { current: WorkspaceImage[] };
  count: number;
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  updateArtifact: (tool: "palette", id: string, artifact: JobArtifact) => void;
  setBusy: (busy: boolean) => void;
  setMessage: (message: string) => void;
}

export function usePaletteGeneration({
  selectedSource,
  sourcesRef,
  count,
  ensurePreviewSource,
  retainPreviewSource,
  updateArtifact,
  setBusy,
  setMessage,
}: UsePaletteGenerationOptions) {
  return async () => {
    if (!selectedSource) return;
    setBusy(true);
    setMessage("");
    const source = selectedSource;
    const key = fingerprint(source.id, { paletteCount: count });
    try {
      let sourceId = source.previewSourceId;
      if (!sourceId) {
        try {
          sourceId = (await ensurePreviewSource(source)) || undefined;
        } catch {
          sourceId = undefined;
        }
      }
      let job: ProcessingJob;
      const releaseSource = sourceId ? retainPreviewSource(sourceId) : null;
      try {
        try {
          job = await submitPalette(sourceId ? null : source.file, count, source.id, sourceId);
        } catch (error) {
          if (!sourceId || (error as { status?: number }).status !== 404) throw error;
          let replacementId: string | undefined;
          try {
            replacementId = (await ensurePreviewSource(source, true)) || undefined;
          } catch {
            replacementId = undefined;
          }
          if (replacementId) {
            const releaseReplacement = retainPreviewSource(replacementId);
            try {
              job = await submitPalette(null, count, source.id, replacementId);
            } catch (retryError) {
              if ((retryError as { status?: number }).status !== 404) throw retryError;
              job = await submitPalette(source.file, count, source.id);
            } finally {
              releaseReplacement();
            }
          } else {
            job = await submitPalette(source.file, count, source.id);
          }
        }
      } finally {
        releaseSource?.();
      }
      if (sourcesRef.current.some((item) => item.id === source.id))
        updateArtifact("palette", source.id, {
          job,
          index: 0,
          fingerprint: key,
          imageId: source.id,
          tool: "palette",
        });
      setBusy(false);
      setMessage("Palette generated from the original image.");
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Palette extraction failed.");
    }
  };
}
