import { RATIO_OPTIONS } from "../../components/ToolControls";
import type { MetadataDraft, MetadataSubmission } from "../../types/toolkit";

export function metadataFingerprint(sourceId: string, draft: MetadataDraft) {
  return `${sourceId}:${JSON.stringify(draft)}`;
}

export function metadataPayload(
  settings: MetadataDraft & { clientImageId: string; sourceId?: string; fileIndex?: number },
): MetadataSubmission {
  const ratio = settings.aspectRatio;
  const custom = !RATIO_OPTIONS.slice(0, -1).includes(ratio);
  return {
    ...settings,
    aspectRatio: custom ? "Custom" : ratio === "Default" ? "DEFAULT" : ratio,
    customAspectRatio: custom ? ratio : null,
  };
}
