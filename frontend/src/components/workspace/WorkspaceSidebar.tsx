import type { ComponentProps } from "react";
import { GeneratedArtifactCard } from "./GeneratedArtifactCard";
import { MetadataSettingsPanel } from "../../features/metadata/MetadataSettingsPanel";
import { BorderSettingsPanel } from "../../features/border/BorderSettingsPanel";
import { PaletteSettingsPanel } from "../../features/palette/PaletteSettingsPanel";
import { QrSettingsPanel } from "../../features/qr/QrSettingsPanel";
import { SavedJobOutputs } from "../../pages/SavedJobOutputs";
import type { JobArtifact } from "../../jobs/useJobManager";
import type { ProcessingJob, ToolId } from "../../types/toolkit";

interface WorkspaceSidebarProps {
  isResults: boolean;
  tool: ToolId;
  savedJob: ProcessingJob | null;
  selectedIndex: number;
  onSelectIndex: (index: number) => void;
  onDownload: (url: string, filename?: string) => void;
  metadataProps: ComponentProps<typeof MetadataSettingsPanel>;
  borderProps: ComponentProps<typeof BorderSettingsPanel>;
  paletteProps: ComponentProps<typeof PaletteSettingsPanel>;
  qrProps: ComponentProps<typeof QrSettingsPanel>;
  selectedArtifact?: JobArtifact;
  artifactStale: boolean;
}

export function WorkspaceSidebar({
  isResults,
  tool,
  savedJob,
  selectedIndex,
  onSelectIndex,
  onDownload,
  metadataProps,
  borderProps,
  paletteProps,
  qrProps,
  selectedArtifact,
  artifactStale,
}: WorkspaceSidebarProps) {
  return (
    <>
      {isResults && savedJob && (
        <SavedJobOutputs
          job={savedJob}
          selectedIndex={selectedIndex}
          onSelectIndex={onSelectIndex}
          onDownload={onDownload}
        />
      )}
      {!isResults && tool === "metadata" && <MetadataSettingsPanel {...metadataProps} />}
      {!isResults && tool === "border" && <BorderSettingsPanel {...borderProps} />}
      {!isResults && tool === "palette" && <PaletteSettingsPanel {...paletteProps} />}
      {!isResults && tool === "qrcode" && <QrSettingsPanel {...qrProps} />}
      {selectedArtifact && ["metadata", "border"].includes(tool) && (
        <GeneratedArtifactCard
          tool={tool}
          job={selectedArtifact.job}
          outputIndex={selectedArtifact.index}
          stale={artifactStale}
          onDownload={onDownload}
        />
      )}
      {artifactStale && (
        <div className="notice">
          Settings changed — Generate to update. Previous preview is retained.
        </div>
      )}
    </>
  );
}
