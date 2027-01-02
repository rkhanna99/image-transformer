import { GenerateActions, RatioSelect } from "../../components/ToolControls";
import { isRatioSendable } from "../../lib/ratio";
import type { MetadataDraft, MetadataStyle, WorkspaceImage } from "../../types/toolkit";
import type { AddressLookupState } from "./types";
import { METADATA_STYLES } from "./metadataOptions";

interface MetadataSettingsPanelProps {
  selectedSource: WorkspaceImage | null;
  addressLookup: AddressLookupState | null;
  imageCount: number;
  busy: boolean;
  onReset: () => void;
  onDraftChange: <K extends keyof MetadataDraft>(field: K, value: MetadataDraft[K]) => void;
  onCommitAddress: (source: WorkspaceImage) => void;
  onGenerateSelected: () => void;
  onGenerateAll: () => void;
}

export function MetadataSettingsPanel({
  selectedSource,
  addressLookup,
  imageCount,
  busy,
  onReset,
  onDraftChange,
  onCommitAddress,
  onGenerateSelected,
  onGenerateAll,
}: MetadataSettingsPanelProps) {
  return (
    <div className="card space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">Metadata details</h2>
        <button
          data-testid="metadata-reset"
          className="text-sm text-[var(--accent-brand)]"
          disabled={!selectedSource}
          onClick={onReset}
        >
          Reset
        </button>
      </div>
      {selectedSource && (
        <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
          Live preview sends this image to the renderer. Generate saves the full-resolution result.
        </p>
      )}
      {selectedSource ? (
        <>
          <label className="field-label">
            Photo title
            <input
              data-testid="metadata-title"
              className="field"
              value={selectedSource.metadataDraft.photoName}
              onChange={(event) => onDraftChange("photoName", event.target.value)}
            />
          </label>
          <label className="field-label">
            Location
            <input
              data-testid="metadata-address"
              className="field"
              placeholder="Address or place name"
              aria-describedby="metadata-location-help"
              value={selectedSource.metadataDraft.address}
              onChange={(event) => onDraftChange("address", event.target.value)}
              onBlur={() => onCommitAddress(selectedSource)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  onCommitAddress(selectedSource);
                }
              }}
            />
            <span id="metadata-location-help" className="mt-1 block text-xs text-[var(--fg-secondary)]">
              Leaving this field or pressing Enter sends the address to the server for lookup with
              Nominatim. Enter both latitude and longitude to skip the lookup.
            </span>
            {addressLookup?.sourceId === selectedSource.id &&
              addressLookup.address === selectedSource.metadataDraft.address.trim() && (
                <span
                  data-testid="metadata-location-status"
                  aria-live="polite"
                  className={`mt-1 block text-xs ${addressLookup.status === "error" ? "text-red-600" : "text-[var(--fg-secondary)]"}`}
                >
                  {addressLookup.status === "pending"
                    ? "Looking up coordinates…"
                    : addressLookup.status === "resolved"
                      ? "Coordinates filled from this address."
                      : addressLookup.message}
                </span>
              )}
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="field-label">
              Latitude
              <input
                data-testid="latitude"
                className="field"
                value={selectedSource.metadataDraft.latitude}
                onChange={(event) => onDraftChange("latitude", event.target.value)}
                placeholder="Optional"
              />
            </label>
            <label className="field-label">
              Longitude
              <input
                data-testid="longitude"
                className="field"
                value={selectedSource.metadataDraft.longitude}
                onChange={(event) => onDraftChange("longitude", event.target.value)}
                placeholder="Optional"
              />
            </label>
          </div>
          <fieldset className="space-y-2">
            <legend className="field-label mb-2">Style</legend>
            <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4">
              {METADATA_STYLES.map(({ value, label }) => (
                <button
                  key={value}
                  type="button"
                  data-testid={`metadata-style-${value}`}
                  aria-pressed={selectedSource.metadataDraft.overlayStyle === value}
                  className={`rounded-lg border px-2 py-2 text-xs font-medium ${selectedSource.metadataDraft.overlayStyle === value ? "border-[var(--accent-brand)] bg-[var(--bg-subtle)] text-[var(--accent-brand)]" : "border-[var(--border-subtle)] text-[var(--fg-secondary)]"}`}
                  onClick={() => onDraftChange("overlayStyle", value as MetadataStyle)}
                >
                  {label}
                </button>
              ))}
            </div>
          </fieldset>
          <label className="field-label">
            Export appearance
            <select
              data-testid="metadata-theme"
              className="field"
              value={selectedSource.metadataDraft.themeTone}
              onChange={(event) =>
                onDraftChange("themeTone", event.target.value as MetadataDraft["themeTone"])
              }
            >
              <option value="linen-light">Light</option>
              <option value="slate-dark">Dark</option>
            </select>
          </label>
          <div className="space-y-2 text-sm">
            <label className="flex items-center gap-2">
              <input
                data-testid="metadata-show-gps"
                type="checkbox"
                checked={selectedSource.metadataDraft.showGpsCoordinates}
                onChange={(event) => onDraftChange("showGpsCoordinates", event.target.checked)}
              />
              Show GPS coordinates
            </label>
            <label className="flex items-center gap-2">
              <input
                data-testid="metadata-show-colors"
                type="checkbox"
                checked={selectedSource.metadataDraft.showColorStrip}
                onChange={(event) => onDraftChange("showColorStrip", event.target.checked)}
              />
              Show color strip
            </label>
          </div>
          <label className="field-label">
            Print ratio
            <RatioSelect
              key={selectedSource.id}
              value={selectedSource.metadataDraft.aspectRatio}
              testId="metadata-ratio"
              onChange={(value) => onDraftChange("aspectRatio", value)}
            />
          </label>
          <p className="text-xs text-[var(--fg-muted)]">
            Print ratios add padding around the complete design. Default keeps{" "}
            {selectedSource.metadataDraft.overlayStyle === "original"
              ? "the original photo’s print ratio"
              : "this style’s natural dimensions"}
            .
          </p>
          <GenerateActions
            busy={busy}
            disabled={!imageCount || !isRatioSendable(selectedSource.metadataDraft.aspectRatio)}
            one={onGenerateSelected}
            all={onGenerateAll}
          />
        </>
      ) : (
        <p className="text-sm text-[var(--fg-secondary)]">
          Add an image to edit metadata settings.
        </p>
      )}
    </div>
  );
}
