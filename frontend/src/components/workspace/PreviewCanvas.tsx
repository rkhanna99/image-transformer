import { lazy, Suspense, type DragEvent } from "react";
import { Download, Upload, X } from "lucide-react";
import { BorderLivePreview } from "../BorderLivePreview";
import type {
  PaletteSwatch,
  ProcessingJob,
  QrCodeResult,
  ToolId,
  WorkspaceImage,
} from "../../types/toolkit";

const ThreeToolInspector = lazy(() =>
  import("../ThreeToolInspector").then((module) => ({ default: module.ThreeToolInspector })),
);

interface PreviewCanvasProps {
  tool: ToolId;
  isResults: boolean;
  savedLoading: boolean;
  savedError: string;
  savedJob: ProcessingJob | null;
  currentJob: ProcessingJob | null;
  currentQrPreview: QrCodeResult | null;
  selectedSource: WorkspaceImage | null;
  selectedArtifactStatus?: ProcessingJob["status"];
  currentPreview: string;
  compareOriginal: boolean;
  hasCurrentBorderArtifact: boolean;
  paletteColors: PaletteSwatch[];
  paletteCount: number;
  borderSize: number;
  borderRatio: string;
  metadataPreviewPending: boolean;
  metadataPreviewError: string;
  palettePreviewPending: boolean;
  palettePreviewError: string;
  qrPreviewPending: boolean;
  qrPreviewError: string;
  qrResult: QrCodeResult | null;
  qrDirty: boolean;
  qrStale: boolean;
  jobHasStaleOutputs: boolean;
  printMode: boolean;
  printCanvas: HTMLCanvasElement | null;
  dark: boolean;
  onDrop: (event: DragEvent<HTMLDivElement>) => void;
  onChooseFiles: () => void;
  onRequestSourceDisplay: (source: WorkspaceImage) => Promise<string | null>;
  onDimensions: (sourceId: string, width: number, height: number) => void;
  onCompareOriginal: () => void;
  onOpenPrintView: () => void;
  onClosePrintView: () => void;
  onDownloadZip: (jobId: string) => void;
  onRetryStatus: () => void;
}

export function PreviewCanvas({
  tool,
  isResults,
  savedLoading,
  savedError,
  savedJob,
  currentJob,
  currentQrPreview,
  selectedSource,
  selectedArtifactStatus,
  currentPreview,
  compareOriginal,
  hasCurrentBorderArtifact,
  paletteColors,
  paletteCount,
  borderSize,
  borderRatio,
  metadataPreviewPending,
  metadataPreviewError,
  palettePreviewPending,
  palettePreviewError,
  qrPreviewPending,
  qrPreviewError,
  qrResult,
  qrDirty,
  qrStale,
  jobHasStaleOutputs,
  printMode,
  printCanvas,
  dark,
  onDrop,
  onChooseFiles,
  onRequestSourceDisplay,
  onDimensions,
  onCompareOriginal,
  onOpenPrintView,
  onClosePrintView,
  onDownloadZip,
  onRetryStatus,
}: PreviewCanvasProps) {
  return (
    <div className="preview-panel" onDrop={onDrop} onDragOver={(event) => event.preventDefault()}>
      {isResults && savedLoading ? (
        <div className="placeholder">
          <span className="animate-pulse">Loading saved job…</span>
        </div>
      ) : isResults && savedError ? (
        <div className="placeholder">
          <span>Unable to load this saved job.</span>
          <small>{savedError}</small>
          <button className="btn-secondary mt-2" onClick={onRetryStatus}>
            Retry status
          </button>
        </div>
      ) : isResults && savedJob?.status === "failed" && !savedJob.outputs.length ? (
        <div className="placeholder">
          <span>This job failed.</span>
          <small>{savedJob.error || "The processing service could not create an output."}</small>
        </div>
      ) : isResults && savedJob && !savedJob.outputs.length ? (
        <div className="placeholder">
          <span>This job has no generated images.</span>
        </div>
      ) : tool === "border" &&
        selectedSource &&
        !isResults &&
        !compareOriginal &&
        !hasCurrentBorderArtifact ? (
        <BorderLivePreview
          src={selectedSource.previewUrl}
          fallbackSrc={
            selectedSource.previewSourceId
              ? `/api/preview-sources/${encodeURIComponent(selectedSource.previewSourceId)}/display`
              : undefined
          }
          onRequestFallback={() => onRequestSourceDisplay(selectedSource)}
          name={selectedSource.name}
          width={selectedSource.width}
          height={selectedSource.height}
          borderPercent={borderSize}
          ratio={borderRatio}
          onDimensions={(width, height) => onDimensions(selectedSource.id, width, height)}
        />
      ) : tool === "palette" && selectedSource && !compareOriginal && paletteColors.length > 0 ? (
        <div
          data-testid="palette-live-preview"
          data-preview-count={paletteCount}
          className="grid max-w-full gap-2"
          style={{
            gridTemplateColumns: `repeat(${paletteColors.length}, minmax(0, 1fr))`,
            width: `min(100%, ${paletteColors.length * 65}vh)`,
            aspectRatio: `${paletteColors.length} / 1`,
          }}
        >
          {paletteColors.map((color) => (
            <div
              key={color.hex}
              className="aspect-square rounded-lg shadow-sm"
              title={`${color.hex} · ${(color.frequency * 100).toFixed(1)}%`}
              style={{ backgroundColor: color.hex }}
            />
          ))}
        </div>
      ) : currentPreview ? (
        <img
          className="max-h-[65vh] max-w-full rounded-xl object-contain shadow-lg"
          src={currentPreview}
          alt={
            tool === "qrcode"
              ? "Generated QR code"
              : compareOriginal
                ? "Original image"
                : "Backend generated preview"
          }
        />
      ) : selectedSource && tool !== "qrcode" ? (
        <img
          className="max-h-[65vh] max-w-full rounded-xl object-contain"
          src={selectedSource.previewUrl}
          alt={selectedSource.name}
          onLoad={(event) => {
            const { naturalWidth, naturalHeight } = event.currentTarget;
            onDimensions(selectedSource.id, naturalWidth, naturalHeight);
          }}
        />
      ) : (
        <div className="placeholder">
          <Upload size={42} />
          <span>
            {tool === "qrcode"
              ? "Generate a QR code to preview it here"
              : "Drop images here or upload to begin"}
          </span>
          {!isResults && (
            <button className="btn-primary mt-2" onClick={onChooseFiles}>
              Choose files
            </button>
          )}
        </div>
      )}

      {tool === "metadata" && !isResults && metadataPreviewPending && (
        <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
          Updating live preview…
        </div>
      )}
      {tool === "palette" && !isResults && palettePreviewPending && (
        <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
          Updating palette preview…
        </div>
      )}
      {tool === "palette" && !isResults && palettePreviewError && (
        <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
          Palette preview unavailable. {palettePreviewError}
        </div>
      )}
      {tool === "qrcode" && !isResults && qrPreviewPending && (
        <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
          Updating live QR preview…
        </div>
      )}
      {tool === "qrcode" && !isResults && qrPreviewError && (
        <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
          Live QR preview unavailable. {qrPreviewError}
        </div>
      )}
      {tool === "metadata" && !isResults && metadataPreviewError && (
        <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
          Live preview unavailable. {metadataPreviewError}
        </div>
      )}
      <div className="absolute right-4 top-4 flex flex-wrap justify-end gap-2">
        {selectedSource && selectedArtifactStatus === "succeeded" && (
          <button className="btn-secondary bg-[var(--bg-surface)]" onClick={onCompareOriginal}>
            {compareOriginal ? "Show generated" : "Compare original"}
          </button>
        )}
        {(currentJob?.status === "succeeded" ||
          (tool === "qrcode" && !!qrResult && !qrDirty && !qrStale)) && (
          <button
            className="icon-button bg-[var(--bg-surface)]"
            title="3D print view"
            onClick={onOpenPrintView}
          >
            3D
          </button>
        )}
        {currentJob?.status === "succeeded" && (
          <button
            data-testid="job-zip"
            className="btn-secondary bg-[var(--bg-surface)]"
            disabled={jobHasStaleOutputs}
            title={
              jobHasStaleOutputs
                ? "Generate current results before downloading this job."
                : `Download all ${currentJob.outputs.length} outputs from this job`
            }
            onClick={() => onDownloadZip(currentJob.id)}
          >
            <Download size={16} /> ZIP · {currentJob.outputs.length}
          </button>
        )}
      </div>
      {printMode && (
        <div className="fixed inset-0 z-50 bg-black/80 p-4">
          <button
            className="absolute right-5 top-5 z-10 rounded-full bg-white p-3 text-black"
            onClick={onClosePrintView}
          >
            <X />
          </button>
          <Suspense
            fallback={
              <div className="flex h-full items-center justify-center text-white">
                Loading print preview…
              </div>
            }
          >
            <ThreeToolInspector sourceCanvas={printCanvas} renderVersion={0} isDark={dark} />
          </Suspense>
        </div>
      )}
    </div>
  );
}
