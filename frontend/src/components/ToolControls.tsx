import { useId, useState } from "react";
import { LoaderCircle, Palette } from "lucide-react";
import {
  parseRatioDraft,
  QUICK_RATIOS,
  ratioSelectValue,
  RATIO_OPTIONS,
} from "../lib/ratio";

export { RATIO_OPTIONS } from "../lib/ratio";

export function GenerateActions({
  busy,
  disabled,
  one,
  all,
}: {
  busy: boolean;
  disabled: boolean;
  one: () => void;
  all: () => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-2">
      <button
        data-testid="generate-selected"
        disabled={busy || disabled}
        className="btn-primary justify-center"
        onClick={one}
      >
        <WandIcon busy={busy} /> Generate selected
      </button>
      <button
        data-testid="generate-all"
        disabled={busy || disabled}
        className="btn-secondary justify-center"
        onClick={all}
      >
        Generate all
      </button>
    </div>
  );
}

export function RatioSelect({
  value,
  onChange,
  testId,
}: {
  value: string;
  onChange: (value: string) => void;
  testId?: string;
}) {
  const validationId = useId();
  const [customEditValue, setCustomEditValue] = useState<string | null>(null);
  const inferredOption = ratioSelectValue(value);
  const selectedOption = customEditValue === value || inferredOption === "Custom"
    ? "Custom"
    : inferredOption;
  const custom = selectedOption === "Custom";
  const parsed = parseRatioDraft(value);
  const invalid = parsed.state !== "ready";
  return (
    <>
      <select
        data-testid={testId ? `${testId}-select` : undefined}
        className="field"
        aria-label="Aspect ratio preset"
        aria-invalid={invalid}
        aria-describedby={invalid ? validationId : undefined}
        value={selectedOption}
        onChange={(event) => {
          const nextValue = event.target.value === "Custom" ? "21:9" : event.target.value;
          setCustomEditValue(event.target.value === "Custom" ? nextValue : null);
          onChange(nextValue);
        }}
      >
        {RATIO_OPTIONS.map((ratio) => (
          <option key={ratio}>{ratio}</option>
        ))}
      </select>
      {custom && (
        <input
          data-testid={testId ? `${testId}-custom` : undefined}
          className="field mt-2"
          placeholder="W:H (e.g. 21:9)"
          aria-label="Custom aspect ratio"
          aria-invalid={invalid}
          aria-describedby={invalid ? validationId : undefined}
          value={value === "Custom" ? "" : value}
          onChange={(event) => {
            setCustomEditValue(event.target.value);
            onChange(event.target.value);
          }}
        />
      )}
      <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Quick aspect ratios">
        {QUICK_RATIOS.map((ratio) => (
          <button
            type="button"
            key={ratio}
            aria-pressed={parsed.state === "ready" && parsed.value === ratio}
            onClick={() => {
              setCustomEditValue(null);
              onChange(ratio);
            }}
            className={`rounded-lg border px-2 py-1 text-xs ${parsed.state === "ready" && parsed.value === ratio ? "border-[var(--accent-brand)] bg-[var(--bg-subtle)] font-semibold" : "border-[var(--border-subtle)] text-[var(--fg-secondary)]"}`}
          >
            {ratio}
          </button>
        ))}
      </div>
      {invalid && (
        <span
          id={validationId}
          data-testid={testId ? `${testId}-validation` : undefined}
          className="mt-1 block text-xs text-rose-700 [.dark_&]:text-rose-300"
          aria-live="polite"
        >
          {parsed.message}
        </span>
      )}
    </>
  );
}

export function WandIcon({ busy }: { busy: boolean }) {
  return busy ? <LoaderCircle size={16} className="animate-spin" /> : <Palette size={16} />;
}
