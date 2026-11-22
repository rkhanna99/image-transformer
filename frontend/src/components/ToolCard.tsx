import { ArrowRight } from "lucide-react";
import { useState, type DragEvent } from "react";
import type { ToolDefinition } from "../config/toolCatalog";
import type { ToolId } from "../types/toolkit";

interface ToolCardProps {
  tool: ToolDefinition;
  hasSources: boolean;
  onOpen: (tool: ToolId) => void;
  onDropFiles: (files: FileList, tool: ToolId) => void;
}

export function ToolCard({ tool, hasSources, onOpen, onDropFiles }: ToolCardProps) {
  const [dragging, setDragging] = useState(false);
  const Icon = tool.icon;

  const stopPropagation = (event: DragEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
  };

  return (
    <button
      type="button"
      data-testid={`tool-card-${tool.id}`}
      onClick={() => onOpen(tool.id)}
      onDragOver={(event) => {
        stopPropagation(event);
        setDragging(true);
      }}
      onDragLeave={(event) => {
        stopPropagation(event);
        setDragging(false);
      }}
      onDrop={(event) => {
        stopPropagation(event);
        setDragging(false);
        if (event.dataTransfer.files.length) onDropFiles(event.dataTransfer.files, tool.id);
      }}
      className={`toolkit-tile group flex min-h-56 flex-col justify-between rounded-2xl p-6 text-left sm:p-7 ${dragging ? "ring-2 ring-[var(--accent-brand)]" : ""}`}
    >
      <div className="space-y-5">
        <div className="flex items-center justify-between">
          <span className="grid h-11 w-11 place-items-center rounded-xl bg-[var(--bg-subtle)] text-[var(--fg-primary)] transition group-hover:bg-[var(--accent-primary)] group-hover:text-[var(--fg-on-accent)]">
            <Icon size={20} />
          </span>
          <span className="text-xs font-mono text-[var(--fg-muted)]">{tool.hint}</span>
        </div>
        <div>
          <h2 className="text-lg font-semibold tracking-tight">{tool.label}</h2>
          <p className="mt-1.5 text-sm leading-relaxed text-[var(--fg-secondary)]">
            {tool.description}
          </p>
        </div>
      </div>
      <div className="mt-7 flex items-center justify-between border-t border-[var(--border-subtle)] pt-4 text-xs font-medium">
        <span>{hasSources ? "Open tool or drop files" : "Open tool"}</span>
        <ArrowRight
          size={16}
          className="text-[var(--fg-muted)] transition group-hover:translate-x-1 group-hover:text-[var(--fg-primary)]"
        />
      </div>
    </button>
  );
}
