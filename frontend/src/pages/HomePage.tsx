import { lazy, Suspense } from "react";
import type { WorkspaceImage, ToolId } from "../types/toolkit";
import { TOOL_CARDS } from "../config/toolCatalog";
import { ToolCard } from "../components/ToolCard";

const ThreeHeroCanvas = lazy(() =>
  import("../components/ThreeHeroCanvas").then((module) => ({ default: module.ThreeHeroCanvas })),
);

interface HomePageProps {
  images: WorkspaceImage[];
  dark: boolean;
  onNavigate: (tool: ToolId) => void;
  onFilesDropped: (files: FileList, tool: ToolId) => void;
}

export function HomePage({ images, dark, onNavigate, onFilesDropped }: HomePageProps) {
  return (
    <main className="relative mx-auto flex min-h-[calc(100vh-120px)] w-full max-w-5xl flex-col justify-center px-4 py-10 sm:px-6">
      <div className="pointer-events-none fixed inset-0 z-0">
        <Suspense fallback={null}>
          <ThreeHeroCanvas palette={[]} isDark={dark} />
        </Suspense>
      </div>
      <div className="relative z-10 space-y-10">
        <div className="mx-auto max-w-xl space-y-3 text-center">
          <h1 className="font-display text-4xl font-extrabold text-[var(--fg-primary)] sm:text-5xl">
            Image Processing Toolkit
          </h1>
          <p className="text-sm text-[var(--fg-secondary)] sm:text-base">
            Choose a tool below, or drop photos directly onto any card.
          </p>
        </div>
        <div
          data-testid="home-processing-notice"
          className="mx-auto max-w-4xl space-y-2 text-center text-xs leading-relaxed text-[var(--fg-secondary)]"
        >
          <p>
            Metadata and Palette previews send the selected photo to the server. QR sends a photo only
            as a reference. Border edits stay in your browser unless a preview needs server support.
            Exports use the server.
          </p>
          <p>
            Enter both coordinates to skip address lookup through Nominatim. Saved results are stored
            on the server. Anyone with the link can view them.
          </p>
        </div>
        <div className="mx-auto grid max-w-4xl grid-cols-1 gap-5 sm:grid-cols-2">
          {TOOL_CARDS.map((tool) => (
            <ToolCard
              key={tool.id}
              tool={tool}
              hasSources={images.length > 0}
              onOpen={onNavigate}
              onDropFiles={onFilesDropped}
            />
          ))}
        </div>
      </div>
    </main>
  );
}
