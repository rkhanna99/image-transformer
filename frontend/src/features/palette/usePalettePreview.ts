import { useEffect, useRef, useState } from "react";
import { requestPalettePreview } from "../../lib/toolkitApi";
import type { PreviewScheduler } from "../../workspace/usePreviewScheduler";
import type { PalettePreviewResponse, ToolId, WorkspaceImage } from "../../types/toolkit";

type PalettePreviewJob = {
  revision: number;
  source: WorkspaceImage;
  count: number;
  key: string;
  delayMs: number;
  retryCount: number;
};
type PalettePreviewController = {
  revision: number;
  active: boolean;
  pending: PalettePreviewJob | null;
  timer: ReturnType<typeof setTimeout> | null;
};

interface UsePalettePreviewOptions {
  tool: ToolId;
  pathname: string;
  selected: string;
  selectedSource: WorkspaceImage | null;
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  scheduler: PreviewScheduler;
  count: number;
  dispatchRevision: number;
}

export function usePalettePreview({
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
}: UsePalettePreviewOptions) {
  const [preview, setPreview] = useState<PalettePreviewResponse | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const cache = useRef(new Map<string, PalettePreviewResponse>());
  const controller = useRef<PalettePreviewController>({
    revision: 0,
    active: false,
    pending: null,
    timer: null,
  });
  scheduler.controllers.current.palette = controller.current;

  useEffect(
    () => () => {
      const activeController = controller.current;
      if (activeController.timer) clearTimeout(activeController.timer);
      activeController.timer = null;
      activeController.revision += 1;
      activeController.pending = null;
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
    if (tool !== "palette" || pathname.startsWith("/results/") || !source) {
      setPending(false);
      return;
    }

    const key = `${source.id}:${count}`;
    const cached = cache.current.get(key);
    if (cached && (!source.previewSourceId || cached.source_id === source.previewSourceId)) {
      cache.current.delete(key);
      cache.current.set(key, cached);
      setPreview(cached);
      setPending(false);
      setError("");
      return;
    }

    setPending(true);
    setError("");
    activeController.pending = { revision, source, count, key, delayMs: 250, retryCount: 0 };

    const isCurrent = (candidate: PalettePreviewJob) => {
      const identity = scheduler.identity.current;
      return (
        mountedRef.current &&
        activeController.revision === candidate.revision &&
        identity.tool === "palette" &&
        !identity.pathname.startsWith("/results/") &&
        identity.selected === candidate.source.id &&
        `${candidate.source.id}:${count}` === candidate.key
      );
    };

    const runNext = () => {
      if (activeController.active || scheduler.remotePreviewActive.current) return;
      const candidate = activeController.pending;
      if (!candidate) return;
      activeController.pending = null;
      activeController.active = true;
      scheduler.remotePreviewActive.current = true;
      const heldSourceIds = new Set<string>();
      const sourceReleases: Array<() => void> = [];
      const holdSource = (sourceId: string) => {
        if (!heldSourceIds.has(sourceId)) {
          heldSourceIds.add(sourceId);
          sourceReleases.push(retainPreviewSource(sourceId));
        }
      };
      void (async () => {
        try {
          let sourceId = await ensurePreviewSource(candidate.source);
          if (!sourceId || !isCurrent(candidate)) return;
          holdSource(sourceId);
          let result: PalettePreviewResponse;
          try {
            result = await requestPalettePreview(sourceId, candidate.count);
          } catch (requestError) {
            if ((requestError as { status?: number }).status !== 404 || !isCurrent(candidate))
              throw requestError;
            sourceId = await ensurePreviewSource(candidate.source, true);
            if (!sourceId || !isCurrent(candidate)) return;
            holdSource(sourceId);
            result = await requestPalettePreview(sourceId, candidate.count);
          }
          if (!isCurrent(candidate)) return;
          cache.current.delete(candidate.key);
          cache.current.set(candidate.key, result);
          while (cache.current.size > 12) {
            const oldest = cache.current.keys().next().value;
            if (!oldest) break;
            cache.current.delete(oldest);
          }
          setPreview(result);
          setError("");
        } catch (requestError) {
          if (isCurrent(candidate)) {
            if ((requestError as { status?: number }).status === 429 && candidate.retryCount < 2) {
              activeController.pending = {
                ...candidate,
                delayMs: 1000,
                retryCount: candidate.retryCount + 1,
              };
            } else {
              setError(
                requestError instanceof Error ? requestError.message : "Palette preview failed.",
              );
            }
          }
        } finally {
          sourceReleases.forEach((release) => release());
          activeController.active = false;
          scheduler.remotePreviewActive.current = false;
          scheduler.scheduleCurrentPreview();
          if (!activeController.pending && isCurrent(candidate)) setPending(false);
        }
      })();
    };

    scheduler.dispatchers.current.palette = runNext;
    activeController.timer = setTimeout(() => {
      activeController.timer = null;
      runNext();
    }, activeController.pending.delayMs);
    return () => {
      if (activeController.timer) clearTimeout(activeController.timer);
      activeController.timer = null;
      if (scheduler.dispatchers.current.palette === runNext)
        delete scheduler.dispatchers.current.palette;
    };
  }, [tool, pathname, selected, selectedSource?.previewSourceId, count, dispatchRevision]);

  return { preview, pending, error, cache };
}
