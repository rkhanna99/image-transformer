import { Check } from "lucide-react";
import { WandIcon } from "../../components/ToolControls";
import type { WorkspaceImage } from "../../types/toolkit";

interface QrSettingsPanelProps {
  url: string;
  validUrl: boolean;
  sources: WorkspaceImage[];
  useReference: boolean;
  referenceId: string;
  format: "PNG" | "JPEG";
  transparent: boolean;
  colors: { foreground: string; background: string };
  manualColors: boolean;
  hasResult: boolean;
  resultIsStale: boolean;
  previewPending: boolean;
  previewError: string;
  busy: boolean;
  onUrlChange: (value: string) => void;
  onReferenceChange: (sourceId: string) => void;
  onFormatChange: (format: "PNG" | "JPEG") => void;
  onTransparentChange: (transparent: boolean) => void;
  onColorChange: (colors: { foreground: string; background: string }) => void;
  onReset: () => void;
  onResetColors: () => void;
  onGenerate: () => void;
}

export function QrSettingsPanel({
  url,
  validUrl,
  sources,
  useReference,
  referenceId,
  format,
  transparent,
  colors,
  manualColors,
  hasResult,
  resultIsStale,
  previewPending,
  previewError,
  busy,
  onUrlChange,
  onReferenceChange,
  onFormatChange,
  onTransparentChange,
  onColorChange,
  onReset,
  onResetColors,
  onGenerate,
}: QrSettingsPanelProps) {
  return (
    <div className="card space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">QR code</h2>
        <button className="text-sm text-[var(--accent-brand)]" onClick={onReset}>
          Reset
        </button>
      </div>
      <label className="field-label">
        Destination URL
        <input
          data-testid="qr-url"
          className="field"
          type="url"
          placeholder="https://example.com"
          value={url}
          onChange={(event) => onUrlChange(event.target.value)}
        />
      </label>
      {!validUrl && url.trim() && (
        <p className="text-xs text-rose-600" role="alert">
          Enter an absolute HTTP(S) URL with a hostname.
        </p>
      )}
      <label className="field-label">
        Reference image
        <select
          data-testid="qr-reference"
          className="field"
          value={useReference ? referenceId : ""}
          onChange={(event) => onReferenceChange(event.target.value)}
        >
          <option value="">No reference (automatic colors)</option>
          {sources.map((source) => (
            <option key={source.id} value={source.id}>
              {source.name}
            </option>
          ))}
        </select>
      </label>
      <label className="field-label">
        Format
        <select
          data-testid="qr-format"
          className="field"
          value={format}
          onChange={(event) => onFormatChange(event.target.value as "PNG" | "JPEG")}
        >
          <option>PNG</option>
          <option>JPEG</option>
        </select>
      </label>
      {format === "PNG" && (
        <label className="flex items-center gap-2 text-sm">
          <input
            data-testid="qr-transparent"
            type="checkbox"
            checked={transparent}
            onChange={(event) => onTransparentChange(event.target.checked)}
          />{" "}
          Transparent background
        </label>
      )}
      <div className="grid grid-cols-2 gap-2">
        <label className="field-label">
          Foreground
          <input
            data-testid="qr-foreground"
            type="color"
            className="field h-10 p-1"
            value={colors.foreground}
            disabled={busy}
            onChange={(event) => onColorChange({ ...colors, foreground: event.target.value })}
          />
        </label>
        <label className="field-label">
          Background
          <input
            data-testid="qr-background"
            type="color"
            className="field h-10 p-1"
            value={colors.background}
            disabled={busy}
            onChange={(event) => onColorChange({ ...colors, background: event.target.value })}
          />
        </label>
      </div>
      <button
        data-testid="qr-reset-colors"
        className="btn-secondary w-full"
        disabled={!manualColors}
        onClick={onResetColors}
      >
        Reset to automatic colors
      </button>
      <button
        data-testid="qr-generate"
        className="btn-primary w-full"
        disabled={busy || !validUrl}
        onClick={onGenerate}
      >
        <WandIcon busy={previewPending} /> {previewPending ? "Preparing preview…" : "Generate QR"}
      </button>
      {previewPending && (
        <p className="text-xs text-[var(--fg-muted)]">
          Updating the preview with the latest settings.
        </p>
      )}
      {previewError && (
        <p className="text-xs text-rose-600" role="alert">
          {previewError}
        </p>
      )}
      {hasResult && resultIsStale && (
        <p className="text-xs text-amber-600">
          QR settings changed — Generate again to refresh the downloadable result.
        </p>
      )}
      {manualColors && (
        <button
          data-testid="qr-apply-colors"
          className="btn-secondary w-full"
          disabled={busy || !validUrl}
          onClick={onGenerate}
        >
          <Check size={16} /> Generate with these colors
        </button>
      )}
    </div>
  );
}
