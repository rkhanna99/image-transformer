import type { ReactNode } from "react";
import { WorkspacePage } from "./WorkspacePage";

interface SavedResultsPageProps {
  onHome: () => void;
  previewColumn: ReactNode;
  outputs: ReactNode;
}

export function SavedResultsPage({ onHome, previewColumn, outputs }: SavedResultsPageProps) {
  return (
    <WorkspacePage
      title="Saved job"
      isResults
      showAddImages={false}
      onHome={onHome}
      previewColumn={previewColumn}
      sidebar={outputs}
    />
  );
}
