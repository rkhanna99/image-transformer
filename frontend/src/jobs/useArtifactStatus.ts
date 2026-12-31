import { fingerprint } from "../lib/fingerprint";
import { metadataFingerprint } from "../features/metadata/metadataPayload";
import type { JobArtifact, JobSnapshotMember } from "./useJobManager";
import type { ProcessingJob, ToolId, WorkspaceImage } from "../types/toolkit";

interface UseArtifactStatusOptions {
  sources: WorkspaceImage[];
  artifacts: Record<string, JobArtifact>;
  selectedSource: WorkspaceImage | null;
  selectedArtifact?: JobArtifact;
  selectedBatch?: readonly JobSnapshotMember[];
  currentJob: ProcessingJob | null;
  isSavedResult: boolean;
  tool: ToolId;
  borderSize: number;
  borderRatio: string;
  paletteCount: number;
}

export function useArtifactStatus({
  sources,
  artifacts,
  selectedSource,
  selectedArtifact,
  selectedBatch,
  currentJob,
  isSavedResult,
  tool,
  borderSize,
  borderRatio,
  paletteCount,
}: UseArtifactStatusOptions) {
  const currentFingerprint = (targetTool: ToolId, source: WorkspaceImage) =>
    targetTool === "metadata"
      ? metadataFingerprint(source.id, source.metadataDraft)
      : targetTool === "border"
        ? fingerprint(source.id, { borderSize, borderRatio })
        : targetTool === "palette"
          ? fingerprint(source.id, { paletteCount })
          : undefined;

  const artifactIsStale = (artifact: JobArtifact) => {
    const source = sources.find((item) => item.id === artifact.imageId);
    if (!source) return true;
    const expected = artifact.tool ? currentFingerprint(artifact.tool, source) : undefined;
    return expected !== undefined && artifact.fingerprint !== expected;
  };

  const currentMetadataArtifact =
    !!selectedSource &&
    !!selectedArtifact &&
    selectedArtifact.fingerprint ===
      metadataFingerprint(selectedSource.id, selectedSource.metadataDraft);
  const currentBorderArtifact =
    !!selectedSource &&
    !!selectedArtifact &&
    selectedArtifact.fingerprint === fingerprint(selectedSource.id, { borderSize, borderRatio });
  const currentPaletteArtifact =
    !!selectedSource &&
    !!selectedArtifact &&
    selectedArtifact.fingerprint === fingerprint(selectedSource.id, { paletteCount });
  const isStale = !!selectedArtifact && artifactIsStale(selectedArtifact);
  const jobHasStaleOutputs =
    !!currentJob &&
    !isSavedResult &&
    (tool === "metadata" || tool === "border"
      ? !selectedBatch?.length ||
        selectedBatch.some(({ id, key }) => {
          const source = sources.find((item) => item.id === id);
          if (!source) return true;
          return currentFingerprint(tool, source) !== key;
        })
      : currentJob.outputs.some((output) => {
          const id = output.client_image_id;
          if (!id) return false;
          const outputArtifact = Object.values(artifacts).find(
            (artifact) => artifact.job.id === currentJob.id && artifact.imageId === id,
          );
          return !!outputArtifact && artifactIsStale(outputArtifact);
        }));

  return {
    currentMetadataArtifact,
    currentBorderArtifact: tool === "border" && currentBorderArtifact,
    currentPaletteArtifact: tool === "palette" && currentPaletteArtifact,
    isStale,
    jobHasStaleOutputs,
  };
}
