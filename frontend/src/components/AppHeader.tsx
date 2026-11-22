import { FileImage, Moon, Sun } from "lucide-react";
import { TOOL_CATALOG, TOOL_IDS } from "../config/toolCatalog";
import type { ToolId } from "../types/toolkit";

interface AppHeaderProps {
  activeTool: ToolId;
  dark: boolean;
  onNavigate: (tool: ToolId) => void;
  onToggleDark: () => void;
}

export function AppHeader({ activeTool, dark, onNavigate, onToggleDark }: AppHeaderProps) {
  return (
    <header className="sticky top-0 z-30 border-b border-[var(--border-subtle)] bg-[var(--bg-glass)] backdrop-blur-xl">
      <div className="mx-auto flex max-w-[1800px] items-center justify-between px-4 py-3 md:px-8">
        <button
          data-testid="brand-home"
          className="flex items-center gap-2 font-display text-lg font-extrabold"
          onClick={() => onNavigate("home")}
        >
          <span className="grid h-8 w-8 place-items-center rounded-xl bg-[var(--accent-primary)] text-[var(--fg-on-accent)]">
            <FileImage size={17} />
          </span>
          Image Toolkit
        </button>
        <nav className="hidden gap-1 md:flex">
          {TOOL_IDS.map((toolId) => (
            <button
              key={toolId}
              data-testid={`nav-${toolId}`}
              onClick={() => onNavigate(toolId)}
              className={`rounded-xl px-3 py-2 text-sm transition ${activeTool === toolId ? "bg-[var(--bg-subtle)] font-semibold" : "text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)]"}`}
            >
              {TOOL_CATALOG[toolId].label}
            </button>
          ))}
        </nav>
        <div className="flex items-center gap-2">
          <button
            data-testid="theme-toggle"
            aria-label="Toggle dark mode"
            className="icon-button"
            onClick={onToggleDark}
          >
            {dark ? <Sun size={18} /> : <Moon size={18} />}
          </button>
        </div>
      </div>
    </header>
  );
}
