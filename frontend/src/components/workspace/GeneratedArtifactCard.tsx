import { Check, Download } from "lucide-react";
import { metadataStyleLabel } from "../../features/metadata/metadataOptions";
import type { ProcessingJob, ToolId } from "../../types/toolkit";

interface GeneratedArtifactCardProps {
  tool: ToolId;
  job: ProcessingJob;
  outputIndex: number;
  stale: boolean;
  onDownload: (url: string) => void;
}

export function GeneratedArtifactCard({
  tool,
  job,
  outputIndex,
  stale,
  onDownload,
}: GeneratedArtifactCardProps) {
  return (
    <div className="card">
      <div className="flex items-center justify-between">
        <span className="text-sm font-semibold">
          Generated result
          {tool === "metadata"
            ? ` · ${metadataStyleLabel(job.outputs[outputIndex]?.metadata_options?.overlayStyle)}`
            : ""}
        </span>
        {stale ? (
          <span className="text-xs text-amber-600">Settings changed — Generate to update</span>
        ) : (
          <Check size={16} />
        )}
      </div>
      <button
        data-testid="generated-download"
        className="btn-secondary mt-3 w-full"
        disabled={stale || job.status !== "succeeded"}
        onClick={() =>
          onDownload(`/download/${job.id}/${job.outputs[outputIndex]?.output_filename}`)
        }
      >
        <Download size={16} /> Download image
      </button>
    </div>
  );
}
