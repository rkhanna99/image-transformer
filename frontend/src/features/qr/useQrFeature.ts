import { useCallback, useEffect, useRef, useState } from "react";
import { requestQrCode } from "../../lib/toolkitApi";
import { fingerprint } from "../../lib/fingerprint";
import type { PreviewScheduler } from "../../workspace/usePreviewScheduler";
import type { QrCodeResult, ToolId, WorkspaceImage } from "../../types/toolkit";

type QrPreviewJob = {
  revision: number;
  key: string;
  url: string;
  format: "PNG" | "JPEG";
  transparent: boolean;
  useReference: boolean;
  referenceId: string;
  manualColors: boolean;
  colors: { foreground: string; background: string };
  delayMs: number;
  retryCount: number;
};
type QrPreviewController = {
  revision: number;
  active: boolean;
  pending: QrPreviewJob | null;
  timer: ReturnType<typeof setTimeout> | null;
};
type QrPreviewState = { key: string; result: QrCodeResult };

interface UseQrFeatureOptions {
  tool: ToolId;
  pathname: string;
  sourcesRef: { current: WorkspaceImage[] };
  mountedRef: { current: boolean };
  ensurePreviewSource: (source: WorkspaceImage, force?: boolean) => Promise<string | null>;
  retainPreviewSource: (sourceId: string) => () => void;
  scheduler: PreviewScheduler;
  setMessage: (message: string) => void;
}

function isValidQrDraft(value: string) {
  if (!value.trim() || /\s|[\u0000-\u001F]/.test(value)) return false;
  const explicitAuthority = /^https?:\/\/([^/?#]*)/i.exec(value);
  if (!explicitAuthority || !explicitAuthority[1] || explicitAuthority[1].includes("@")) return false;
  try {
    const url = new URL(value);
    return (
      ["http:", "https:"].includes(url.protocol) && !!url.hostname && !url.username && !url.password
    );
  } catch {
    return false;
  }
}

export function useQrFeature({
  tool,
  pathname,
  sourcesRef,
  mountedRef,
  ensurePreviewSource,
  retainPreviewSource,
  scheduler,
  setMessage,
}: UseQrFeatureOptions) {
  const [url, setUrl] = useState("");
  const [format, setFormat] = useState<"PNG" | "JPEG">("PNG");
  const [transparent, setTransparent] = useState(false);
  const [useReference, setUseReference] = useState(false);
  const [referenceId, setReferenceId] = useState("");
  const [colors, setColors] = useState({ foreground: "#111827", background: "#FFFFFF" });
  const [initialColors, setInitialColors] = useState({
    foreground: "#111827",
    background: "#FFFFFF",
  });
  const [result, setResult] = useState<QrCodeResult | null>(null);
  const [resultKey, setResultKey] = useState("");
  const [dirty, setDirty] = useState(false);
  const [manualColors, setManualColors] = useState(false);
  const [preview, setPreview] = useState<QrPreviewState | null>(null);
  const [previewPending, setPreviewPending] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [retryRevision, setRetryRevision] = useState(0);
  const previewCache = useRef(new Map<string, QrCodeResult>());
  const controller = useRef<QrPreviewController>({
    revision: 0,
    active: false,
    pending: null,
    timer: null,
  });
  const draftKeyRef = useRef("");
  const promotionKeyRef = useRef("");
  scheduler.controllers.current.qrcode = controller.current;

  const settingsKey = fingerprint("qr", {
    url,
    useReference,
    referenceId: useReference ? referenceId : "",
    format,
    transparent,
    manualColors,
    colors: manualColors ? colors : null,
  });
  draftKeyRef.current = settingsKey;
  const stale = !!result && resultKey !== settingsKey;
  const currentPreview = !isValidQrDraft(url)
    ? null
    : preview?.key === settingsKey
      ? preview.result
      : resultKey === settingsKey
        ? result
        : null;

  const promote = (key: string, nextResult: QrCodeResult) => {
    promotionKeyRef.current = "";
    setResult(nextResult);
    setResultKey(key);
    setDirty(false);
    setMessage("");
  };

  const generate = () => {
    if (!isValidQrDraft(url)) {
      setPreviewError(
        url.trim()
          ? "Enter an absolute HTTP(S) URL with a hostname."
          : "Enter a URL to create a QR code.",
      );
      return;
    }
    const key = settingsKey;
    const visible = previewCache.current.get(key) || (preview?.key === key ? preview.result : null);
    if (visible) {
      promote(key, visible);
      return;
    }
    promotionKeyRef.current = key;
    setPreviewError("");
    setMessage("Preparing the current QR preview for download…");
    if (!previewPending) setRetryRevision((revision) => revision + 1);
  };

  const reset = () => {
    setUrl("");
    setFormat("PNG");
    setTransparent(false);
    setUseReference(false);
    setReferenceId("");
    setManualColors(false);
    setColors(initialColors);
    setDirty(false);
    setPreview(null);
    setResult(null);
    setResultKey("");
    setPreviewError("");
    setMessage("");
  };

  const clearReferenceIfMatches = useCallback(
    (sourceId: string) => {
      if (referenceId === sourceId) {
        setReferenceId("");
        setUseReference(false);
      }
    },
    [referenceId],
  );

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

    if (promotionKeyRef.current && promotionKeyRef.current !== settingsKey)
      promotionKeyRef.current = "";
    if (tool !== "qrcode" || pathname.startsWith("/results/")) {
      setPreviewPending(false);
      return;
    }
    const trimmedUrl = url.trim();
    if (!trimmedUrl) {
      setPreviewPending(false);
      setPreviewError("");
      setPreview(null);
      setResult(null);
      setResultKey("");
      return;
    }
    if (!isValidQrDraft(url)) {
      setPreviewPending(false);
      setPreviewError("Enter an absolute HTTP(S) URL with a hostname.");
      return;
    }

    const key = settingsKey;
    const cached = previewCache.current.get(key);
    if (cached) {
      previewCache.current.delete(key);
      previewCache.current.set(key, cached);
      setPreview({ key, result: cached });
      setPreviewPending(false);
      setPreviewError("");
      if (!manualColors) {
        setColors({ foreground: cached.foreground, background: cached.background });
        setInitialColors({ foreground: cached.foreground, background: cached.background });
      }
      if (promotionKeyRef.current === key) promote(key, cached);
      return;
    }

    setPreviewPending(true);
    setPreviewError("");
    activeController.pending = {
      revision,
      key,
      url,
      format,
      transparent,
      useReference,
      referenceId,
      manualColors,
      colors: { ...colors },
      delayMs: 200,
      retryCount: 0,
    };

    const isCurrent = (candidate: QrPreviewJob) => {
      const identity = scheduler.identity.current;
      return (
        mountedRef.current &&
        activeController.revision === candidate.revision &&
        identity.tool === "qrcode" &&
        !identity.pathname.startsWith("/results/") &&
        draftKeyRef.current === candidate.key
      );
    };
    const runNext = () => {
      if (activeController.active || scheduler.remotePreviewActive.current) return;
      const candidate = activeController.pending;
      if (!candidate) return;
      activeController.pending = null;
      activeController.active = true;
      scheduler.remotePreviewActive.current = true;
      void (async () => {
        try {
          const form = new FormData();
          form.append("url", candidate.url);
          form.append("format", candidate.format.toLowerCase());
          form.append("transparent_background", String(candidate.transparent));
          if (candidate.manualColors) {
            form.append("foreground", candidate.colors.foreground);
            form.append("background", candidate.colors.background);
          }
          if (candidate.useReference && candidate.referenceId) {
            const reference = sourcesRef.current.find((item) => item.id === candidate.referenceId);
            if (!reference) throw new Error("Choose an available reference image.");
            const heldIds = new Set<string>();
            const releaseHolds: Array<() => void> = [];
            const holdSource = (sourceId: string) => {
              if (!heldIds.has(sourceId)) {
                heldIds.add(sourceId);
                releaseHolds.push(retainPreviewSource(sourceId));
              }
            };
            const useUploadedReference = () => {
              form.delete("reference_source_id");
              form.set("reference_image", reference.file);
            };
            try {
              let sourceId: string | null = null;
              try {
                sourceId = await ensurePreviewSource(reference);
              } catch {
                // Preserve the multipart upload fallback when staging is unavailable.
              }
              if (!isCurrent(candidate)) return;
              let nextResult: QrCodeResult;
              if (!sourceId) {
                useUploadedReference();
                nextResult = await requestQrCode(form);
              } else {
                holdSource(sourceId);
                form.append("reference_source_id", sourceId);
                try {
                  nextResult = await requestQrCode(form);
                } catch (requestError) {
                  if ((requestError as { status?: number }).status !== 404 || !isCurrent(candidate))
                    throw requestError;
                  let replacementId: string | null = null;
                  try {
                    replacementId = await ensurePreviewSource(reference, true);
                  } catch {
                    // Preserve the multipart upload fallback when re-staging is unavailable.
                  }
                  if (!isCurrent(candidate)) return;
                  if (replacementId) {
                    holdSource(replacementId);
                    form.set("reference_source_id", replacementId);
                    try {
                      nextResult = await requestQrCode(form);
                    } catch (retryError) {
                      if ((retryError as { status?: number }).status !== 404) throw retryError;
                      useUploadedReference();
                      nextResult = await requestQrCode(form);
                    }
                  } else {
                    useUploadedReference();
                    nextResult = await requestQrCode(form);
                  }
                }
              }
              if (!isCurrent(candidate)) return;
              publishQrPreview(candidate, nextResult);
            } finally {
              releaseHolds.forEach((release) => release());
            }
          } else {
            const nextResult = await requestQrCode(form);
            if (!isCurrent(candidate)) return;
            publishQrPreview(candidate, nextResult);
          }
        } catch (requestError) {
          if (isCurrent(candidate)) {
            if ((requestError as { status?: number }).status === 429 && candidate.retryCount < 2) {
              activeController.pending = {
                ...candidate,
                delayMs: 1000,
                retryCount: candidate.retryCount + 1,
              };
            } else {
              setPreviewError(
                requestError instanceof Error ? requestError.message : "QR preview failed.",
              );
            }
          }
        } finally {
          activeController.active = false;
          scheduler.remotePreviewActive.current = false;
          scheduler.scheduleCurrentPreview();
          if (!activeController.pending && isCurrent(candidate)) setPreviewPending(false);
        }
      })();
    };
    const publishQrPreview = (candidate: QrPreviewJob, nextResult: QrCodeResult) => {
      previewCache.current.delete(candidate.key);
      previewCache.current.set(candidate.key, nextResult);
      while (previewCache.current.size > 6) {
        const oldest = previewCache.current.keys().next().value;
        if (!oldest) break;
        previewCache.current.delete(oldest);
      }
      setPreview({ key: candidate.key, result: nextResult });
      setPreviewError("");
      if (!candidate.manualColors) {
        setColors({ foreground: nextResult.foreground, background: nextResult.background });
        setInitialColors({ foreground: nextResult.foreground, background: nextResult.background });
      }
      setDirty(false);
      if (promotionKeyRef.current === candidate.key) {
        promote(candidate.key, nextResult);
        setMessage("");
      }
    };
    scheduler.dispatchers.current.qrcode = runNext;
    activeController.timer = setTimeout(() => {
      activeController.timer = null;
      runNext();
    }, 200);
    return () => {
      if (activeController.timer) clearTimeout(activeController.timer);
      activeController.timer = null;
      if (scheduler.dispatchers.current.qrcode === runNext)
        delete scheduler.dispatchers.current.qrcode;
    };
  }, [tool, pathname, settingsKey, retryRevision]);

  return {
    url,
    setUrl,
    validUrl: isValidQrDraft(url),
    format,
    setFormat,
    transparent,
    setTransparent,
    useReference,
    setUseReference,
    referenceId,
    setReferenceId,
    colors,
    setColors,
    initialColors,
    result,
    resultKey,
    dirty,
    setDirty,
    manualColors,
    setManualColors,
    preview,
    previewPending,
    previewError,
    setPreviewError,
    previewCache,
    settingsKey,
    stale,
    currentPreview,
    generate,
    reset,
    clearReferenceIfMatches,
  };
}
