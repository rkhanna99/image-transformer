import { ArrowLeft, ArrowRight, Download } from "lucide-react";
import { metadataStyleLabel } from "../features/metadata/metadataOptions";
import type { ProcessingJob } from "../types/toolkit";

interface SavedJobOutputsProps {
  job: ProcessingJob;
  selectedIndex: number;
  onSelectIndex: (index: number) => void;
  onDownload: (url: string) => void;
}

export function SavedJobOutputs({
  job,
  selectedIndex,
  onSelectIndex,
  onDownload,
}: SavedJobOutputsProps) {
  return (
    <div className="card">
      <h2 className="mb-3 font-semibold">Job outputs</h2>
      <div className="space-y-2">
        {job.outputs.map((output, index) => (
          <button
            key={output.output_filename}
            onClick={() => onSelectIndex(index)}
            className={`block w-full truncate rounded-lg p-2 text-left text-sm ${index === selectedIndex ? "bg-[var(--bg-subtle)] font-semibold" : ""}`}
          >
            {output.input_filename}
            {job.type === "metadata" && (
              <span className="ml-2 text-xs text-[var(--fg-muted)]">
                {metadataStyleLabel(output.metadata_options?.overlayStyle)}
              </span>
            )}
          </button>
        ))}
      </div>
      <div className="mt-4 flex justify-between">
        <button
          className="icon-button"
          onClick={() => onSelectIndex(Math.max(0, selectedIndex - 1))}
        >
          <ArrowLeft size={17} />
        </button>
        <span className="self-center text-xs">
          {job.outputs.length ? selectedIndex + 1 : 0} / {job.outputs.length}
        </span>
        <button
          className="icon-button"
          onClick={() => onSelectIndex(Math.min(job.outputs.length - 1, selectedIndex + 1))}
        >
          <ArrowRight size={17} />
        </button>
      </div>
      {job.status === "succeeded" && (
        <button
          className="btn-secondary mt-3 w-full"
          onClick={() =>
            onDownload(`/download/${job.id}/${job.outputs[selectedIndex]?.output_filename}`)
          }
        >
          <Download size={16} /> Download image
        </button>
      )}
    </div>
  );
}
