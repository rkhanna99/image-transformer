import { lazy, Suspense, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { X } from "lucide-react";

const ThreeToolInspector = lazy(() =>
  import("../ThreeToolInspector").then((module) => ({ default: module.ThreeToolInspector })),
);

interface PrintDialogProps {
  sourceUrl: string;
  isDark: boolean;
  onClose: () => void;
}

export function PrintDialog({ sourceUrl, isDark, onClose }: PrintDialogProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [sourceCanvas, setSourceCanvas] = useState<HTMLCanvasElement | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "failed">("loading");

  useEffect(() => {
    closeButtonRef.current?.focus();
  }, []);

  useEffect(() => {
    let alive = true;
    const image = new Image();
    imageRef.current = image;

    const isCurrent = () => alive && imageRef.current === image;
    const clearCanvas = () => {
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
        canvasRef.current = null;
      }
      setSourceCanvas(null);
    };
    const fail = () => {
      if (!isCurrent()) return;
      clearCanvas();
      setLoadState("failed");
    };

    image.onload = () => {
      if (!isCurrent()) return;
      if (!image.naturalWidth || !image.naturalHeight) {
        fail();
        return;
      }
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      try {
        const context = canvas.getContext("2d");
        if (!context) throw new Error("Canvas context unavailable.");
        context.drawImage(image, 0, 0);
      } catch {
        canvas.width = 0;
        canvas.height = 0;
        fail();
        return;
      }
      if (!isCurrent()) {
        canvas.width = 0;
        canvas.height = 0;
        return;
      }
      canvasRef.current = canvas;
      setSourceCanvas(canvas);
      setLoadState("ready");
    };
    image.onerror = fail;
    image.src = sourceUrl;

    return () => {
      alive = false;
      if (imageRef.current === image) imageRef.current = null;
      image.onload = null;
      image.onerror = null;
      image.removeAttribute("src");
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
        canvasRef.current = null;
      }
    };
  }, [sourceUrl]);

  const onDialogKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;

    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((element) => element.getClientRects().length > 0);
    if (!focusable.length) {
      event.preventDefault();
      dialog.focus();
      return;
    }

    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (!dialog.contains(active)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    } else if (event.shiftKey && active === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  return (
    <div
      ref={dialogRef}
      className="fixed inset-0 z-50 bg-black/80 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="print-dialog-title"
      tabIndex={-1}
      onKeyDown={onDialogKeyDown}
    >
      <h2 id="print-dialog-title" className="sr-only">
        3D print view
      </h2>
      <button
        ref={closeButtonRef}
        type="button"
        className="absolute right-5 top-5 z-10 rounded-full bg-white p-3 text-black"
        aria-label="Close 3D print view"
        onClick={onClose}
      >
        <X aria-hidden="true" />
      </button>
      <div className="flex h-full items-center justify-center">
        {loadState === "loading" && (
          <div className="text-white" role="status" aria-live="polite">
            Loading print preview…
          </div>
        )}
        {loadState === "failed" && (
          <div className="max-w-lg rounded-xl bg-[var(--bg-surface)] p-6 text-center text-[var(--fg-primary)]" role="alert">
            The generated image could not be loaded for print preview. Your generated result is still available to download.
          </div>
        )}
        {loadState === "ready" && sourceCanvas && (
          <Suspense
            fallback={
              <div className="text-white" role="status" aria-live="polite">
                Loading print preview…
              </div>
            }
          >
            <ThreeToolInspector sourceCanvas={sourceCanvas} renderVersion={0} isDark={isDark} />
          </Suspense>
        )}
      </div>
    </div>
  );
}
