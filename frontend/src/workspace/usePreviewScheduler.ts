import { useCallback, useEffect, useRef } from "react";
import type { ToolId } from "../types/toolkit";
import { PreviewQueue } from "./previewQueue";

export type PreviewTool = "metadata" | "palette" | "qrcode";

export interface ScheduledPreviewController {
  active: boolean;
  pending: { delayMs: number } | null;
  timer: ReturnType<typeof setTimeout> | null;
}

export interface PreviewQueueCallbacks {
  schedule<T>(
    key: string,
    delayMs: number,
    run: (signal: AbortSignal) => Promise<T>,
    onSuccess?: (value: T) => void,
    onError?: (error: unknown) => void,
  ): void;
  invalidate(): void;
}

export interface PreviewScheduler {
  identity: { current: { tool: ToolId; selected: string; pathname: string } };
  controllers: { current: Partial<Record<PreviewTool, ScheduledPreviewController>> };
  dispatchers: { current: Partial<Record<PreviewTool, () => void>> };
  remotePreviewActive: { current: boolean };
  queue: PreviewQueueCallbacks;
  scheduleCurrentPreview: () => void;
}

function identityKey(identity: { tool: ToolId; selected: string; pathname: string }): string {
  return JSON.stringify([identity.tool, identity.selected, identity.pathname]);
}

export function usePreviewScheduler(
  tool: ToolId,
  selected: string,
  pathname: string,
): PreviewScheduler {
  const identity = useRef({ tool, selected, pathname });
  identity.current = { tool, selected, pathname };
  const controllers = useRef<Partial<Record<PreviewTool, ScheduledPreviewController>>>({});
  const dispatchers = useRef<Partial<Record<PreviewTool, () => void>>>({});
  const remotePreviewActive = useRef(false);
  const wakeScheduler = useRef<(() => void) | null>(null);
  const queueRef = useRef<PreviewQueue | null>(null);
  if (!queueRef.current) {
    queueRef.current = new PreviewQueue({
      busy: remotePreviewActive,
      onSettled: () => wakeScheduler.current?.(),
    });
  }
  const queue = queueRef.current;

  const schedule = useCallback<PreviewQueueCallbacks["schedule"]>(
    (key, delayMs, run, onSuccess, onError) => {
      const snapshot = { ...identity.current };
      queue.schedule({
        identity: identityKey(snapshot),
        key,
        delayMs,
        run,
        isCurrent: () =>
          identity.current.tool === snapshot.tool &&
          identity.current.selected === snapshot.selected &&
          identity.current.pathname === snapshot.pathname,
        onSuccess,
        onError,
      });
    },
    [queue],
  );

  const invalidate = useCallback(() => {
    queue.invalidate(identityKey(identity.current));
  }, [queue]);

  const scheduleCurrentPreview = useCallback(() => {
    queue.wake();
    const current = identity.current;
    const currentTool = current.tool;
    if (currentTool !== "metadata" && currentTool !== "palette" && currentTool !== "qrcode") return;
    const controller = controllers.current[currentTool];
    const dispatcher = dispatchers.current[currentTool];
    if (!controller?.pending || !dispatcher || controller.timer) return;
    controller.timer = setTimeout(() => {
      controller.timer = null;
      if (identity.current.tool === currentTool) dispatchers.current[currentTool]?.();
    }, controller.pending.delayMs);
  }, [queue]);
  wakeScheduler.current = scheduleCurrentPreview;

  useEffect(() => {
    queue.invalidateExcept(identityKey(identity.current));
  }, [queue, tool, selected, pathname]);

  useEffect(() => {
    queue.activate();
    return () => {
      queue.dispose();
      Object.values(controllers.current).forEach((controller) => {
        if (controller?.timer) clearTimeout(controller.timer);
        if (controller) {
          controller.timer = null;
          controller.pending = null;
        }
      });
    };
  }, [queue]);

  const queueCallbacksRef = useRef<PreviewQueueCallbacks | null>(null);
  if (!queueCallbacksRef.current) queueCallbacksRef.current = { schedule, invalidate };

  return {
    identity,
    controllers,
    dispatchers,
    remotePreviewActive,
    queue: queueCallbacksRef.current,
    scheduleCurrentPreview,
  };
}
