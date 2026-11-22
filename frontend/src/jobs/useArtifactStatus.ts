import { fingerprint } from "../lib/fingerprint";
import { metadataFingerprint } from "../features/metadata/metadataPayload";
import type { JobArtifact } from "./useJobManager";
import type { ProcessingJob, ToolId, WorkspaceImage } from "../types/toolkit";

interface UseArtifactStatusOptions {
  sources: WorkspaceImage[];
  artifacts: Record<string, JobArtifact>;
  selectedSource: WorkspaceImage | null;
  selectedArtifact?: JobArtifact;
  currentJob: ProcessingJob | null;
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
  currentJob,
  tool,
  borderSize,
  borderRatio,
  paletteCount,
}: UseArtifactStatusOptions) {
  const artifactIsStale = (artifact: JobArtifact) => {
    const source = sources.find((item) => item.id === artifact.imageId);
    if (!source) return false;
    const expected =
      artifact.tool === "metadata"
        ? metadataFingerprint(source.id, source.metadataDraft)
        : artifact.tool === "border"
          ? fingerprint(source.id, { borderSize, borderRatio })
          : artifact.tool === "palette"
            ? fingerprint(source.id, { paletteCount })
            : artifact.fingerprint;
    return artifact.fingerprint !== expected;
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
    currentJob.outputs.some((output) => {
      const id = output.client_image_id;
      if (!id) return false;
      const outputArtifact = Object.values(artifacts).find(
        (artifact) => artifact.job.id === currentJob.id && artifact.imageId === id,
      );
      return !!outputArtifact && artifactIsStale(outputArtifact);
    });

  return {
    currentMetadataArtifact,
    currentBorderArtifact: tool === "border" && currentBorderArtifact,
    currentPaletteArtifact: tool === "palette" && currentPaletteArtifact,
    isStale,
    jobHasStaleOutputs,
  };
}
