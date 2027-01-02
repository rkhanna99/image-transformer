import { parseRatioDraft } from "../../lib/ratio";
import type { MetadataDraft, MetadataSubmission } from "../../types/toolkit";

export function metadataFingerprint(sourceId: string, draft: MetadataDraft) {
  return `${sourceId}:${JSON.stringify(draft)}`;
}

export function metadataPayload(
  settings: MetadataDraft & { clientImageId: string; sourceId?: string; fileIndex?: number },
): MetadataSubmission {
  const parsed = parseRatioDraft(settings.aspectRatio);
  if (parsed.state !== "ready") throw new Error(parsed.message);
  const custom = parsed.kind === "custom";
  const ratio = parsed.value;
  return {
    ...settings,
    aspectRatio: custom ? "Custom" : parsed.kind === "default" ? "DEFAULT" : ratio,
    customAspectRatio: custom ? ratio : null,
  };
}
