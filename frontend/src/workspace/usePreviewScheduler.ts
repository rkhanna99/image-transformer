import { useCallback, useEffect, useRef } from "react";
import type { ToolId } from "../types/toolkit";

export type PreviewTool = "metadata" | "palette" | "qrcode";

export interface ScheduledPreviewController {
  active: boolean;
  pending: { delayMs: number } | null;
  timer: ReturnType<typeof setTimeout> | null;
}

export interface PreviewScheduler {
  identity: { current: { tool: ToolId; selected: string; pathname: string } };
  controllers: { current: Partial<Record<PreviewTool, ScheduledPreviewController>> };
  dispatchers: { current: Partial<Record<PreviewTool, () => void>> };
  remotePreviewActive: { current: boolean };
  scheduleCurrentPreview: () => void;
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

  const scheduleCurrentPreview = useCallback(() => {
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
  }, []);

  useEffect(
    () => () => {
      Object.values(controllers.current).forEach((controller) => {
        if (controller?.timer) clearTimeout(controller.timer);
        if (controller) {
          controller.timer = null;
          controller.pending = null;
        }
      });
    },
    [],
  );

  return { identity, controllers, dispatchers, remotePreviewActive, scheduleCurrentPreview };
}
