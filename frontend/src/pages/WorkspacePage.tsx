import type { ReactNode } from "react";
import { ArrowLeft, ImagePlus } from "lucide-react";

interface WorkspacePageProps {
  title: string;
  isResults: boolean;
  showAddImages: boolean;
  onHome: () => void;
  onAddImages?: () => void;
  intakeDock?: ReactNode;
  previewColumn: ReactNode;
  sidebar: ReactNode;
}

export function WorkspacePage({
  title,
  isResults,
  showAddImages,
  onHome,
  onAddImages,
  intakeDock,
  previewColumn,
  sidebar,
}: WorkspacePageProps) {
  return (
    <main className="mx-auto w-full max-w-[1800px] space-y-5 px-4 py-6 md:px-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <button
            className="mb-2 flex items-center gap-1 text-sm text-[var(--fg-secondary)]"
            onClick={onHome}
          >
            <ArrowLeft size={15} /> Workspace
          </button>
          <h1 className="font-display text-3xl font-extrabold">{title}</h1>
          <p className="mt-1 text-sm text-[var(--fg-secondary)]">
            {isResults
              ? "Generated outputs saved by the processing service."
              : "Original files stay in your workspace until you remove them."}
          </p>
        </div>
        {showAddImages && (
          <button className="btn-secondary" onClick={onAddImages}>
            <ImagePlus size={16} /> Add images
          </button>
        )}
      </div>
      {intakeDock}
      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(340px,1fr)]">
        <section className="min-w-0 space-y-4">{previewColumn}</section>
        <aside className="space-y-4">{sidebar}</aside>
      </div>
    </main>
  );
}
