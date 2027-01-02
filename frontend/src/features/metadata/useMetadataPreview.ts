import { useCallback, useEffect, useRef, useState } from "react";
import { requestMetadataPreview } from "../../lib/toolkitApi";
import { parseRatioDraft } from "../../lib/ratio";
import { metadataFingerprint, metadataPayload } from "./metadataPayload";
import type { PreviewScheduler } from "../../workspace/usePreviewScheduler";
import type {
  MetadataDraft,
  MetadataSubmission,
  ToolId,
  WorkspaceImage,
} from "../../types/toolkit";

type MetadataPreviewJob = {
  revision: number;
  key: string;
  source: WorkspaceImage;
  settings: MetadataSubmission;
  delayMs: number;
  retryCount: number;
};
type MetadataPreviewController = {
  revision: number;
  active: boolean;
  pending: MetadataPreviewJob | null;
  timer: ReturnType<typeof setTimeout> | null;
};
type CachedMetadataPreview = { sourceId: string; url: string };

interface UseMetadataPreviewOptions {
  tool: ToolId;
  pathname: string;
  selected: string;
  selectedSource: WorkspaceImage | null;
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  scheduler: PreviewScheduler;
}

export function useMetadataPreview({
  tool,
  pathname,
  selected,
  selectedSource,
  sourcesRef,
  mountedRef,
  ensurePreviewSource,
  retainPreviewSource,
  scheduler,
}: UseMetadataPreviewOptions) {
  const [preview, setPreview] = useState<{ sourceId: string; key: string; url: string } | null>(
    null,
  );
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const previousDraft = useRef<{ sourceId: string; draft: MetadataDraft } | null>(null);
  const cache = useRef(new Map<string, CachedMetadataPreview>());
  const controller = useRef<MetadataPreviewController>({
    revision: 0,
    active: false,
    pending: null,
    timer: null,
  });
  scheduler.controllers.current.metadata = controller.current;

  const clearSource = useCallback((sourceId: string) => {
    for (const [key, cached] of cache.current) {
      if (cached.sourceId === sourceId) {
        URL.revokeObjectURL(cached.url);
        cache.current.delete(key);
      }
    }
    setPreview((current) => (current?.sourceId === sourceId ? null : current));
  }, []);

  useEffect(
    () => () => {
      if (controller.current.timer) clearTimeout(controller.current.timer);
      controller.current.timer = null;
      controller.current.revision += 1;
      controller.current.pending = null;
      cache.current.forEach((cached) => URL.revokeObjectURL(cached.url));
      cache.current.clear();
    },
    [],
  );

  useEffect(() => {
    const activeController = controller.current;
    activeController.revision += 1;
    const revision = activeController.revision;
    if (activeController.timer) clearTimeout(activeController.timer);
    activeController.timer = null;
    activeController.pending = null;

    const source = selectedSource;
    if (tool !== "metadata" || pathname.startsWith("/results/") || !source) {
      setPending(false);
      return;
    }

    const key = metadataFingerprint(source.id, source.metadataDraft);
    const parsedRatio = parseRatioDraft(source.metadataDraft.aspectRatio);
    if (parsedRatio.state !== "ready") {
      previousDraft.current = { sourceId: source.id, draft: source.metadataDraft };
      setPreview(null);
      setPending(false);
      setError("");
      return;
    }
    const cached = cache.current.get(key);
    if (cached) {
      cache.current.delete(key);
      cache.current.set(key, cached);
      setPreview({ sourceId: source.id, key, url: cached.url });
      setPending(false);
      setError("");
      previousDraft.current = { sourceId: source.id, draft: source.metadataDraft };
      return;
    }

    const previous = previousDraft.current;
    const changedFields =
      previous?.sourceId === source.id
        ? (Object.keys(source.metadataDraft) as Array<keyof MetadataDraft>).filter(
            (field) => source.metadataDraft[field] !== previous.draft[field],
          )
        : [];
    const textFields: Array<keyof MetadataDraft> = [
      "photoName",
      "address",
      "latitude",
      "longitude",
    ];
    const textOnlyChange =
      changedFields.length > 0 && changedFields.every((field) => textFields.includes(field));
    previousDraft.current = { sourceId: source.id, draft: source.metadataDraft };
    setError("");
    setPending(true);

    const job: MetadataPreviewJob = {
      revision,
      key,
      source,
      settings: metadataPayload({ ...source.metadataDraft, clientImageId: source.id }),
      delayMs: textOnlyChange ? 200 : 0,
      retryCount: 0,
    };
    activeController.pending = job;

    const isCurrent = (candidate: MetadataPreviewJob) => {
      const identity = scheduler.identity.current;
      const latestSource = sourcesRef.current.find((item) => item.id === candidate.source.id);
      return (
        mountedRef.current &&
        activeController.revision === candidate.revision &&
        identity.tool === "metadata" &&
        !identity.pathname.startsWith("/results/") &&
        identity.selected === candidate.source.id &&
        !!latestSource &&
        metadataFingerprint(latestSource.id, latestSource.metadataDraft) === candidate.key
      );
    };

    const renderNext = () => {
      if (activeController.active || scheduler.remotePreviewActive.current) return;
      const currentJob = activeController.pending;
      if (!currentJob) return;
      activeController.pending = null;
      activeController.active = true;
      scheduler.remotePreviewActive.current = true;
      const sourceReleases: Array<() => void> = [];
      const heldSourceIds = new Set<string>();
      const holdSource = (sourceId: string) => {
        if (!heldSourceIds.has(sourceId)) {
          heldSourceIds.add(sourceId);
          sourceReleases.push(retainPreviewSource(sourceId));
        }
      };

      void (async () => {
        try {
          let sourceId = await ensurePreviewSource(currentJob.source);
          if (!sourceId || !isCurrent(currentJob)) return;
          holdSource(sourceId);
          let result: Blob;
          try {
            result = await requestMetadataPreview(
              sourceId,
              currentJob.revision,
              currentJob.settings,
            );
          } catch (requestError) {
            if ((requestError as { status?: number }).status !== 404 || !isCurrent(currentJob))
              throw requestError;
            sourceId = await ensurePreviewSource(currentJob.source, true);
            if (!sourceId || !isCurrent(currentJob)) return;
            holdSource(sourceId);
            result = await requestMetadataPreview(
              sourceId,
              currentJob.revision,
              currentJob.settings,
            );
          }
          if (!isCurrent(currentJob)) return;

          const previewUrl = URL.createObjectURL(result);
          const oldPreview = cache.current.get(currentJob.key);
          if (oldPreview && oldPreview.url !== previewUrl) URL.revokeObjectURL(oldPreview.url);
          cache.current.delete(currentJob.key);
          cache.current.set(currentJob.key, { sourceId: currentJob.source.id, url: previewUrl });
          while (cache.current.size > 4) {
            const oldestKey = cache.current.keys().next().value;
            if (!oldestKey) break;
            const oldest = cache.current.get(oldestKey);
            if (oldest) URL.revokeObjectURL(oldest.url);
            cache.current.delete(oldestKey);
          }
          setPreview({ sourceId: currentJob.source.id, key: currentJob.key, url: previewUrl });
          setError("");
        } catch (requestError) {
          if (isCurrent(currentJob)) {
            if ((requestError as { status?: number }).status === 429 && currentJob.retryCount < 2) {
              activeController.pending = {
                ...currentJob,
                delayMs: 1000,
                retryCount: currentJob.retryCount + 1,
              };
            } else {
              setError(
                requestError instanceof Error ? requestError.message : "Metadata preview failed.",
              );
            }
          }
        } finally {
          sourceReleases.forEach((release) => release());
          activeController.active = false;
          scheduler.remotePreviewActive.current = false;
          scheduler.scheduleCurrentPreview();
          if (!activeController.pending && isCurrent(currentJob)) setPending(false);
        }
      })();
    };

    scheduler.dispatchers.current.metadata = renderNext;
    activeController.timer = setTimeout(() => {
      activeController.timer = null;
      renderNext();
    }, job.delayMs);
    return () => {
      if (activeController.timer) clearTimeout(activeController.timer);
      activeController.timer = null;
      if (scheduler.dispatchers.current.metadata === renderNext)
        delete scheduler.dispatchers.current.metadata;
    };
  }, [tool, pathname, selected, selectedSource?.metadataDraft, clearSource]);

  return { preview, pending, error, cache, clearSource };
}
