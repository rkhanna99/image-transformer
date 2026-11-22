import { useRef } from "react";
import { Download } from "lucide-react";
import { WandIcon } from "../../components/ToolControls";

interface PaletteSettingsPanelProps {
  count: number;
  busy: boolean;
  hasSource: boolean;
  hasArtifact: boolean;
  artifactIsStale: boolean;
  artifactCanDownload: boolean;
  onCountChange: (count: number) => void;
  onDispatchAfterInteraction: () => void;
  onGenerate: () => void;
  onDownload: () => void;
}

export function PaletteSettingsPanel({
  count,
  busy,
  hasSource,
  hasArtifact,
  artifactIsStale,
  artifactCanDownload,
  onCountChange,
  onDispatchAfterInteraction,
  onGenerate,
  onDownload,
}: PaletteSettingsPanelProps) {
  const pointerActive = useRef(false);

  const finishPointer = () => {
    pointerActive.current = false;
    onDispatchAfterInteraction();
  };

  return (
    <div className="card space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">Palette extraction</h2>
        <button className="text-sm text-[var(--accent-brand)]" onClick={() => onCountChange(7)}>
          Reset
        </button>
      </div>
      <label className="field-label">
        Number of colors: {count}
        <input
          type="range"
          min="1"
          max="32"
          value={count}
          onPointerDown={() => {
            pointerActive.current = true;
          }}
          onPointerUp={finishPointer}
          onPointerCancel={finishPointer}
          onBlur={() => {
            if (pointerActive.current) finishPointer();
          }}
          onKeyUp={onDispatchAfterInteraction}
          onChange={(event) => onCountChange(Number(event.target.value))}
        />
      </label>
      <button
        data-testid="palette-generate"
        disabled={!hasSource || busy}
        onClick={onGenerate}
        className="btn-primary w-full"
      >
        <WandIcon busy={busy} /> Generate palette
      </button>
      {hasArtifact && (
        <button
          className="btn-secondary w-full"
          disabled={artifactIsStale || !artifactCanDownload}
          onClick={onDownload}
        >
          <Download size={16} /> Download palette PNG
        </button>
      )}
    </div>
  );
}
