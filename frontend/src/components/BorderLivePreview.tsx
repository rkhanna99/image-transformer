import { useEffect, useRef, useState, type CSSProperties, type SyntheticEvent } from "react";
import { calculateBorderPreviewGeometry } from "../lib/borderPreview";
import type { WorkspaceImage } from "../types/toolkit";

export interface BorderFallbackRequest {
  source: WorkspaceImage;
  forceRefresh: boolean;
  signal: AbortSignal;
}

export function BorderLivePreview({
  source,
  onRequestFallback,
  borderPercent,
  ratio,
  onDimensions,
}: {
  source: WorkspaceImage;
  onRequestFallback: (request: BorderFallbackRequest) => Promise<string | null>;
  borderPercent: number;
  ratio: string;
  onDimensions: (width: number, height: number) => void;
}) {
  const [fallback, setFallback] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState(false);
  const active = useRef(false);
  const forcedRefreshAttempted = useRef(false);
  const fallbackRequestController = useRef<AbortController | null>(null);

  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      fallbackRequestController.current?.abort();
    };
  }, []);

  const previewSource = fallback || source.previewUrl;
  const geometry = source.width && source.height
    ? calculateBorderPreviewGeometry(source.width, source.height, borderPercent, ratio)
    : null;

  const requestFallback = (forceRefresh: boolean) => {
    if (fallbackRequestController.current) return;
    if (forceRefresh) forcedRefreshAttempted.current = true;
    const controller = new AbortController();
    fallbackRequestController.current = controller;

    void onRequestFallback({ source, forceRefresh, signal: controller.signal })
      .then((url) => {
        if (!active.current) return;
        if (url) {
          setFallback(url);
          setPreviewError(false);
        } else {
          setPreviewError(true);
        }
      })
      .catch(() => {
        if (active.current) setPreviewError(true);
      })
      .finally(() => {
        if (fallbackRequestController.current === controller)
          fallbackRequestController.current = null;
      });
  };

  const handleImageError = () => {
    if (fallbackRequestController.current) return;
    if (!fallback) {
      requestFallback(false);
      return;
    }
    if (forcedRefreshAttempted.current) {
      setPreviewError(true);
      return;
    }
    requestFallback(true);
  };

  const updateDimensions = (event: SyntheticEvent<HTMLImageElement>) => {
    const image = event.currentTarget;
    if (
      !fallback &&
      image.naturalWidth > 0 &&
      image.naturalHeight > 0 &&
      (source.width !== image.naturalWidth || source.height !== image.naturalHeight)
    ) {
      onDimensions(image.naturalWidth, image.naturalHeight);
    }
    setPreviewError(false);
  };

  if (!geometry) {
    return (
      <div className="grid justify-items-center gap-2">
        <img
          className="max-h-[65vh] max-w-full rounded-xl object-contain"
          src={previewSource}
          alt={source.name}
          onLoad={updateDimensions}
          onError={handleImageError}
        />
        {previewError && <span className="text-sm text-[var(--fg-secondary)]">This image cannot be previewed in the browser.</span>}
      </div>
    );
  }

  const photoStyle: CSSProperties = {
    left: `${geometry.photoX / geometry.width * 100}%`,
    top: `${geometry.photoY / geometry.height * 100}%`,
    width: `${geometry.photoWidth / geometry.width * 100}%`,
    height: `${geometry.photoHeight / geometry.height * 100}%`,
  };

  return (
    <div
      data-testid="border-live-preview"
      data-output-size={`${geometry.width}x${geometry.height}`}
      data-photo-bounds={`${geometry.photoX},${geometry.photoY},${geometry.photoWidth},${geometry.photoHeight}`}
      className="relative max-h-[65vh] max-w-full overflow-hidden bg-white shadow-lg"
      style={{ width: `min(100%, ${65 * geometry.width / geometry.height}vh)`, aspectRatio: `${geometry.width} / ${geometry.height}` }}
    >
      <img
        src={previewSource}
        alt={`${source.name} with a white border`}
        className="absolute max-h-none max-w-none object-fill"
        style={photoStyle}
        onLoad={updateDimensions}
        onError={handleImageError}
      />
      {previewError && (
        <span className="absolute bottom-2 left-2 rounded bg-white/90 px-2 py-1 text-xs text-black">
          This image cannot be previewed.
        </span>
      )}
    </div>
  );
}
