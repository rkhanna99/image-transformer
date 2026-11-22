import type { PaletteSwatch } from "../../types/toolkit";

interface PaletteSwatchesProps {
  colors: PaletteSwatch[];
}

export function PaletteSwatches({ colors }: PaletteSwatchesProps) {
  if (!colors.length) return null;

  return (
    <div className="card">
      <div className="mb-4 flex items-center justify-between">
        <h2 className="font-semibold">Extracted colors</h2>
        <button
          className="btn-secondary"
          onClick={() => navigator.clipboard.writeText(colors.map((color) => color.hex).join("\n"))}
        >
          Copy HEX list
        </button>
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {colors.map((color) => (
          <div
            key={color.hex}
            className="overflow-hidden rounded-xl border border-[var(--border-subtle)]"
          >
            <div className="h-16" style={{ background: color.hex }} />
            <button
              className="flex w-full justify-between p-2 text-xs"
              onClick={() => navigator.clipboard.writeText(color.hex)}
            >
              <code>{color.hex}</code>
              <span>{(color.frequency * 100).toFixed(1)}%</span>
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
