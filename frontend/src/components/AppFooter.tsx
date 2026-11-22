import { Home } from "lucide-react";

interface AppFooterProps {
  onHome: () => void;
}

export function AppFooter({ onHome }: AppFooterProps) {
  return (
    <footer className="mx-auto flex max-w-[1800px] items-center justify-between px-4 py-5 text-xs text-[var(--fg-muted)] md:px-8">
      <span>Image Processing Toolkit</span>
      <button className="flex items-center gap-1" onClick={onHome}>
        <Home size={13} /> Home
      </button>
    </footer>
  );
}
