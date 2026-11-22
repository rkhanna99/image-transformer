import { useState } from "react";
import { usePalettePreview } from "./usePalettePreview";
import { usePaletteGeneration } from "./usePaletteGeneration";
import type { PreviewScheduler } from "../../workspace/usePreviewScheduler";
import type { JobArtifact } from "../../jobs/useJobManager";
import type { ToolId, WorkspaceImage } from "../../types/toolkit";

interface UsePaletteFeatureOptions {
  tool: ToolId;
  pathname: string;
  selected: string;
  selectedSource: WorkspaceImage | null;
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  scheduler: PreviewScheduler;
  updateArtifact: (tool: "palette", id: string, artifact: JobArtifact) => void;
  setBusy: (busy: boolean) => void;
  setMessage: (message: string) => void;
}

export function usePaletteFeature({
  tool,
  pathname,
  selected,
  selectedSource,
  sourcesRef,
  mountedRef,
  ensurePreviewSource,
  retainPreviewSource,
  scheduler,
  updateArtifact,
  setBusy,
  setMessage,
}: UsePaletteFeatureOptions) {
  const [count, setCount] = useState(7);
  const [dispatchRevision, setDispatchRevision] = useState(0);
  const preview = usePalettePreview({
    tool,
    pathname,
    selected,
    selectedSource,
    sourcesRef,
    mountedRef,
    ensurePreviewSource,
    retainPreviewSource,
    scheduler,
    count,
    dispatchRevision,
  });
  const generate = usePaletteGeneration({
    selectedSource,
    sourcesRef,
    count,
    ensurePreviewSource,
    retainPreviewSource,
    updateArtifact,
    setBusy,
    setMessage,
  });
  return {
    ...preview,
    count,
    setCount,
    dispatchAfterInteraction: () => setDispatchRevision((revision) => revision + 1),
    generate,
  };
}
