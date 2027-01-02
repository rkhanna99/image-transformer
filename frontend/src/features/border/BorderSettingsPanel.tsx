import { GenerateActions, RatioSelect } from "../../components/ToolControls";
import { isRatioSendable } from "../../lib/ratio";

interface BorderSettingsPanelProps {
  borderSize: number;
  aspectRatio: string;
  busy: boolean;
  hasImages: boolean;
  onSizeChange: (size: number) => void;
  onRatioChange: (ratio: string) => void;
  onReset: () => void;
  onGenerateSelected: () => void;
  onGenerateAll: () => void;
}

export function BorderSettingsPanel({
  borderSize,
  aspectRatio,
  busy,
  hasImages,
  onSizeChange,
  onRatioChange,
  onReset,
  onGenerateSelected,
  onGenerateAll,
}: BorderSettingsPanelProps) {
  return (
    <div className="card space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">White border</h2>
        <button className="text-sm text-[var(--accent-brand)]" onClick={onReset}>
          Reset
        </button>
      </div>
      <label className="field-label">
        Border size <span>{borderSize}%</span>
        <input
          type="range"
          min="0"
          max="50"
          value={borderSize}
          onChange={(event) => onSizeChange(Number(event.target.value))}
        />
      </label>
      <label className="field-label">
        Aspect ratio
        <RatioSelect value={aspectRatio} testId="border-ratio" onChange={onRatioChange} />
      </label>
      <GenerateActions
        busy={busy}
        disabled={!hasImages || !isRatioSendable(aspectRatio)}
        one={onGenerateSelected}
        all={onGenerateAll}
      />
    </div>
  );
}
