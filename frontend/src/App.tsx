import { useCallback, useEffect, useRef, useState } from "react";
import { AppFooter } from "./components/AppFooter";
import { AppHeader } from "./components/AppHeader";
import { IntakeDropDock } from "./components/IntakeDropDock";
import { HomePage } from "./pages/HomePage";
import { WorkspacePage } from "./pages/WorkspacePage";
import { SavedResultsPage } from "./pages/SavedResultsPage";
import { WorkspacePreviewColumn } from "./components/workspace/WorkspacePreviewColumn";
import { WorkspaceSidebar } from "./components/workspace/WorkspaceSidebar";
import { TOOL_CATALOG, toolForPath } from "./config/toolCatalog";
import { useWorkspaceSources } from "./workspace/useWorkspaceSources";
import { usePreviewScheduler } from "./workspace/usePreviewScheduler";
import { useJobManager } from "./jobs/useJobManager";
import { useArtifactStatus } from "./jobs/useArtifactStatus";
import { useMetadataPreview } from "./features/metadata/useMetadataPreview";
import { useMetadataGeneration } from "./features/metadata/useMetadataGeneration";
import { usePaletteFeature } from "./features/palette/usePaletteFeature";
import { useQrFeature } from "./features/qr/useQrFeature";
import { useBorderFeature } from "./features/border/useBorderFeature";
import { fingerprint } from "./lib/fingerprint";
import type { ToolId, WorkspaceImage } from "./types/toolkit";

type Tool = ToolId;
type Source = WorkspaceImage;
export default function App() {
  const [pathname, setPathname] = useState(location.pathname);
  const [tool, setTool] = useState<Tool>(() => toolForPath(location.pathname));
  const [dark, setDark] = useState(false);
  const [printMode, setPrintMode] = useState(false);
  const [compareOriginal, setCompareOriginal] = useState(false);
  const [printCanvas, setPrintCanvas] = useState<HTMLCanvasElement | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const navigationRef = useRef<(targetTool: Tool) => void>(() => {});
  const workspace = useWorkspaceSources({ navigateRef: navigationRef });
  const {
    sources,
    setSources,
    sourcesRef,
    selected,
    setSelected,
    selectedSource,
    mountedRef,
    addressLookup,
    ingest,
    removeSource: removeWorkspaceSource,
    updateDraft,
    resetDraft,
    commitAddress,
    ensurePreviewSource,
    retainPreviewSource,
  } = workspace;
  const jobs = useJobManager({ sources, sourcesRef, mountedRef, tool, pathname });
  const {
    artifacts,
    setArtifacts,
    activeArtifact,
    message,
    setMessage,
    busy,
    setBusy,
    savedJob,
    setSavedJob,
    savedIndex,
    setSavedIndex,
    statusRetry,
    setStatusRetry,
    savedLoading,
    setSavedLoading,
    savedError,
    setSavedError,
    savedPollingError,
    setSavedPollingError,
    recoveryJobs,
    recoveryLinks,
    dismissRecoveryLink,
    updateArtifact,
    startJob,
    retryJob,
  } = jobs;
  const borderFeature = useBorderFeature({
    sources,
    selectedSource,
    ensurePreviewSource,
    retainPreviewSource,
    startJob,
    setBusy,
    setMessage,
  });
  const {
    borderSize,
    borderRatio,
    setBorderSize,
    setBorderRatio,
    generate: generateBorder,
    reset: resetBorder,
  } = borderFeature;
  const previewScheduler = usePreviewScheduler(tool, selected, pathname);
  const metadataFeature = useMetadataPreview({
    tool,
    pathname,
    selected,
    selectedSource,
    sourcesRef,
    mountedRef,
    ensurePreviewSource,
    retainPreviewSource,
    scheduler: previewScheduler,
  });
  const {
    preview: metadataPreview,
    pending: metadataPreviewPending,
    error: metadataPreviewError,
    clearSource: clearMetadataPreviewSource,
  } = metadataFeature;
  const paletteFeature = usePaletteFeature({
    tool,
    pathname,
    selected,
    selectedSource,
    sourcesRef,
    mountedRef,
    ensurePreviewSource,
    retainPreviewSource,
    scheduler: previewScheduler,
    updateArtifact,
    setBusy,
    setMessage,
  });
  const {
    preview: palettePreview,
    pending: palettePreviewPending,
    error: palettePreviewError,
    cache: palettePreviewCache,
    count: paletteCount,
    setCount: setPaletteCount,
    dispatchAfterInteraction: dispatchPaletteAfterInteraction,
    generate: generatePalette,
  } = paletteFeature;
  const qrFeature = useQrFeature({
    tool,
    pathname,
    sourcesRef,
    mountedRef,
    ensurePreviewSource,
    retainPreviewSource,
    scheduler: previewScheduler,
    setMessage,
  });
  const {
    url: qrUrl,
    setUrl: setQrUrl,
    validUrl: qrValidUrl,
    format: qrFormat,
    setFormat: setQrFormat,
    transparent: qrTransparent,
    setTransparent: setQrTransparent,
    useReference: qrUseReference,
    setUseReference: setQrUseReference,
    referenceId: qrReferenceId,
    setReferenceId: setQrReferenceId,
    colors: qrColors,
    setColors: setQrColors,
    initialColors: qrInitialColors,
    result: qrResult,
    dirty: qrDirty,
    setDirty: setQrDirty,
    manualColors: qrManualColors,
    setManualColors: setQrManualColors,
    previewPending: qrPreviewPending,
    previewError: qrPreviewError,
    stale: qrStale,
    currentPreview: currentQrPreview,
    generate: generateQr,
    reset: resetQr,
    clearReferenceIfMatches,
  } = qrFeature;
  const generateMetadata = useMetadataGeneration({
    sources,
    selectedSource,
    selected,
    commitAddress,
    ensurePreviewSource,
    retainPreviewSource,
    startJob,
    setBusy,
    setMessage,
  });
  const navigate = useCallback((next: Tool | string, push = true) => {
    const path = next in TOOL_CATALOG ? TOOL_CATALOG[next as Tool].path : next;
    if (push && location.pathname !== path) history.pushState({}, "", path);
    setPathname(path);
    if (path.startsWith("/results/")) {
      setTool("home");
      setSavedJob(null);
      setSavedIndex(0);
      setSavedLoading(true);
      setSavedError("");
      setSavedPollingError("");
      return;
    }
    setTool(toolForPath(path));
    setMessage("");
    setSavedJob(null);
    setSavedIndex(0);
    setSavedLoading(false);
    setSavedError("");
    setSavedPollingError("");
    setCompareOriginal(false);
  }, []);
  navigationRef.current = (targetTool) => navigate(targetTool);
  const toolKey = (targetTool: Tool, id: string) => `${targetTool}:${id}`;
  const selectedArtifact = selectedSource ? artifacts[toolKey(tool, selectedSource.id)] : undefined;
  const shownUrl = selectedArtifact?.job.preview_urls[selectedArtifact.index] || "";
  const imageFor3d =
    savedJob?.preview_urls[savedIndex] ||
    (tool === "qrcode" ? currentQrPreview?.image_data_url || "" : shownUrl);
  useEffect(() => {
    const onPop = () => {
      const path = window.location.pathname;
      setPathname(path);
      setTool(toolForPath(path));
      setSavedJob(null);
      setSavedIndex(0);
      setSavedLoading(path.startsWith("/results/"));
      setSavedError("");
      setSavedPollingError("");
      setMessage("");
      setCompareOriginal(false);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        /INPUT|TEXTAREA|SELECT|BUTTON/.test((event.target as HTMLElement)?.tagName || "")
      )
        return;
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if (savedJob?.outputs.length) {
        event.preventDefault();
        setSavedIndex((index) =>
          Math.max(
            0,
            Math.min(savedJob.outputs.length - 1, index + (event.key === "ArrowRight" ? 1 : -1)),
          ),
        );
      } else if (sources.length > 1) {
        event.preventDefault();
        const current = sources.findIndex((source) => source.id === selected);
        const delta = event.key === "ArrowRight" ? 1 : -1;
        setSelected(sources[(current + delta + sources.length) % sources.length].id);
        setCompareOriginal(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [savedJob, sources, selected]);

  const removeSource = (id: string) => {
    clearMetadataPreviewSource(id);
    clearReferenceIfMatches(id);
    removeWorkspaceSource(id);
    setCompareOriginal(false);
    setArtifacts((previous) =>
      Object.fromEntries(Object.entries(previous).filter(([key]) => !key.endsWith(`:${id}`))),
    );
  };
  useEffect(() => {
    if (!imageFor3d) {
      setPrintCanvas(null);
      return;
    }
    let alive = true;
    const image = new Image();
    image.onload = () => {
      if (!alive) return;
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      canvas.getContext("2d")?.drawImage(image, 0, 0);
      setPrintCanvas(canvas);
    };
    image.onerror = () => setPrintCanvas(null);
    image.src = imageFor3d;
    return () => {
      alive = false;
    };
  }, [imageFor3d]);

  const navigateTool = (next: Tool) => navigate(next);
  const saveBlob = (url: string, filename?: string) => {
    const anchor = document.createElement("a");
    anchor.href = url;
    if (filename) anchor.download = filename;
    anchor.click();
  };
  const isResults = pathname.startsWith("/results/");
  const currentJob = isResults
    ? savedJob
    : activeArtifact?.tool === tool
      ? activeArtifact.job
      : selectedArtifact?.job || null;
  const selectedBatch =
    !isResults && currentJob
      ? selectedArtifact?.job.id === currentJob.id
        ? selectedArtifact.batch
        : activeArtifact?.job.id === currentJob.id
          ? activeArtifact.batch
          : undefined
      : undefined;
  const {
    currentMetadataArtifact,
    currentBorderArtifact,
    currentPaletteArtifact,
    isStale,
    jobHasStaleOutputs,
  } = useArtifactStatus({
    sources,
    artifacts,
    selectedSource,
    selectedArtifact,
    selectedBatch,
    currentJob,
    isSavedResult: isResults,
    tool,
    borderSize,
    borderRatio,
    paletteCount,
  });
  const currentMetadataPreview =
    selectedSource && metadataPreview?.sourceId === selectedSource.id ? metadataPreview.url : "";
  const currentPaletteColors =
    selectedSource &&
    palettePreview &&
    palettePreviewCache.current.get(`${selectedSource.id}:${paletteCount}`) === palettePreview
      ? palettePreview.palette
      : currentPaletteArtifact
        ? selectedArtifact?.job.palette || []
        : [];
  const currentPreview =
    (isResults ? savedJob?.preview_urls[savedIndex] : "") ||
    (tool === "qrcode"
      ? currentQrPreview?.image_data_url || ""
      : compareOriginal && selectedSource
        ? selectedSource.previewUrl
        : tool === "border"
          ? currentBorderArtifact
            ? shownUrl
            : ""
          : tool === "palette"
            ? currentPaletteArtifact
              ? shownUrl
              : ""
            : tool === "metadata" && selectedSource
              ? currentMetadataArtifact
                ? shownUrl
                : currentMetadataPreview
              : shownUrl);
  const uploadClick = () => fileInput.current?.click();
  const dropHandler = (event: React.DragEvent) => {
    event.preventDefault();
    event.stopPropagation();
    void ingest(event.dataTransfer.files);
  };

  const resetMetadata = () => {
    if (selectedSource) resetDraft(selectedSource);
  };
  const workspacePreviewColumn = (
    <WorkspacePreviewColumn
      tool={tool}
      previewProps={{
        tool,
        isResults,
        savedLoading,
        savedError,
        savedJob,
        currentJob,
        selectedSource,
        selectedArtifactStatus: selectedArtifact?.job.status,
        currentPreview,
        currentQrPreview,
        compareOriginal,
        hasCurrentBorderArtifact: currentBorderArtifact,
        paletteColors: currentPaletteColors,
        paletteCount,
        borderSize,
        borderRatio,
        metadataPreviewPending,
        metadataPreviewError,
        palettePreviewPending,
        palettePreviewError,
        qrPreviewPending,
        qrPreviewError,
        qrResult,
        qrDirty,
        qrStale,
        jobHasStaleOutputs,
        printMode,
        printCanvas,
        dark,
        onDrop: dropHandler,
        onChooseFiles: uploadClick,
        onRequestSourceDisplay: ({ source, forceRefresh, signal }) => {
          const isCurrentSource = () =>
            sourcesRef.current.some(
              (item) => item.id === source.id && item.previewUrl === source.previewUrl,
            );
          if (signal.aborted || !isCurrentSource()) return Promise.resolve(null);
          return new Promise((resolve) => {
            let settled = false;
            const finish = (url: string | null) => {
              if (settled) return;
              settled = true;
              signal.removeEventListener("abort", abortRequest);
              resolve(url);
            };
            const abortRequest = () => finish(null);
            signal.addEventListener("abort", abortRequest, { once: true });
            if (signal.aborted) {
              abortRequest();
              return;
            }

            previewScheduler.queue.schedule(
              `border-display:${source.id}`,
              0,
              async (queueSignal) => {
                if (signal.aborted || queueSignal.aborted || !isCurrentSource()) return null;
                let sourceId: string | null;
                try {
                  sourceId = await ensurePreviewSource(source, forceRefresh);
                } catch {
                  return null;
                }
                if (signal.aborted || queueSignal.aborted || !sourceId || !isCurrentSource())
                  return null;
                return `/api/preview-sources/${encodeURIComponent(sourceId)}/display`;
              },
              finish,
              () => finish(null),
            );
          });
        },
        onDimensions: (sourceId, width, height) =>
          setSources((items) =>
            items.map((item) => (item.id === sourceId ? { ...item, width, height } : item)),
          ),
        onCompareOriginal: () => setCompareOriginal(!compareOriginal),
        onOpenPrintView: () => setPrintMode(true),
        onClosePrintView: () => setPrintMode(false),
        onDownloadZip: (jobId) => saveBlob(`/download-all/${jobId}`),
        onRetryStatus: () => setStatusRetry((value) => value + 1),
      }}
      jobStatusProps={{
        job: currentJob,
        message,
        isResults,
        savedPollingError,
        busy,
        onRetryStatus: () => setStatusRetry((value) => value + 1),
      }}
      paletteColors={currentPaletteColors}
      qrResult={qrResult}
      qrDirty={qrDirty}
      qrStale={qrStale}
      onDownloadQr={() => {
        if (qrResult) saveBlob(qrResult.image_data_url, qrResult.filename);
      }}
    />
  );
  const workspaceSidebar = (
    <WorkspaceSidebar
      isResults={isResults}
      tool={tool}
      savedJob={savedJob}
      selectedIndex={savedIndex}
      onSelectIndex={setSavedIndex}
      onDownload={saveBlob}
      metadataProps={{
        selectedSource,
        addressLookup,
        imageCount: sources.length,
        busy,
        onReset: resetMetadata,
        onDraftChange: updateDraft,
        onCommitAddress: (source) => void commitAddress(source),
        onGenerateSelected: () => void generateMetadata(false),
        onGenerateAll: () => void generateMetadata(true),
      }}
      borderProps={{
        borderSize,
        aspectRatio: borderRatio,
        busy,
        hasImages: sources.length > 0,
        onSizeChange: setBorderSize,
        onRatioChange: setBorderRatio,
        onReset: resetBorder,
        onGenerateSelected: () => void generateBorder(false),
        onGenerateAll: () => void generateBorder(true),
      }}
      paletteProps={{
        count: paletteCount,
        busy,
        hasSource: !!selectedSource,
        hasArtifact: !!selectedArtifact,
        artifactIsStale: isStale,
        artifactCanDownload: selectedArtifact?.job.status === "succeeded",
        onCountChange: setPaletteCount,
        onDispatchAfterInteraction: dispatchPaletteAfterInteraction,
        onGenerate: () => void generatePalette(),
        onDownload: () => {
          if (!selectedArtifact) return;
          saveBlob(
            `/download/${selectedArtifact.job.id}/${selectedArtifact.job.outputs[selectedArtifact.index].output_filename}`,
          );
        },
      }}
      qrProps={{
        url: qrUrl,
        validUrl: qrValidUrl,
        sources,
        useReference: qrUseReference,
        referenceId: qrReferenceId,
        format: qrFormat,
        transparent: qrTransparent,
        colors: qrColors,
        manualColors: qrManualColors,
        hasResult: !!qrResult,
        resultIsStale: qrStale,
        previewPending: qrPreviewPending,
        previewError: qrPreviewError,
        busy,
        onUrlChange: setQrUrl,
        onReferenceChange: (sourceId) => {
          setQrReferenceId(sourceId);
          setQrUseReference(!!sourceId);
        },
        onFormatChange: (format) => {
          setQrFormat(format);
          if (format === "JPEG") setQrTransparent(false);
        },
        onTransparentChange: setQrTransparent,
        onColorChange: (colors) => {
          setQrColors(colors);
          setQrManualColors(true);
          setQrDirty(true);
        },
        onReset: resetQr,
        onResetColors: () => {
          setQrManualColors(false);
          setQrColors(qrInitialColors);
          setQrDirty(false);
        },
        onGenerate: generateQr,
      }}
      selectedArtifact={selectedArtifact}
      artifactStale={isStale}
    />
  );

  return (
    <div
      className={`${dark ? "dark " : ""}min-h-screen bg-[var(--bg-canvas)] text-[var(--fg-primary)]`}
      onDragOver={(e) => e.preventDefault()}
      onDrop={dropHandler}
    >
      <input
        ref={fileInput}
        className="hidden"
        type="file"
        accept="image/*"
        multiple
        onChange={(e) => {
          if (e.target.files) void ingest(e.target.files);
          e.currentTarget.value = "";
        }}
      />
      <AppHeader
        activeTool={tool}
        dark={dark}
        onNavigate={navigateTool}
        onToggleDark={() => setDark(!dark)}
      />
      {tool === "home" && !isResults ? (
        <HomePage
          images={sources}
          dark={dark}
          onNavigate={navigateTool}
          onFilesDropped={(files, targetTool) => void ingest(files, targetTool)}
        />
      ) : isResults ? (
        <SavedResultsPage
          onHome={() => navigateTool("home")}
          previewColumn={workspacePreviewColumn}
          outputs={workspaceSidebar}
        />
      ) : (
        <WorkspacePage
          title={TOOL_CATALOG[tool].label}
          isResults={false}
          showAddImages={tool !== "qrcode"}
          onHome={() => navigateTool("home")}
          onAddImages={uploadClick}
          intakeDock={
            <IntakeDropDock
              images={sources}
              selectedId={selected}
              onSelect={(id) => {
                setSelected(id);
                setCompareOriginal(false);
              }}
              onFilesAdded={(files) => void ingest(files)}
              onRemoveImage={removeSource}
            />
          }
          previewColumn={workspacePreviewColumn}
          sidebar={workspaceSidebar}
        />
      )}
      {Object.entries(recoveryJobs).map(([jobId, recovery]) => (
        <div
          key={jobId}
          className="mx-auto flex max-w-[1800px] flex-wrap items-center justify-between gap-2 px-4 pb-2 text-sm text-[var(--fg-secondary)] md:px-8"
        >
          <span className="notice flex-1">
            Status check stopped for {recovery.tool} job {jobId}.
          </span>
          <button className="btn-secondary" disabled={busy} onClick={() => void retryJob(jobId)}>
            Retry status
          </button>
        </div>
      ))}
      {Object.entries(recoveryLinks).map(([jobId, recovery]) => (
        <div
          key={`recovered-${jobId}`}
          className="mx-auto flex max-w-[1800px] flex-wrap items-center justify-between gap-2 px-4 pb-2 text-sm text-[var(--fg-secondary)] md:px-8"
        >
          <span className="notice flex-1">
            Some {recovery.tool} outputs were superseded by newer results. {" "}
            <a
              data-testid="recovered-saved-link"
              className="underline"
              href={recovery.url}
            >
              Open saved results
            </a>
          </span>
          <button
            className="btn-secondary"
            onClick={() => dismissRecoveryLink(jobId)}
          >
            Dismiss
          </button>
        </div>
      ))}
      <AppFooter onHome={() => navigateTool("home")} />
    </div>
  );
}
