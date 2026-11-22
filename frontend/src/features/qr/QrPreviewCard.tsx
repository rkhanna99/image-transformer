import { Download } from "lucide-react";
import type { QrCodeResult } from "../../types/toolkit";

interface QrPreviewCardProps {
  preview: QrCodeResult | null;
  canDownload: boolean;
  onDownload: () => void;
}

export function QrPreviewCard({ preview, canDownload, onDownload }: QrPreviewCardProps) {
  if (!preview) return null;

  return (
    <div className="card">
      <h2 className="mb-3 font-semibold">Live QR preview</h2>
      <div className="flex flex-wrap items-center gap-3">
        <img
          alt="Live QR code preview"
          src={preview.image_data_url}
          className="h-40 w-40 rounded-lg border border-[var(--border-subtle)] bg-white p-2"
        />
        <div className="space-y-2 text-sm">
          <p>{preview.notice || "Generated with backend contrast selection."}</p>
          {preview.warning && <p className="text-amber-600">{preview.warning}</p>}
          <p>Contrast ratio: {preview.contrast_ratio}</p>
          <button
            data-testid="qr-download"
            className="btn-primary"
            disabled={!canDownload}
            onClick={onDownload}
          >
            <Download size={16} /> Download generated QR
          </button>
        </div>
      </div>
    </div>
  );
}
