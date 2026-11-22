import type { ComponentProps } from "react";
import { JobStatusPanel } from "./JobStatusPanel";
import { PreviewCanvas } from "./PreviewCanvas";
import { PaletteSwatches } from "../../features/palette/PaletteSwatches";
import { QrPreviewCard } from "../../features/qr/QrPreviewCard";
import type { PaletteSwatch, QrCodeResult, ToolId } from "../../types/toolkit";

interface WorkspacePreviewColumnProps {
  tool: ToolId;
  previewProps: ComponentProps<typeof PreviewCanvas>;
  jobStatusProps: ComponentProps<typeof JobStatusPanel>;
  paletteColors: PaletteSwatch[];
  qrResult: QrCodeResult | null;
  qrDirty: boolean;
  qrStale: boolean;
  onDownloadQr: () => void;
}

export function WorkspacePreviewColumn({
  tool,
  previewProps,
  jobStatusProps,
  paletteColors,
  qrResult,
  qrDirty,
  qrStale,
  onDownloadQr,
}: WorkspacePreviewColumnProps) {
  return (
    <>
      <PreviewCanvas {...previewProps} />
      <JobStatusPanel {...jobStatusProps} />
      {tool === "palette" && <PaletteSwatches colors={paletteColors} />}
      {tool === "qrcode" && (
        <QrPreviewCard
          preview={previewProps.currentQrPreview}
          canDownload={!!qrResult && !qrDirty && !qrStale}
          onDownload={onDownloadQr}
        />
      )}
    </>
  );
}
