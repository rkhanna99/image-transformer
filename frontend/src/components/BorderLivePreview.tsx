import { useRef, useState, type CSSProperties, type SyntheticEvent } from "react";
import { calculateBorderPreviewGeometry } from "../lib/borderPreview";

export function BorderLivePreview({
  src,
  fallbackSrc,
  onRequestFallback,
  name,
  width,
  height,
  borderPercent,
  ratio,
  onDimensions,
}: {
  src: string;
  fallbackSrc?: string;
  onRequestFallback?: () => Promise<string | null>;
  name: string;
  width: number | null;
  height: number | null;
  borderPercent: number;
  ratio: string;
  onDimensions: (width: number, height: number) => void;
}) {
  const [fallback, setFallback] = useState<{ source: string; url: string } | null>(null);
  const [previewErrorSource, setPreviewErrorSource] = useState<string | null>(null);
  const sourceRef = useRef(src);
  sourceRef.current = src;

  const handleImageError = (event: SyntheticEvent<HTMLImageElement>) => {
    if (fallback?.source === src) {
      setPreviewErrorSource(src);
      return;
    }
    if (fallbackSrc) {
      setFallback({ source: src, url: fallbackSrc });
      return;
    }
    if (onRequestFallback) {
      const failedSource = src;
      void onRequestFallback().then((url) => {
        if (sourceRef.current !== failedSource) return;
        if (url) setFallback({ source: failedSource, url });
        else setPreviewErrorSource(failedSource);
      }).catch(() => {
        if (sourceRef.current === failedSource) setPreviewErrorSource(failedSource);
      });
      return;
    }
    setPreviewErrorSource(src);
    event.currentTarget.onerror = null;
  };
  const previewSource = fallback?.source === src ? fallback.url : src;
  const geometry = width && height
    ? calculateBorderPreviewGeometry(width, height, borderPercent, ratio)
    : null;

  const updateDimensions = (event: SyntheticEvent<HTMLImageElement>) => {
    const image = event.currentTarget;
    if (image.naturalWidth > 0 && image.naturalHeight > 0 && (width !== image.naturalWidth || height !== image.naturalHeight)) {
      onDimensions(image.naturalWidth, image.naturalHeight);
    }
  };

  if (!geometry) {
    return (
      <div className="grid justify-items-center gap-2">
        <img className="max-h-[65vh] max-w-full rounded-xl object-contain" src={previewSource} alt={name} onLoad={updateDimensions} onError={handleImageError} />
        {previewErrorSource === src && <span className="text-sm text-[var(--fg-secondary)]">This image cannot be previewed in the browser.</span>}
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
        alt={`${name} with a white border`}
        className="absolute max-h-none max-w-none object-fill"
        style={photoStyle}
        onLoad={updateDimensions}
        onError={handleImageError}
      />
      {previewErrorSource === src && (
        <span className="absolute bottom-2 left-2 rounded bg-white/90 px-2 py-1 text-xs text-black">
          This image cannot be previewed.
        </span>
      )}
    </div>
  );
}
