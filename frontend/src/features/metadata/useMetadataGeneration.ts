import { submitMetadataBatch, submitMetadataImage } from "../../lib/toolkitApi";
import { parseRatioDraft } from "../../lib/ratio";
import { metadataFingerprint, metadataPayload } from "./metadataPayload";
import type { ProcessingJob, WorkspaceImage } from "../../types/toolkit";

interface UseMetadataGenerationOptions {
  sources: WorkspaceImage[];
  selectedSource: WorkspaceImage | null;
  selected: string;
  commitAddress: (
    source: WorkspaceImage,
  ) => Promise<{ latitude: number; longitude: number } | null>;
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  startJob: (
    job: ProcessingJob,
    tool: "metadata",
    entries: Array<{ id: string; key: string }>,
  ) => Promise<void>;
  setBusy: (busy: boolean) => void;
  setMessage: (message: string) => void;
}

export function useMetadataGeneration({
  sources,
  selectedSource,
  selected,
  commitAddress,
  ensurePreviewSource,
  retainPreviewSource,
  startJob,
  setBusy,
  setMessage,
}: UseMetadataGenerationOptions) {
  return async (all: boolean) => {
    const chosen = all ? sources : selectedSource ? [selectedSource] : [];
    if (!chosen.length) return;
    const invalidRatio = chosen
      .map((source) => parseRatioDraft(source.metadataDraft.aspectRatio))
      .find((parsed) => parsed.state !== "ready");
    if (invalidRatio) {
      setBusy(false);
      setMessage(invalidRatio.message);
      return;
    }
    setBusy(true);
    setMessage("");
    const resolvedSources: WorkspaceImage[] = [];
    for (const source of chosen) {
      const draft = source.metadataDraft;
      if (draft.address.trim() && (!draft.latitude.trim() || !draft.longitude.trim())) {
        const coordinates = await commitAddress(source);
        if (!coordinates) {
          setBusy(false);
          setMessage(
            "Could not resolve the address. Edit it or enter both coordinates before generating.",
          );
          return;
        }
        resolvedSources.push({
          ...source,
          metadataDraft: {
            ...draft,
            latitude: String(coordinates.latitude),
            longitude: String(coordinates.longitude),
          },
        });
      } else {
        resolvedSources.push(source);
      }
    }
    const snapshots = resolvedSources.map((source) => ({
      source,
      settings: { ...source.metadataDraft, clientImageId: source.id },
      key: metadataFingerprint(source.id, source.metadataDraft),
    }));
    const stagedOverrides = new Map<string, string | null>();
    const heldSourceIds = new Set<string>();
    const releaseHolds: Array<() => void> = [];
    const holdSource = (sourceId: string) => {
      if (!heldSourceIds.has(sourceId)) {
        heldSourceIds.add(sourceId);
        releaseHolds.push(retainPreviewSource(sourceId));
      }
    };
    const tryRegister = async (source: WorkspaceImage, force = false): Promise<string | null> => {
      try {
        return await ensurePreviewSource(source, force);
      } catch {
        return null;
      }
    };
    const buildSubmission = () => {
      const files: File[] = [];
      const images = snapshots.map(({ source, settings }) => {
        const stagedId = stagedOverrides.has(source.id)
          ? stagedOverrides.get(source.id) || null
          : source.previewSourceId || null;
        if (stagedId) {
          holdSource(stagedId);
          return metadataPayload({ ...settings, sourceId: stagedId });
        }
        if (!all) return metadataPayload(settings);
        const fileIndex = files.length;
        files.push(source.file);
        return metadataPayload({ ...settings, fileIndex });
      });
      if (!all && images.length && !images[0].sourceId) files.push(chosen[0].file);
      return { files, images };
    };
    let submittedJob: ProcessingJob | null = null;
    try {
      const activeSource = snapshots.find(({ source }) => source.id === selected)?.source;
      if (activeSource && !activeSource.previewSourceId)
        stagedOverrides.set(activeSource.id, await tryRegister(activeSource));
      const submit = (submission: ReturnType<typeof buildSubmission>) =>
        all
          ? submitMetadataBatch(submission.files, { images: submission.images })
          : submitMetadataImage(submission.files[0] || null, submission.images[0]);
      try {
        submittedJob = await submit(buildSubmission());
      } catch (error) {
        if ((error as { status?: number }).status !== 404) throw error;
        for (const { source } of snapshots) {
          const stagedId = stagedOverrides.has(source.id)
            ? stagedOverrides.get(source.id)
            : source.previewSourceId || null;
          if (stagedId) stagedOverrides.set(source.id, await tryRegister(source, true));
        }
        submittedJob = await submit(buildSubmission());
      }
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Metadata generation failed.");
    } finally {
      releaseHolds.forEach((release) => release());
    }
    if (submittedJob) {
      await startJob(
        submittedJob,
        "metadata",
        snapshots.map(({ source, key }) => ({ id: source.id, key })),
      );
    }
  };
}
