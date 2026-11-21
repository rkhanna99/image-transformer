import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Download,
  FileImage,
  FolderOpen,
  Home,
  ImagePlus,
  Moon,
  Palette,
  Sun,
  Upload,
  X,
} from "lucide-react";
import { BorderLivePreview } from "./components/BorderLivePreview";
import { GenerateActions, RatioSelect, RATIO_OPTIONS, WandIcon } from "./components/ToolControls";
import { IntakeDropDock } from "./components/IntakeDropDock";
import {
  getJob,
  registerPreviewSource,
  releasePreviewSource,
  refreshJob,
  requestMetadataPreview,
  requestPalettePreview,
  requestQrCode,
  resolveAddress,
  submitBorderBatch,
  submitMetadataBatch,
  submitMetadataImage,
  submitPalette,
} from "./lib/toolkitApi";
import type {
  MetadataDraft,
  MetadataStyle,
  MetadataSubmission,
  PalettePreviewResponse,
  ProcessingJob,
  QrCodeResult,
  ToolId,
  WorkspaceImage,
} from "./types/toolkit";

type Tool = ToolId;
type Draft = MetadataDraft;
type Source = WorkspaceImage;
type Job = ProcessingJob;
type Artifact = { job: Job; index: number; fingerprint: string; imageId?: string; tool?: Tool };
type MetadataPreviewJob = {
  revision: number;
  key: string;
  source: Source;
  settings: MetadataSubmission;
  delayMs: number;
  retryCount: number;
};
type MetadataPreviewController = {
  revision: number;
  active: boolean;
  pending: MetadataPreviewJob | null;
  timer: ReturnType<typeof setTimeout> | null;
};
type CachedMetadataPreview = { sourceId: string; url: string };
type PalettePreviewJob = { revision: number; source: Source; count: number; key: string; delayMs: number; retryCount: number };
type PalettePreviewController = { revision: number; active: boolean; pending: PalettePreviewJob | null; timer: ReturnType<typeof setTimeout> | null };
type QrPreviewJob = { revision: number; key: string; url: string; format: "PNG" | "JPEG"; transparent: boolean; useReference: boolean; referenceId: string; manualColors: boolean; colors: { foreground: string; background: string }; delayMs: number; retryCount: number };
type QrPreviewController = { revision: number; active: boolean; pending: QrPreviewJob | null; timer: ReturnType<typeof setTimeout> | null };
type QrPreviewState = { key: string; result: QrCodeResult };
const ThreeHeroCanvas = lazy(() => import("./components/ThreeHeroCanvas").then((module) => ({ default: module.ThreeHeroCanvas })));
const ThreeToolInspector = lazy(() => import("./components/ThreeToolInspector").then((module) => ({ default: module.ThreeToolInspector })));
const routes: Record<Tool, string> = {
  home: "/",
  metadata: "/metadata",
  border: "/border",
  palette: "/palette",
  qrcode: "/qr-code",
};
const labels: Record<Tool, string> = {
  home: "Overview",
  metadata: "Metadata",
  border: "White Border",
  palette: "Color Palette",
  qrcode: "QR Code",
};
const metadataStyles: { value: MetadataStyle; label: string }[] = [
  { value: "original", label: "Original" },
  { value: "card", label: "Card" },
  { value: "overlay", label: "Overlay" },
  { value: "film", label: "Film" },
];
function defaultMetadataDraft(filename: string): Draft {
  return {
    address: "", latitude: "", longitude: "",
    photoName: filename.replace(/\.[^.]+$/, ""), aspectRatio: "Default",
    overlayStyle: "original", themeTone: "linen-light",
    showGpsCoordinates: true, showColorStrip: true,
  };
}
function metadataStyleLabel(style: MetadataStyle = "original") {
  return metadataStyles.find((item) => item.value === style)?.label || "Original";
}
function isValidQrDraft(value: string) {
  if (!value.trim() || /\s|[\u0000-\u001F]/.test(value)) return false;
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !!url.hostname && !url.username && !url.password;
  } catch {
    return false;
  }
}
const ratioOptions = RATIO_OPTIONS;
const uid = () => crypto.randomUUID();
function fingerprint(id: string, settings: unknown) {
  return `${id}:${JSON.stringify(settings)}`;
}
function metadataPayload(settings: Draft & { clientImageId: string; sourceId?: string; fileIndex?: number }): MetadataSubmission {
  const ratio = settings.aspectRatio;
  const custom = !ratioOptions.slice(0, -1).includes(ratio);
  return {
    ...settings,
    aspectRatio: custom ? "Custom" : ratio === "Default" ? "DEFAULT" : ratio,
    customAspectRatio: custom ? ratio : null,
  };
}
function toolForPath(path: string): Tool {
  return (Object.entries(routes).find(([, route]) => route === path)?.[0] as Tool) || "home";
}

export default function App() {
  const [pathname, setPathname] = useState(location.pathname);
  const [tool, setTool] = useState<Tool>(() => toolForPath(location.pathname));
  const [sources, setSources] = useState<Source[]>([]);
  const sourcesRef = useRef<Source[]>([]);
  const mountedRef = useRef(false);
  const previousMetadataDraft = useRef<{ sourceId: string; draft: Draft } | null>(null);
  sourcesRef.current = sources;
  const [metadataPreview, setMetadataPreview] = useState<{
    sourceId: string;
    key: string;
    url: string;
  } | null>(null);
  const [metadataPreviewPending, setMetadataPreviewPending] = useState(false);
  const [metadataPreviewError, setMetadataPreviewError] = useState("");
  const [addressLookup, setAddressLookup] = useState<{
    sourceId: string;
    address: string;
    status: "pending" | "resolved" | "error";
    message?: string;
  } | null>(null);
  const addressLookupRevisions = useRef(new Map<string, number>());
  const resolvedAddressBySource = useRef(new Map<string, string>());
  const addressLookupPromises = useRef(new Map<string, {
    address: string;
    promise: Promise<{ latitude: number; longitude: number } | null>;
  }>());
  const metadataPreviewController = useRef<MetadataPreviewController>({
    revision: 0,
    active: false,
    pending: null,
    timer: null,
  });
  const remotePreviewActive = useRef(false);
  const previewDispatchers = useRef<Partial<Record<Tool, () => void>>>({});
  const metadataPreviewCache = useRef(new Map<string, CachedMetadataPreview>());
  const previewSourceRegistrations = useRef(new Map<string, Promise<string | null>>());
  const previewSourceUseCounts = useRef(new Map<string, number>());
  const [palettePreview, setPalettePreview] = useState<PalettePreviewResponse | null>(null);
  const [palettePreviewPending, setPalettePreviewPending] = useState(false);
  const [palettePreviewError, setPalettePreviewError] = useState("");
  const palettePreviewCache = useRef(new Map<string, PalettePreviewResponse>());
  const palettePreviewController = useRef<PalettePreviewController>({ revision: 0, active: false, pending: null, timer: null });
  const palettePointerActive = useRef(false);
  const [paletteDispatchRevision, setPaletteDispatchRevision] = useState(0);
  const [selected, setSelected] = useState("");
  const selectedPreviewIdentity = useRef({ tool, selected, pathname });
  selectedPreviewIdentity.current = { tool, selected, pathname };
  const [dark, setDark] = useState(false);
  const [borderSize, setBorderSize] = useState(10);
  const [borderRatio, setBorderRatio] = useState("4:5");
  const [paletteCount, setPaletteCount] = useState(7);
  const [qrUrl, setQrUrl] = useState("");
  const [qrFormat, setQrFormat] = useState<"PNG" | "JPEG">("PNG");
  const [qrTransparent, setQrTransparent] = useState(false);
  const [qrUseReference, setQrUseReference] = useState(false);
  const [qrReferenceId, setQrReferenceId] = useState("");
  const [qrColors, setQrColors] = useState({ foreground: "#111827", background: "#FFFFFF" });
  const [qrInitialColors, setQrInitialColors] = useState({
    foreground: "#111827",
    background: "#FFFFFF",
  });
  const [qrResult, setQrResult] = useState<QrCodeResult | null>(null);
  const [qrResultKey, setQrResultKey] = useState("");
  const [qrDirty, setQrDirty] = useState(false);
  const [qrManualColors, setQrManualColors] = useState(false);
  const [qrPreview, setQrPreview] = useState<QrPreviewState | null>(null);
  const [qrPreviewPending, setQrPreviewPending] = useState(false);
  const [qrPreviewError, setQrPreviewError] = useState("");
  const [qrRetryRevision, setQrRetryRevision] = useState(0);
  const qrPreviewCache = useRef(new Map<string, QrCodeResult>());
  const qrPreviewController = useRef<QrPreviewController>({ revision: 0, active: false, pending: null, timer: null });
  const qrDraftKey = useRef("");
  const qrPromotionKey = useRef("");
  const [artifacts, setArtifacts] = useState<Record<string, Artifact>>({});
  const [activeArtifact, setActiveArtifact] = useState<Artifact | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [printMode, setPrintMode] = useState(false);
  const [compareOriginal, setCompareOriginal] = useState(false);
  const [printCanvas, setPrintCanvas] = useState<HTMLCanvasElement | null>(null);
  const [savedJob, setSavedJob] = useState<Job | null>(null);
  const [savedIndex, setSavedIndex] = useState(0);
  const [statusRetry, setStatusRetry] = useState(0);
  const [savedLoading, setSavedLoading] = useState(location.pathname.startsWith("/results/"));
  const [savedError, setSavedError] = useState("");
  const [savedPollingError, setSavedPollingError] = useState("");
  const [recoveryJobs, setRecoveryJobs] = useState<Record<string, { job: Job; tool: Tool }>>({});
  const [dragTarget, setDragTarget] = useState<Tool | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const selectedSource = sources.find((item) => item.id === selected) || null;
  const toolKey = (t: Tool, id: string) => `${t}:${id}`;
  const scheduleCurrentPreview = () => {
    const identity = selectedPreviewIdentity.current;
    const controller = identity.tool === "metadata"
      ? metadataPreviewController.current
      : identity.tool === "palette"
        ? palettePreviewController.current
        : identity.tool === "qrcode"
          ? qrPreviewController.current
          : null;
    if (!controller?.pending || !previewDispatchers.current[identity.tool] || controller.timer) return;
    const delay = controller.pending.delayMs;
    controller.timer = setTimeout(() => {
      controller.timer = null;
      if (selectedPreviewIdentity.current.tool === identity.tool)
        previewDispatchers.current[identity.tool]?.();
    }, delay);
  };
  const selectedArtifact = selectedSource ? artifacts[toolKey(tool, selectedSource.id)] : undefined;
  const shownUrl = selectedArtifact?.job.preview_urls[selectedArtifact.index] || "";
  const imageFor3d =
    savedJob?.preview_urls[savedIndex] ||
    (tool === "qrcode" ? qrResult?.image_data_url || "" : shownUrl);

  const navigate = useCallback((next: Tool | string, push = true) => {
    const path = next in routes ? routes[next as Tool] : next;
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

  const ingest = useCallback(
    (files: FileList | File[], targetTool?: Tool) => {
      const items = Array.from(files).filter((file) => file.size > 0);
      if (!items.length) return;
      const created: Source[] = items.map((file) => ({
        id: uid(),
        file,
        previewUrl: URL.createObjectURL(file),
        name: file.name,
        fileSizeBytes: file.size,
        width: null,
        height: null,
        metadataDraft: defaultMetadataDraft(file.name),
      }));
      if (!mountedRef.current) {
        created.forEach((source) => URL.revokeObjectURL(source.previewUrl));
        return;
      }
      setSources((prev) => [...prev, ...created]);
      setSelected((prev) => prev || created[0]?.id || "");
      if (targetTool) navigate(targetTool);
    },
    [navigate],
  );
  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => {
      const files = Array.from(event.clipboardData?.items || [])
        .map((item) => item.getAsFile())
        .filter((file): file is File => !!file);
      if (files.length) void ingest(files);
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [ingest]);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (metadataPreviewController.current.timer) {
        clearTimeout(metadataPreviewController.current.timer);
        metadataPreviewController.current.timer = null;
      }
      metadataPreviewController.current.revision += 1;
      metadataPreviewController.current.pending = null;
      if (palettePreviewController.current.timer) {
        clearTimeout(palettePreviewController.current.timer);
        palettePreviewController.current.timer = null;
      }
      palettePreviewController.current.revision += 1;
      palettePreviewController.current.pending = null;
      if (qrPreviewController.current.timer) {
        clearTimeout(qrPreviewController.current.timer);
        qrPreviewController.current.timer = null;
      }
      qrPreviewController.current.revision += 1;
      qrPreviewController.current.pending = null;
      metadataPreviewCache.current.forEach((preview) => URL.revokeObjectURL(preview.url));
      metadataPreviewCache.current.clear();
      sourcesRef.current.forEach((source) => URL.revokeObjectURL(source.previewUrl));
    };
  }, []);
  const removeSource = (id: string) => {
    addressLookupRevisions.current.set(id, (addressLookupRevisions.current.get(id) || 0) + 1);
    addressLookupPromises.current.delete(id);
    resolvedAddressBySource.current.delete(id);
    setAddressLookup((current) => current?.sourceId === id ? null : current);
    const removed = sourcesRef.current.find((item) => item.id === id);
    if (removed?.previewSourceId && !previewSourceUseCounts.current.has(removed.previewSourceId)) {
      void releasePreviewSource(removed.previewSourceId).catch(() => {});
    }
    for (const [key, cached] of metadataPreviewCache.current) {
      if (cached.sourceId === id) {
        URL.revokeObjectURL(cached.url);
        metadataPreviewCache.current.delete(key);
      }
    }
    if (metadataPreview?.sourceId === id) setMetadataPreview(null);
    if (qrReferenceId === id) {
      setQrReferenceId("");
      setQrUseReference(false);
    }
    sourcesRef.current = sourcesRef.current.filter((item) => item.id !== id);
    setSources((prev) => {
      const source = prev.find((item) => item.id === id);
      if (source) URL.revokeObjectURL(source.previewUrl);
      return prev.filter((item) => item.id !== id);
    });
    setSelected((prev) => (prev === id ? sources.find((item) => item.id !== id)?.id || "" : prev));
    setCompareOriginal(false);
    setArtifacts((prev) =>
      Object.fromEntries(Object.entries(prev).filter(([key]) => !key.endsWith(`:${id}`))),
    );
  };
  const updateDraft = <K extends keyof Draft,>(field: K, value: Draft[K]) => {
    if (!selectedSource) return;
    const sourceId = selectedSource.id;
    let clearResolvedCoordinates = false;
    if (field === "address" || field === "latitude" || field === "longitude") {
      addressLookupRevisions.current.set(sourceId, (addressLookupRevisions.current.get(sourceId) || 0) + 1);
      addressLookupPromises.current.delete(sourceId);
      setAddressLookup((current) => current?.sourceId === sourceId ? null : current);
      if (field === "address") {
        const resolvedAddress = resolvedAddressBySource.current.get(sourceId);
        clearResolvedCoordinates = !!resolvedAddress && String(value).trim() !== resolvedAddress;
        if (clearResolvedCoordinates) resolvedAddressBySource.current.delete(sourceId);
      } else {
        resolvedAddressBySource.current.delete(sourceId);
      }
    }
    setSources((prev) =>
      prev.map((source) =>
        source.id === sourceId
          ? {
              ...source,
              metadataDraft: {
                ...source.metadataDraft,
                [field]: value,
                ...(clearResolvedCoordinates ? { latitude: "", longitude: "" } : {}),
              },
            }
          : source,
      ),
    );
  };
  const commitAddress = (source: Source): Promise<{ latitude: number; longitude: number } | null> => {
    const address = source.metadataDraft.address.trim();
    if (!address || (source.metadataDraft.latitude.trim() && source.metadataDraft.longitude.trim())) {
      setAddressLookup((current) => current?.sourceId === source.id ? null : current);
      return Promise.resolve(null);
    }
    const pending = addressLookupPromises.current.get(source.id);
    if (pending?.address === address) return pending.promise;
    const revision = (addressLookupRevisions.current.get(source.id) || 0) + 1;
    addressLookupRevisions.current.set(source.id, revision);
    setAddressLookup({ sourceId: source.id, address, status: "pending" });
    let promise: Promise<{ latitude: number; longitude: number } | null>;
    promise = resolveAddress(address).then((coordinates) => {
      const latest = sourcesRef.current.find((item) => item.id === source.id);
      if (
        addressLookupRevisions.current.get(source.id) !== revision ||
        !latest || latest.metadataDraft.address.trim() !== address
      ) return null;
      setSources((previous) => previous.map((item) => item.id === source.id
        ? {
            ...item,
            metadataDraft: {
              ...item.metadataDraft,
              latitude: String(coordinates.latitude),
              longitude: String(coordinates.longitude),
            },
          }
        : item));
      resolvedAddressBySource.current.set(source.id, address);
      setAddressLookup({ sourceId: source.id, address, status: "resolved" });
      return coordinates;
    }).catch((error: unknown) => {
      if (addressLookupRevisions.current.get(source.id) !== revision) return null;
      const latest = sourcesRef.current.find((item) => item.id === source.id);
      if (!latest || latest.metadataDraft.address.trim() !== address) return null;
      setAddressLookup({
        sourceId: source.id,
        address,
        status: "error",
        message: error instanceof Error ? error.message : "Address lookup failed.",
      });
      return null;
    }).finally(() => {
      if (addressLookupPromises.current.get(source.id)?.promise === promise)
        addressLookupPromises.current.delete(source.id);
    });
    addressLookupPromises.current.set(source.id, { address, promise });
    return promise;
  };
  const updateArtifact = (t: Tool, id: string, artifact: Artifact) =>
    setArtifacts((prev) => ({ ...prev, [toolKey(t, id)]: artifact }));

  const pollers = useRef(
    new Map<string, { promise: Promise<Job>; subscribers: Set<(job: Job) => void> }>(),
  );
  const pollControllers = useRef(new Map<string, AbortController>());
  useEffect(
    () => () => {
      pollControllers.current.forEach((controller) => controller.abort());
      pollControllers.current.clear();
    },
    [],
  );
  const pendingJobs = useRef(
    new Map<string, { tool: Tool; entries: Array<{ id: string; key: string }> }>(),
  );
  const poll = useCallback((job: Job, onUpdate?: (job: Job) => void): Promise<Job> => {
    const existing = pollers.current.get(job.id);
    if (existing) {
      if (onUpdate) existing.subscribers.add(onUpdate);
      return existing.promise;
    }
    const controller = new AbortController();
    pollControllers.current.set(job.id, controller);
    const subscribers = new Set<(job: Job) => void>();
    if (onUpdate) subscribers.add(onUpdate);
    const polling = (async () => {
      let current = job;
      while (current.status === "queued" || current.status === "running") {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        if (controller.signal.aborted) throw new DOMException("Polling stopped", "AbortError");
        current = await refreshJob(current.status_url, controller.signal);
        subscribers.forEach((subscriber) => subscriber(current));
      }
      return current;
    })();
    pollers.current.set(job.id, { promise: polling, subscribers });
    void polling.then(
      () => {
        pollers.current.delete(job.id);
        pollControllers.current.delete(job.id);
      },
      () => {
        pollers.current.delete(job.id);
        pollControllers.current.delete(job.id);
      },
    );
    return polling;
  }, []);
  const startJob = async (initial: Job, t: Tool, entries: Array<{ id: string; key: string }>) => {
    setBusy(true);
    setMessage("");
    pendingJobs.current.set(initial.id, { tool: t, entries });
    if (entries[0])
      setActiveArtifact({
        job: initial,
        index: 0,
        fingerprint: entries[0].key,
        imageId: entries[0].id,
        tool: t,
      });
    let terminalFailure = false;
    try {
      const publishStatus = (job: Job) => {
        if (mountedRef.current)
          setActiveArtifact((active) => (active?.job.id === job.id ? { ...active, job } : active));
      };
      const completed =
        initial.status === "queued" || initial.status === "running"
          ? await poll(initial, publishStatus)
          : initial;
      if (completed.status === "failed") {
        terminalFailure = true;
        pendingJobs.current.delete(initial.id);
        setActiveArtifact({
          job: completed,
          index: 0,
          fingerprint: entries[0]?.key || "",
          imageId: entries[0]?.id,
          tool: t,
        });
        throw new Error(completed.error || "Processing failed");
      }
      for (const entry of entries) {
        const index = completed.outputs.findIndex((output) => output.client_image_id === entry.id);
        const resolved = index >= 0 ? index : entries.length === 1 ? 0 : -1;
        if (resolved >= 0 && sourcesRef.current.some((source) => source.id === entry.id))
          updateArtifact(t, entry.id, {
            job: completed,
            index: resolved,
            fingerprint: entry.key,
            imageId: entry.id,
            tool: t,
          });
      }
      pendingJobs.current.delete(initial.id);
      setActiveArtifact(null);
      setRecoveryJobs((previous) => {
        const next = { ...previous };
        delete next[initial.id];
        return next;
      });
      setMessage(
        `Generated ${completed.outputs.length} image${completed.outputs.length === 1 ? "" : "s"}.`,
      );
    } catch (error) {
      if (mountedRef.current) {
        const detail =
          error instanceof Error ? error.message : "Unable to check processing status.";
        if (!terminalFailure) {
          setRecoveryJobs((previous) => ({ ...previous, [initial.id]: { job: initial, tool: t } }));
          setMessage(`${detail} Job: ${initial.id}`);
        } else setMessage(detail);
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };
  const metaFingerprint = (source: Source) => fingerprint(source.id, source.metadataDraft);
  const ensurePreviewSource = async (candidate: Source, force = false): Promise<string | null> => {
    const currentSource = sourcesRef.current.find((item) => item.id === candidate.id);
    if (!force && currentSource?.previewSourceId) return currentSource.previewSourceId;
    const inFlight = previewSourceRegistrations.current.get(candidate.id);
    if (inFlight) return inFlight;

    const registration = registerPreviewSource(candidate.file)
      .then((result) => {
        if (!mountedRef.current || !sourcesRef.current.some((item) => item.id === candidate.id)) {
          void releasePreviewSource(result.source_id).catch(() => {});
          return null;
        }
        setSources((previousSources) =>
          previousSources.map((item) =>
            item.id === candidate.id
              ? { ...item, previewSourceId: result.source_id, width: result.width, height: result.height }
              : item,
          ),
        );
        return result.source_id;
      })
      .finally(() => {
        previewSourceRegistrations.current.delete(candidate.id);
      });
    previewSourceRegistrations.current.set(candidate.id, registration);
    return registration;
  };
  const retainPreviewSource = (sourceId: string) => {
    previewSourceUseCounts.current.set(
      sourceId,
      (previewSourceUseCounts.current.get(sourceId) || 0) + 1,
    );
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const remaining = (previewSourceUseCounts.current.get(sourceId) || 1) - 1;
      if (remaining > 0) {
        previewSourceUseCounts.current.set(sourceId, remaining);
        return;
      }
      previewSourceUseCounts.current.delete(sourceId);
      if (!sourcesRef.current.some((source) => source.previewSourceId === sourceId))
        void releasePreviewSource(sourceId).catch(() => {});
    };
  };
  useEffect(() => {
    const controller = metadataPreviewController.current;
    controller.revision += 1;
    const revision = controller.revision;
    if (controller.timer) clearTimeout(controller.timer);
    controller.timer = null;
    controller.pending = null;

    const source = selectedSource;
    if (tool !== "metadata" || pathname.startsWith("/results/") || !source) {
      setMetadataPreviewPending(false);
      return;
    }

    const key = metaFingerprint(source);
    const cached = metadataPreviewCache.current.get(key);
    if (cached) {
      metadataPreviewCache.current.delete(key);
      metadataPreviewCache.current.set(key, cached);
      setMetadataPreview({ sourceId: source.id, key, url: cached.url });
      setMetadataPreviewPending(false);
      setMetadataPreviewError("");
      previousMetadataDraft.current = { sourceId: source.id, draft: source.metadataDraft };
      return;
    }

    const previous = previousMetadataDraft.current;
    const changedFields = previous?.sourceId === source.id
      ? (Object.keys(source.metadataDraft) as Array<keyof Draft>).filter(
          (field) => source.metadataDraft[field] !== previous.draft[field],
        )
      : [];
    const textFields: Array<keyof Draft> = ["photoName", "address", "latitude", "longitude"];
    const textOnlyChange = changedFields.length > 0 && changedFields.every((field) => textFields.includes(field));
    previousMetadataDraft.current = { sourceId: source.id, draft: source.metadataDraft };
    setMetadataPreviewError("");
    setMetadataPreviewPending(true);

    const job: MetadataPreviewJob = {
      revision,
      key,
      source,
      settings: metadataPayload({ ...source.metadataDraft, clientImageId: source.id }),
      delayMs: textOnlyChange ? 200 : 0,
      retryCount: 0,
    };
    controller.pending = job;

    const isCurrent = (candidate: MetadataPreviewJob) => {
      const identity = selectedPreviewIdentity.current;
      const latestSource = sourcesRef.current.find((item) => item.id === candidate.source.id);
      return (
        mountedRef.current &&
        controller.revision === candidate.revision &&
        identity.tool === "metadata" &&
        !identity.pathname.startsWith("/results/") &&
        identity.selected === candidate.source.id &&
        !!latestSource &&
        metaFingerprint(latestSource) === candidate.key
      );
    };

    const renderNext = () => {
      if (controller.active || remotePreviewActive.current) return;
      const currentJob = controller.pending;
      if (!currentJob) return;
      controller.pending = null;
      controller.active = true;
      remotePreviewActive.current = true;
      const heldSourceIds = new Set<string>();
      const holdSource = (sourceId: string) => {
        if (!heldSourceIds.has(sourceId)) {
          heldSourceIds.add(sourceId);
          sourceReleases.push(retainPreviewSource(sourceId));
        }
      };
      const sourceReleases: Array<() => void> = [];

      void (async () => {
        try {
          let sourceId = await ensurePreviewSource(currentJob.source);
          if (!sourceId || !isCurrent(currentJob)) return;
          holdSource(sourceId);
          let result: Blob;
          try {
            result = await requestMetadataPreview(sourceId, currentJob.revision, currentJob.settings);
          } catch (error) {
            if ((error as { status?: number }).status !== 404 || !isCurrent(currentJob)) throw error;
            sourceId = await ensurePreviewSource(currentJob.source, true);
            if (!sourceId || !isCurrent(currentJob)) return;
            holdSource(sourceId);
            result = await requestMetadataPreview(sourceId, currentJob.revision, currentJob.settings);
          }
          if (!isCurrent(currentJob)) return;

          const previewUrl = URL.createObjectURL(result);
          const oldPreview = metadataPreviewCache.current.get(currentJob.key);
          if (oldPreview && oldPreview.url !== previewUrl) URL.revokeObjectURL(oldPreview.url);
          metadataPreviewCache.current.delete(currentJob.key);
          metadataPreviewCache.current.set(currentJob.key, {
            sourceId: currentJob.source.id,
            url: previewUrl,
          });
          while (metadataPreviewCache.current.size > 4) {
            const oldestKey = metadataPreviewCache.current.keys().next().value;
            if (!oldestKey) break;
            const oldest = metadataPreviewCache.current.get(oldestKey);
            if (oldest) URL.revokeObjectURL(oldest.url);
            metadataPreviewCache.current.delete(oldestKey);
          }
          setMetadataPreview({ sourceId: currentJob.source.id, key: currentJob.key, url: previewUrl });
          setMetadataPreviewError("");
        } catch (error) {
          if (isCurrent(currentJob)) {
            if ((error as { status?: number }).status === 429 && currentJob.retryCount < 2) {
              controller.pending = {
                ...currentJob,
                delayMs: 1000,
                retryCount: currentJob.retryCount + 1,
              };
            } else {
              setMetadataPreviewError(error instanceof Error ? error.message : "Metadata preview failed.");
            }
          }
        } finally {
          sourceReleases.forEach((release) => release());
          controller.active = false;
          remotePreviewActive.current = false;
          scheduleCurrentPreview();
          if (!controller.pending && isCurrent(currentJob)) setMetadataPreviewPending(false);
        }
      })();
    };

    previewDispatchers.current.metadata = renderNext;
    controller.timer = setTimeout(() => {
      controller.timer = null;
      renderNext();
    }, job.delayMs);
    return () => {
      if (controller.timer) clearTimeout(controller.timer);
      controller.timer = null;
      if (previewDispatchers.current.metadata === renderNext)
        delete previewDispatchers.current.metadata;
    };
  }, [tool, pathname, selected, selectedSource?.metadataDraft]);

  useEffect(() => {
    const controller = palettePreviewController.current;
    controller.revision += 1;
    const revision = controller.revision;
    if (controller.timer) clearTimeout(controller.timer);
    controller.timer = null;
    controller.pending = null;

    const source = selectedSource;
    if (tool !== "palette" || pathname.startsWith("/results/") || !source) {
      setPalettePreviewPending(false);
      return;
    }

    const key = `${source.id}:${paletteCount}`;
    const cached = palettePreviewCache.current.get(key);
    if (cached && (!source.previewSourceId || cached.source_id === source.previewSourceId)) {
      palettePreviewCache.current.delete(key);
      palettePreviewCache.current.set(key, cached);
      setPalettePreview(cached);
      setPalettePreviewPending(false);
      setPalettePreviewError("");
      return;
    }
    if (palettePointerActive.current) return;

    setPalettePreviewPending(true);
    setPalettePreviewError("");
    controller.pending = {
      revision,
      source,
      count: paletteCount,
      key,
      delayMs: 250,
      retryCount: 0,
    };

    const isCurrent = (candidate: PalettePreviewJob) => {
      const identity = selectedPreviewIdentity.current;
      return mountedRef.current && controller.revision === candidate.revision &&
        identity.tool === "palette" && !identity.pathname.startsWith("/results/") &&
        identity.selected === candidate.source.id &&
        `${candidate.source.id}:${paletteCount}` === candidate.key;
    };

    const runNext = () => {
      if (controller.active || remotePreviewActive.current) return;
      const candidate = controller.pending;
      if (!candidate) return;
      controller.pending = null;
      controller.active = true;
      remotePreviewActive.current = true;
      const heldSourceIds = new Set<string>();
      const sourceReleases: Array<() => void> = [];
      const holdSource = (sourceId: string) => {
        if (!heldSourceIds.has(sourceId)) {
          heldSourceIds.add(sourceId);
          sourceReleases.push(retainPreviewSource(sourceId));
        }
      };
      void (async () => {
        try {
          let sourceId = await ensurePreviewSource(candidate.source);
          if (!sourceId || !isCurrent(candidate)) return;
          holdSource(sourceId);
          let result: PalettePreviewResponse;
          try {
            result = await requestPalettePreview(sourceId, candidate.count);
          } catch (error) {
            if ((error as { status?: number }).status !== 404 || !isCurrent(candidate)) throw error;
            sourceId = await ensurePreviewSource(candidate.source, true);
            if (!sourceId || !isCurrent(candidate)) return;
            holdSource(sourceId);
            result = await requestPalettePreview(sourceId, candidate.count);
          }
          if (!isCurrent(candidate)) return;
          palettePreviewCache.current.delete(candidate.key);
          palettePreviewCache.current.set(candidate.key, result);
          while (palettePreviewCache.current.size > 12) {
            const oldest = palettePreviewCache.current.keys().next().value;
            if (!oldest) break;
            palettePreviewCache.current.delete(oldest);
          }
          setPalettePreview(result);
          setPalettePreviewError("");
        } catch (error) {
          if (isCurrent(candidate)) {
            if ((error as { status?: number }).status === 429 && candidate.retryCount < 2) {
              controller.pending = { ...candidate, delayMs: 1000, retryCount: candidate.retryCount + 1 };
            } else {
              setPalettePreviewError(error instanceof Error ? error.message : "Palette preview failed.");
            }
          }
        } finally {
          sourceReleases.forEach((release) => release());
          controller.active = false;
          remotePreviewActive.current = false;
          scheduleCurrentPreview();
          if (!controller.pending && isCurrent(candidate)) setPalettePreviewPending(false);
        }
      })();
    };

    previewDispatchers.current.palette = runNext;
    controller.timer = setTimeout(() => {
      controller.timer = null;
      runNext();
    }, controller.pending.delayMs);
    return () => {
      if (controller.timer) clearTimeout(controller.timer);
      controller.timer = null;
      if (previewDispatchers.current.palette === runNext)
        delete previewDispatchers.current.palette;
    };
  }, [tool, pathname, selected, selectedSource?.previewSourceId, paletteCount, paletteDispatchRevision]);

  const generateMetadata = async (all: boolean) => {
    const chosen = all ? sources : selectedSource ? [selectedSource] : [];
    if (!chosen.length) return;
    setBusy(true);
    setMessage("");
    const resolvedSources: Source[] = [];
    for (const source of chosen) {
      const draft = source.metadataDraft;
      if (draft.address.trim() && (!draft.latitude.trim() || !draft.longitude.trim())) {
        const coordinates = await commitAddress(source);
        if (!coordinates) {
          setBusy(false);
          setMessage("Could not resolve the address. Edit it or enter both coordinates before generating.");
          return;
        }
        resolvedSources.push({
          ...source,
          metadataDraft: {
            ...draft,
            latitude: String(coordinates.latitude),
            longitude: String(coordinates.longitude),
          },
        });
      } else {
        resolvedSources.push(source);
      }
    }
    const snapshots = resolvedSources.map((source) => ({
      source,
      settings: { ...source.metadataDraft, clientImageId: source.id },
      key: metaFingerprint(source),
    }));
    const stagedOverrides = new Map<string, string | null>();
    const heldSourceIds = new Set<string>();
    const releaseHolds: Array<() => void> = [];
    const holdSource = (sourceId: string) => {
      if (!heldSourceIds.has(sourceId)) {
        heldSourceIds.add(sourceId);
        releaseHolds.push(retainPreviewSource(sourceId));
      }
    };
    const tryRegister = async (source: Source, force = false): Promise<string | null> => {
      try {
        return await ensurePreviewSource(source, force);
      } catch {
        return null;
      }
    };
    const buildSubmission = () => {
      const files: File[] = [];
      const images = snapshots.map(({ source, settings }) => {
        const stagedId = stagedOverrides.has(source.id)
          ? stagedOverrides.get(source.id) || null
          : source.previewSourceId || null;
        if (stagedId) {
          holdSource(stagedId);
          return metadataPayload({ ...settings, sourceId: stagedId });
        }
        if (!all) return metadataPayload(settings);
        const fileIndex = files.length;
        files.push(source.file);
        return metadataPayload({ ...settings, fileIndex });
      });
      if (!all && images.length && !images[0].sourceId) files.push(chosen[0].file);
      return { files, images };
    };
    let submittedJob: Job | null = null;
    try {
      const activeSource = snapshots.find(({ source }) => source.id === selected)?.source;
      if (activeSource && !activeSource.previewSourceId) {
        stagedOverrides.set(activeSource.id, await tryRegister(activeSource));
      }
      const submit = (submission: ReturnType<typeof buildSubmission>) => all
        ? submitMetadataBatch(submission.files, { images: submission.images })
        : submitMetadataImage(submission.files[0] || null, submission.images[0]);
      try {
        submittedJob = await submit(buildSubmission());
      } catch (error) {
        if ((error as { status?: number }).status !== 404) throw error;
        // Expired or foreign staged IDs are re-registered once. If staging is
        // unavailable, the original browser-owned files remain a valid fallback.
        for (const { source } of snapshots) {
          const stagedId = stagedOverrides.has(source.id)
            ? stagedOverrides.get(source.id)
            : source.previewSourceId || null;
          if (stagedId) stagedOverrides.set(source.id, await tryRegister(source, true));
        }
        submittedJob = await submit(buildSubmission());
      }
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Metadata generation failed.");
    } finally {
      releaseHolds.forEach((release) => release());
    }
    if (submittedJob) {
      await startJob(
        submittedJob,
        "metadata",
        snapshots.map(({ source, key }) => ({ id: source.id, key })),
      );
    }
  };
  const generateBorder = async (all: boolean) => {
    const chosen = all ? sources : selectedSource ? [selectedSource] : [];
    if (!chosen.length) return;
    setBusy(true);
    setMessage("");
    const key = fingerprint(tool, { borderSize, borderRatio });
    const stagedIds = await Promise.all(chosen.map(async (source) => {
      if (source.previewSourceId) return source.previewSourceId;
      try {
        return await ensurePreviewSource(source);
      } catch {
        return null;
      }
    }));
    const buildSubmission = () => {
      const files: File[] = [];
      const sourceIds = chosen.map((source, index) => {
        const sourceId = stagedIds[index];
        if (sourceId) return sourceId;
        files.push(source.file);
        return null;
      });
      return {
        files,
        payload: {
          clientImageIds: chosen.map((source) => source.id),
          sourceIds,
          borderSize,
          aspectRatio: borderRatio,
        },
      };
    };
    let releaseHolds: Array<() => void> = [];
    try {
      const submit = () => {
        releaseHolds = [...new Set(stagedIds.filter((value): value is string => !!value))]
          .map((sourceId) => retainPreviewSource(sourceId));
        const submission = buildSubmission();
        return submitBorderBatch(submission.files, submission.payload);
      };
      let job: Job;
      try {
        job = await submit();
      } catch (error) {
        if ((error as { status?: number }).status !== 404) throw error;
        releaseHolds.forEach((release) => release());
        releaseHolds = [];
        for (let index = 0; index < chosen.length; index += 1) {
          if (!stagedIds[index]) continue;
          try {
            stagedIds[index] = await ensurePreviewSource(chosen[index], true);
          } catch {
            stagedIds[index] = null;
          }
        }
        job = await submit();
      }
      await startJob(
        job,
        "border",
        chosen.map((source) => ({
          id: source.id,
          key: fingerprint(source.id, { borderSize, borderRatio }),
        })),
      );
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Border generation failed.");
    } finally {
      releaseHolds.forEach((release) => release());
    }
  };
  const generatePalette = async () => {
    if (!selectedSource) return;
    setBusy(true);
    setMessage("");
    const source = selectedSource;
    const key = fingerprint(source.id, { paletteCount });
    try {
      let sourceId = source.previewSourceId;
      if (!sourceId) {
        try { sourceId = await ensurePreviewSource(source) || undefined; }
        catch { sourceId = undefined; }
      }
      let job: Job;
      let releaseSource = sourceId ? retainPreviewSource(sourceId) : null;
      try {
        try {
          job = await submitPalette(sourceId ? null : source.file, paletteCount, source.id, sourceId);
        } catch (error) {
          if (!sourceId || (error as { status?: number }).status !== 404) throw error;
          let replacementId: string | undefined;
          try { replacementId = await ensurePreviewSource(source, true) || undefined; }
          catch { replacementId = undefined; }
          if (replacementId) {
            const releaseReplacement = retainPreviewSource(replacementId);
            try {
              job = await submitPalette(null, paletteCount, source.id, replacementId);
            } catch (retryError) {
              if ((retryError as { status?: number }).status !== 404) throw retryError;
              job = await submitPalette(source.file, paletteCount, source.id);
            } finally {
              releaseReplacement();
            }
          } else {
            job = await submitPalette(source.file, paletteCount, source.id);
          }
        }
      } finally {
        releaseSource?.();
      }
      if (sourcesRef.current.some((item) => item.id === source.id))
        updateArtifact("palette", source.id, {
          job,
          index: 0,
          fingerprint: key,
          imageId: source.id,
          tool: "palette",
        });
      setBusy(false);
      setMessage("Palette generated from the original image.");
    } catch (error) {
      setBusy(false);
      setMessage(error instanceof Error ? error.message : "Palette extraction failed.");
    }
  };
  const qrSettingsKey = fingerprint("qr", {
    url: qrUrl,
    useReference: qrUseReference,
    referenceId: qrUseReference ? qrReferenceId : "",
    format: qrFormat,
    transparent: qrTransparent,
    manualColors: qrManualColors,
    colors: qrManualColors ? qrColors : null,
  });
  qrDraftKey.current = qrSettingsKey;
  const qrStale = !!qrResult && qrResultKey !== qrSettingsKey;
  const currentQrPreview = !isValidQrDraft(qrUrl)
    ? null
    : qrPreview?.key === qrSettingsKey
      ? qrPreview.result
      : qrResultKey === qrSettingsKey
        ? qrResult
        : null;
  const promoteQrResult = (key: string, result: QrCodeResult) => {
    qrPromotionKey.current = "";
    setQrResult(result);
    setQrResultKey(key);
    setQrDirty(false);
    setMessage("");
  };
  const generateQr = () => {
    if (!isValidQrDraft(qrUrl)) {
      setQrPreviewError(qrUrl.trim() ? "Enter an absolute HTTP(S) URL with a hostname." : "Enter a URL to create a QR code.");
      return;
    }
    const key = qrSettingsKey;
    const visible = qrPreviewCache.current.get(key) || (qrPreview?.key === key ? qrPreview.result : null);
    if (visible) {
      promoteQrResult(key, visible);
      return;
    }
    qrPromotionKey.current = key;
    setQrPreviewError("");
    setMessage("Preparing the current QR preview for download…");
    if (!qrPreviewPending) setQrRetryRevision((revision) => revision + 1);
  };

  useEffect(() => {
    const controller = qrPreviewController.current;
    controller.revision += 1;
    const revision = controller.revision;
    if (controller.timer) clearTimeout(controller.timer);
    controller.timer = null;
    controller.pending = null;

    if (qrPromotionKey.current && qrPromotionKey.current !== qrSettingsKey) qrPromotionKey.current = "";
    if (tool !== "qrcode" || pathname.startsWith("/results/")) {
      setQrPreviewPending(false);
      return;
    }
    const trimmedUrl = qrUrl.trim();
    if (!trimmedUrl) {
      setQrPreviewPending(false);
      setQrPreviewError("");
      setQrPreview(null);
      setQrResult(null);
      setQrResultKey("");
      return;
    }
    if (!isValidQrDraft(qrUrl)) {
      setQrPreviewPending(false);
      setQrPreviewError("Enter an absolute HTTP(S) URL with a hostname.");
      return;
    }

    const key = qrSettingsKey;
    const cached = qrPreviewCache.current.get(key);
    if (cached) {
      qrPreviewCache.current.delete(key);
      qrPreviewCache.current.set(key, cached);
      setQrPreview({ key, result: cached });
      setQrPreviewPending(false);
      setQrPreviewError("");
      if (!qrManualColors) {
        setQrColors({ foreground: cached.foreground, background: cached.background });
        setQrInitialColors({ foreground: cached.foreground, background: cached.background });
      }
      if (qrPromotionKey.current === key) promoteQrResult(key, cached);
      return;
    }

    setQrPreviewPending(true);
    setQrPreviewError("");
    controller.pending = {
      revision,
      key,
      url: qrUrl,
      format: qrFormat,
      transparent: qrTransparent,
      useReference: qrUseReference,
      referenceId: qrReferenceId,
      manualColors: qrManualColors,
      colors: { ...qrColors },
      delayMs: 200,
      retryCount: 0,
    };

    const isCurrent = (candidate: QrPreviewJob) => {
      const identity = selectedPreviewIdentity.current;
      return mountedRef.current && controller.revision === candidate.revision &&
        identity.tool === "qrcode" && !identity.pathname.startsWith("/results/") &&
        qrDraftKey.current === candidate.key;
    };
    const runNext = () => {
      if (controller.active || remotePreviewActive.current) return;
      const candidate = controller.pending;
      if (!candidate) return;
      controller.pending = null;
      controller.active = true;
      remotePreviewActive.current = true;
      void (async () => {
        try {
          const form = new FormData();
          form.append("url", candidate.url);
          form.append("format", candidate.format.toLowerCase());
          form.append("transparent_background", String(candidate.transparent));
          if (candidate.manualColors) {
            form.append("foreground", candidate.colors.foreground);
            form.append("background", candidate.colors.background);
          }
          if (candidate.useReference && candidate.referenceId) {
            const reference = sourcesRef.current.find((item) => item.id === candidate.referenceId);
            if (!reference) throw new Error("Choose an available reference image.");
            const heldIds = new Set<string>();
            const releaseHolds: Array<() => void> = [];
            const holdSource = (sourceId: string) => {
              if (!heldIds.has(sourceId)) {
                heldIds.add(sourceId);
                releaseHolds.push(retainPreviewSource(sourceId));
              }
            };
            const useUploadedReference = () => {
              form.delete("reference_source_id");
              form.set("reference_image", reference.file);
            };
            try {
              let sourceId: string | null = null;
              try {
                sourceId = await ensurePreviewSource(reference);
              } catch {
                // A QR preview can use the existing multipart path when staging is full.
              }
              if (!isCurrent(candidate)) return;
              let result: QrCodeResult;
              if (!sourceId) {
                useUploadedReference();
                result = await requestQrCode(form);
              } else {
                holdSource(sourceId);
                form.append("reference_source_id", sourceId);
                try {
                  result = await requestQrCode(form);
                } catch (error) {
                  if ((error as { status?: number }).status !== 404 || !isCurrent(candidate)) throw error;
                  let replacementId: string | null = null;
                  try {
                    replacementId = await ensurePreviewSource(reference, true);
                  } catch {
                    // Fall through to the existing multipart reference upload.
                  }
                  if (!isCurrent(candidate)) return;
                  if (replacementId) {
                    holdSource(replacementId);
                    form.set("reference_source_id", replacementId);
                    try {
                      result = await requestQrCode(form);
                    } catch (retryError) {
                      if ((retryError as { status?: number }).status !== 404) throw retryError;
                      useUploadedReference();
                      result = await requestQrCode(form);
                    }
                  } else {
                    useUploadedReference();
                    result = await requestQrCode(form);
                  }
                }
              }
              if (!isCurrent(candidate)) return;
              publishQrPreview(candidate, result);
            } finally {
              releaseHolds.forEach((release) => release());
            }
          } else {
            const result = await requestQrCode(form);
            if (!isCurrent(candidate)) return;
            publishQrPreview(candidate, result);
          }
        } catch (error) {
          if (isCurrent(candidate)) {
            if ((error as { status?: number }).status === 429 && candidate.retryCount < 2) {
              controller.pending = { ...candidate, delayMs: 1000, retryCount: candidate.retryCount + 1 };
            } else {
              setQrPreviewError(error instanceof Error ? error.message : "QR preview failed.");
            }
          }
        } finally {
          controller.active = false;
          remotePreviewActive.current = false;
          scheduleCurrentPreview();
          if (!controller.pending && isCurrent(candidate)) setQrPreviewPending(false);
        }
      })();
    };
    const publishQrPreview = (candidate: QrPreviewJob, result: QrCodeResult) => {
      qrPreviewCache.current.delete(candidate.key);
      qrPreviewCache.current.set(candidate.key, result);
      while (qrPreviewCache.current.size > 6) {
        const oldest = qrPreviewCache.current.keys().next().value;
        if (!oldest) break;
        qrPreviewCache.current.delete(oldest);
      }
      setQrPreview({ key: candidate.key, result });
      setQrPreviewError("");
      if (!candidate.manualColors) {
        setQrColors({ foreground: result.foreground, background: result.background });
        setQrInitialColors({ foreground: result.foreground, background: result.background });
      }
      setQrDirty(false);
      if (qrPromotionKey.current === candidate.key) {
        promoteQrResult(candidate.key, result);
        setMessage("");
      }
    };
    previewDispatchers.current.qrcode = runNext;
    controller.timer = setTimeout(() => {
      controller.timer = null;
      runNext();
    }, 200);
    return () => {
      if (controller.timer) clearTimeout(controller.timer);
      controller.timer = null;
      if (previewDispatchers.current.qrcode === runNext)
        delete previewDispatchers.current.qrcode;
    };
  }, [tool, pathname, qrSettingsKey, qrRetryRevision]);
  const retryJob = async (jobId: string) => {
    const recovery = recoveryJobs[jobId];
    if (!recovery || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const latest = await refreshJob(recovery.job.status_url);
      const result =
        latest.status === "queued" || latest.status === "running"
          ? await poll(latest, (job) => {
              if (mountedRef.current)
                setRecoveryJobs((previous) =>
                  previous[jobId]
                    ? { ...previous, [jobId]: { ...previous[jobId], job } }
                    : previous,
                );
            })
          : latest;
      if (result.status === "failed") {
        pendingJobs.current.delete(result.id);
        setActiveArtifact((active) =>
          active?.job.id === result.id ? { ...active, job: result } : active,
        );
        setRecoveryJobs((previous) => {
          const next = { ...previous };
          delete next[jobId];
          return next;
        });
        throw new Error(result.error || "Processing failed");
      }
      const pending = pendingJobs.current.get(result.id);
      if (pending) {
        for (const entry of pending.entries) {
          const outputIndex = result.outputs.findIndex(
            (output) => output.client_image_id === entry.id,
          );
          const index = outputIndex >= 0 ? outputIndex : pending.entries.length === 1 ? 0 : -1;
          if (index >= 0 && sourcesRef.current.some((source) => source.id === entry.id))
            updateArtifact(pending.tool, entry.id, {
              job: result,
              index,
              fingerprint: entry.key,
              imageId: entry.id,
              tool: pending.tool,
            });
        }
        pendingJobs.current.delete(result.id);
      }
      setRecoveryJobs((previous) => {
        const next = { ...previous };
        delete next[jobId];
        return next;
      });
      setActiveArtifact((active) => (active?.job.id === result.id ? null : active));
      setMessage("Status updated. Outputs are ready.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Status check failed.");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    const match = pathname.match(/^\/results\/([^/]+)$/);
    if (!match) return;
    let live = true;
    let hasLoadedJob = false;
    setSavedLoading(true);
    setSavedError("");
    setSavedPollingError("");
    setSavedJob(null);
    const load = async () => {
      try {
        const job = await getJob(match[1]);
        if (!live) return;
        hasLoadedJob = true;
        setSavedJob(job);
        setSavedIndex(0);
        setSavedLoading(false);
        if (job.status === "queued" || job.status === "running") {
          const terminal = await poll(job, (status) => {
            if (live) setSavedJob(status);
          });
          if (live) {
            setSavedJob(terminal);
            setSavedPollingError("");
          }
        }
      } catch (error) {
        if (!live) return;
        const detail = error instanceof Error ? error.message : "Unable to load this job.";
        if (hasLoadedJob) setSavedPollingError(detail);
        else setSavedError(detail);
        setSavedLoading(false);
      }
    };
    void load();
    return () => {
      live = false;
    };
  }, [pathname, poll, statusRetry]);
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
      : selectedArtifact?.job;
  const currentMetadataPreview =
    selectedSource &&
    metadataPreview?.sourceId === selectedSource.id
      ? metadataPreview.url
      : "";
  const currentMetadataArtifact =
    !!selectedSource &&
    !!selectedArtifact &&
    selectedArtifact.fingerprint === metaFingerprint(selectedSource);
  const currentBorderArtifact =
    !!selectedSource &&
    !!selectedArtifact &&
    selectedArtifact.fingerprint === fingerprint(selectedSource.id, { borderSize, borderRatio });
  const currentPaletteArtifact =
    !!selectedSource && !!selectedArtifact &&
    selectedArtifact.fingerprint === fingerprint(selectedSource.id, { paletteCount });
  const currentPaletteColors = selectedSource && palettePreview &&
    palettePreviewCache.current.get(`${selectedSource.id}:${paletteCount}`) === palettePreview
    ? palettePreview.palette
    : currentPaletteArtifact ? selectedArtifact?.job.palette || [] : [];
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
  const artifactIsStale = (artifact: Artifact) => {
    const source = sources.find((item) => item.id === artifact.imageId);
    if (!source) return false;
    const expected =
      artifact.tool === "metadata"
        ? metaFingerprint(source)
        : artifact.tool === "border"
          ? fingerprint(source.id, { borderSize, borderRatio })
          : artifact.tool === "palette"
            ? fingerprint(source.id, { paletteCount })
            : artifact.fingerprint;
    return artifact.fingerprint !== expected;
  };
  const isStale = !!selectedArtifact && artifactIsStale(selectedArtifact);
  const jobHasStaleOutputs =
    !!currentJob &&
    currentJob.outputs.some((output) => {
      const id = output.client_image_id;
      if (!id) return false;
      const outputArtifact = Object.values(artifacts).find(
        (artifact) => artifact.job.id === currentJob.id && artifact.imageId === id,
      );
      return !!outputArtifact && artifactIsStale(outputArtifact);
    });
  const uploadClick = () => fileInput.current?.click();
  const dropHandler = (event: React.DragEvent) => {
    event.preventDefault();
    event.stopPropagation();
    void ingest(event.dataTransfer.files);
  };

  const resetMetadata = () => {
    if (!selectedSource) return;
    addressLookupRevisions.current.set(selectedSource.id, (addressLookupRevisions.current.get(selectedSource.id) || 0) + 1);
    addressLookupPromises.current.delete(selectedSource.id);
    resolvedAddressBySource.current.delete(selectedSource.id);
    setAddressLookup((current) => current?.sourceId === selectedSource.id ? null : current);
    setSources((previous) =>
      previous.map((source) =>
        source.id === selectedSource.id
          ? {
              ...source,
              metadataDraft: defaultMetadataDraft(source.name),
            }
          : source,
      ),
    );
  };
  const resetQr = () => {
    setQrUrl("");
    setQrFormat("PNG");
    setQrTransparent(false);
    setQrUseReference(false);
    setQrReferenceId("");
    setQrManualColors(false);
    setQrColors(qrInitialColors);
    setQrDirty(false);
    setQrPreview(null);
    setQrResult(null);
    setQrResultKey("");
    setQrPreviewError("");
    setMessage("");
  };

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
      <header className="sticky top-0 z-30 border-b border-[var(--border-subtle)] bg-[var(--bg-glass)] backdrop-blur-xl">
        <div className="mx-auto flex max-w-[1800px] items-center justify-between px-4 py-3 md:px-8">
          <button
            data-testid="brand-home"
            className="flex items-center gap-2 font-display text-lg font-extrabold"
            onClick={() => navigateTool("home")}
          >
            <span className="grid h-8 w-8 place-items-center rounded-xl bg-[var(--accent-primary)] text-[var(--fg-on-accent)]">
              <FileImage size={17} />
            </span>
            Image Toolkit
          </button>
          <nav className="hidden gap-1 md:flex">
            {(["home", "metadata", "border", "palette", "qrcode"] as Tool[]).map((item) => (
              <button
                key={item}
                  data-testid={`nav-${item}`}
                onClick={() => navigateTool(item)}
                className={`rounded-xl px-3 py-2 text-sm transition ${tool === item ? "bg-[var(--bg-subtle)] font-semibold" : "text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)]"}`}
              >
                {labels[item]}
              </button>
            ))}
          </nav>
          <div className="flex items-center gap-2">
            <button onClick={uploadClick} className="btn-primary">
              <Upload size={16} /> <span className="hidden sm:inline">Upload</span>
            </button>
            <button
              data-testid="theme-toggle"
              aria-label="Toggle dark mode"
              className="icon-button"
              onClick={() => setDark(!dark)}
            >
              {dark ? <Sun size={18} /> : <Moon size={18} />}
            </button>
          </div>
        </div>
      </header>
      {tool === "home" && !isResults ? (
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
            <div className="mx-auto grid max-w-4xl grid-cols-1 gap-5 sm:grid-cols-2">
              {(["metadata", "border", "palette", "qrcode"] as Tool[]).map((item, index) => (
                <button
                  type="button"
                  key={item}
                  data-testid={`tool-card-${item}`}
                  onClick={() => navigateTool(item)}
                  onDragOver={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    setDragTarget(item);
                  }}
                  onDragLeave={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    setDragTarget(null);
                  }}
                  onDrop={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    setDragTarget(null);
                    if (event.dataTransfer.files.length)
                      void ingest(event.dataTransfer.files, item);
                  }}
                  className={`toolkit-tile group flex min-h-56 flex-col justify-between rounded-2xl p-6 text-left sm:p-7 ${dragTarget === item ? "ring-2 ring-[var(--accent-brand)]" : ""}`}
                >
                  <div className="space-y-5">
                    <div className="flex items-center justify-between">
                      <span className="grid h-11 w-11 place-items-center rounded-xl bg-[var(--bg-subtle)] text-[var(--fg-primary)] transition group-hover:bg-[var(--accent-primary)] group-hover:text-[var(--fg-on-accent)]">
                        {
                          [
                            <FileImage size={20} />,
                            <FolderOpen size={20} />,
                            <Palette size={20} />,
                            <ImagePlus size={20} />,
                          ][index]
                        }
                      </span>
                      <span className="text-xs font-mono text-[var(--fg-muted)]">
                        {["EXIF · GPS", "1:1 · 4:5 · 16:9", "1–32 COLORS", "URL · COLOR"][index]}
                      </span>
                    </div>
                    <div>
                      <h2 className="text-lg font-semibold tracking-tight">{labels[item]}</h2>
                      <p className="mt-1.5 text-sm leading-relaxed text-[var(--fg-secondary)]">
                        {
                          [
                            "Compose location and photo details onto your image.",
                            "Add a white print border at your chosen ratio.",
                            "Extract backend-matched swatches and frequencies.",
                            "Create a downloadable QR code from a URL.",
                          ][index]
                        }
                      </p>
                    </div>
                  </div>
                  <div className="mt-7 flex items-center justify-between border-t border-[var(--border-subtle)] pt-4 text-xs font-medium">
                    <span>{sources.length ? "Open tool or drop files" : "Open tool"}</span>
                    <ArrowRight
                      size={16}
                      className="text-[var(--fg-muted)] transition group-hover:translate-x-1 group-hover:text-[var(--fg-primary)]"
                    />
                  </div>
                </button>
              ))}
            </div>
            <p className="text-center text-xs text-[var(--fg-muted)]">
              Your workspace starts empty. Uploads stay in this browser session.
            </p>
          </div>
        </main>
      ) : (
        <main className="mx-auto w-full max-w-[1800px] space-y-5 px-4 py-6 md:px-8">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <button
                className="mb-2 flex items-center gap-1 text-sm text-[var(--fg-secondary)]"
                onClick={() => navigateTool("home")}
              >
                <ArrowLeft size={15} /> Workspace
              </button>
              <h1 className="font-display text-3xl font-extrabold">
                {isResults ? "Saved job" : labels[tool]}
              </h1>
              <p className="mt-1 text-sm text-[var(--fg-secondary)]">
                {isResults
                  ? "Generated outputs saved by the processing service."
                  : "Original files stay in your workspace until you remove them."}
              </p>
            </div>
            {!isResults && tool !== "qrcode" && (
              <button className="btn-secondary" onClick={uploadClick}>
                <ImagePlus size={16} /> Add images
              </button>
            )}
          </div>
          {!isResults && (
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
          )}
          <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(340px,1fr)]">
            <section className="min-w-0 space-y-4">
              <div
                className="preview-panel"
                onDrop={dropHandler}
                onDragOver={(e) => e.preventDefault()}
              >
                {isResults && savedLoading ? (
                  <div className="placeholder">
                    <span className="animate-pulse">Loading saved job…</span>
                  </div>
                ) : isResults && savedError ? (
                  <div className="placeholder">
                    <span>Unable to load this saved job.</span>
                    <small>{savedError}</small>
                    <button
                      className="btn-secondary mt-2"
                      onClick={() => setStatusRetry((value) => value + 1)}
                    >
                      Retry status
                    </button>
                  </div>
                ) : isResults && savedJob?.status === "failed" && !savedJob.outputs.length ? (
                  <div className="placeholder">
                    <span>This job failed.</span>
                    <small>
                      {savedJob.error || "The processing service could not create an output."}
                    </small>
                  </div>
                ) : isResults && savedJob && !savedJob.outputs.length ? (
                  <div className="placeholder">
                    <span>This job has no generated images.</span>
                  </div>
                ) : tool === "border" && selectedSource && !isResults && !compareOriginal && !currentBorderArtifact ? (
                  <BorderLivePreview
                    src={selectedSource.previewUrl}
                    fallbackSrc={selectedSource.previewSourceId
                      ? `/api/preview-sources/${encodeURIComponent(selectedSource.previewSourceId)}/display`
                      : undefined}
                    onRequestFallback={async () => {
                      try {
                        const sourceId = await ensurePreviewSource(selectedSource);
                        return sourceId
                          ? `/api/preview-sources/${encodeURIComponent(sourceId)}/display`
                          : null;
                      } catch {
                        return null;
                      }
                    }}
                    name={selectedSource.name}
                    width={selectedSource.width}
                    height={selectedSource.height}
                    borderPercent={borderSize}
                    ratio={borderRatio}
                    onDimensions={(width, height) => setSources((items) => items.map((item) => item.id === selectedSource.id ? { ...item, width, height } : item))}
                  />
                ) : tool === "palette" && selectedSource && !compareOriginal && currentPaletteColors.length > 0 ? (
                  <div
                    data-testid="palette-live-preview"
                    data-preview-count={paletteCount}
                    className="grid max-w-full gap-2"
                    style={{
                      gridTemplateColumns: `repeat(${currentPaletteColors.length}, minmax(0, 1fr))`,
                      width: `min(100%, ${currentPaletteColors.length * 65}vh)`,
                      aspectRatio: `${currentPaletteColors.length} / 1`,
                    }}
                  >
                    {currentPaletteColors.map((color) => (
                      <div key={color.hex} className="aspect-square rounded-lg shadow-sm" title={`${color.hex} · ${(color.frequency * 100).toFixed(1)}%`} style={{ backgroundColor: color.hex }} />
                    ))}
                  </div>
                ) : currentPreview ? (
                  <img
                    className="max-h-[65vh] max-w-full rounded-xl object-contain shadow-lg"
                    src={currentPreview}
                    alt={
                      tool === "qrcode"
                        ? "Generated QR code"
                        : compareOriginal
                          ? "Original image"
                          : "Backend generated preview"
                    }
                  />
                ) : selectedSource && tool !== "qrcode" ? (
                  <img
                    className="max-h-[65vh] max-w-full rounded-xl object-contain"
                    src={selectedSource.previewUrl}
                    alt={selectedSource.name}
                    onLoad={(event) => {
                      const { naturalWidth, naturalHeight } = event.currentTarget;
                      setSources((items) =>
                        items.map((item) =>
                          item.id === selectedSource.id
                            ? { ...item, width: naturalWidth, height: naturalHeight }
                            : item,
                        ),
                      );
                    }}
                  />
                ) : (
                  <div className="placeholder">
                    <Upload size={42} />
                    <span>
                      {tool === "qrcode"
                        ? "Generate a QR code to preview it here"
                        : "Drop images here or upload to begin"}
                    </span>
                    {!isResults && (
                      <button className="btn-primary mt-2" onClick={uploadClick}>
                        Choose files
                      </button>
                    )}
                  </div>
                )}
                {selectedSource &&
                  !currentPreview &&
                  tool !== "home" &&
                  tool !== "qrcode" &&
                  tool !== "border" &&
                  tool !== "metadata" &&
                  tool !== "palette" &&
                  !isResults && (
                    <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
                      Generate to create a preview
                    </div>
                  )}
                {tool === "metadata" && !isResults && metadataPreviewPending && (
                  <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
                    Updating live preview…
                  </div>
                )}
                {tool === "palette" && !isResults && palettePreviewPending && (
                  <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
                    Updating palette preview…
                  </div>
                )}
                {tool === "palette" && !isResults && palettePreviewError && (
                  <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
                    Palette preview unavailable. {palettePreviewError}
                  </div>
                )}
                {tool === "qrcode" && !isResults && qrPreviewPending && (
                  <div className="absolute bottom-4 rounded-full bg-black/70 px-4 py-2 text-xs text-white">
                    Updating live QR preview…
                  </div>
                )}
                {tool === "qrcode" && !isResults && qrPreviewError && (
                  <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
                    Live QR preview unavailable. {qrPreviewError}
                  </div>
                )}
                {tool === "metadata" && !isResults && metadataPreviewError && (
                  <div className="absolute bottom-4 max-w-[90%] rounded-xl bg-amber-100 px-4 py-2 text-xs text-amber-950">
                    Live preview unavailable. {metadataPreviewError}
                  </div>
                )}
                <div className="absolute right-4 top-4 flex flex-wrap justify-end gap-2">
                  {selectedSource &&
                    selectedArtifact &&
                    selectedArtifact.job.status === "succeeded" && (
                      <button
                        className="btn-secondary bg-[var(--bg-surface)]"
                        onClick={() => setCompareOriginal(!compareOriginal)}
                      >
                        {compareOriginal ? "Show generated" : "Compare original"}
                      </button>
                    )}
                  {(currentJob?.status === "succeeded" ||
                    (tool === "qrcode" && !!qrResult && !qrDirty && !qrStale)) && (
                    <button
                      className="icon-button bg-[var(--bg-surface)]"
                      title="3D print view"
                      onClick={() => setPrintMode(true)}
                    >
                      3D
                    </button>
                  )}
                  {currentJob?.status === "succeeded" && (
                    <button
                      data-testid="job-zip"
                      className="btn-secondary bg-[var(--bg-surface)]"
                      disabled={jobHasStaleOutputs}
                      title={
                        jobHasStaleOutputs
                          ? "Generate current results before downloading this job."
                          : `Download all ${currentJob.outputs.length} outputs from this job`
                      }
                      onClick={() => saveBlob(`/download-all/${currentJob.id}`)}
                    >
                      <Download size={16} /> ZIP · {currentJob.outputs.length}
                    </button>
                  )}
                </div>
              </div>
              {message && (
                <div className="notice" role="status">
                  {message}
                  {isResults && (
                    <button
                      className="ml-3 underline"
                      onClick={() => setStatusRetry((value) => value + 1)}
                    >
                      Retry status
                    </button>
                  )}
                </div>
              )}
              {savedPollingError && isResults && (
                <div className="notice" role="status">
                  Status checks stopped: {savedPollingError}
                  <button
                    className="ml-3 underline"
                    disabled={busy}
                    onClick={() => setStatusRetry((value) => value + 1)}
                  >
                    Retry status
                  </button>
                </div>
              )}
              {currentJob && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-[var(--fg-secondary)]">
                    <span>
                      Status:{" "}
                      <b className="capitalize text-[var(--fg-primary)]">{currentJob.status}</b>
                      {currentJob.status === "failed" && currentJob.error
                        ? ` · ${currentJob.error}`
                        : ""}
                    </span>
                    {currentJob.status === "succeeded" && (
                      <span>
                        {currentJob.outputs.length} output
                        {currentJob.outputs.length === 1 ? "" : "s"} ·{" "}
                        <a className="underline" href={currentJob.results_page_url}>
                          Open saved results
                        </a>
                      </span>
                    )}
                  </div>
                  {(currentJob.status === "queued" || currentJob.status === "running") && (
                    <div
                      className="h-1.5 overflow-hidden rounded-full bg-[var(--bg-subtle)]"
                      aria-label="Processing in progress"
                    >
                      <div className="h-full w-1/3 animate-pulse rounded-full bg-[var(--accent-brand)]" />
                    </div>
                  )}
                </div>
              )}
              {tool === "palette" && currentPaletteColors.length > 0 && (
                  <div className="card">
                    <div className="mb-4 flex items-center justify-between">
                      <h2 className="font-semibold">Extracted colors</h2>
                      <button
                        className="btn-secondary"
                        onClick={() =>
                          navigator.clipboard.writeText(
                            currentPaletteColors.map((c) => c.hex).join("\n"),
                          )
                        }
                      >
                        Copy HEX list
                      </button>
                    </div>
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                      {currentPaletteColors.map((color) => (
                        <div
                          key={color.hex}
                          className="overflow-hidden rounded-xl border border-[var(--border-subtle)]"
                        >
                          <div className="h-16" style={{ background: color.hex }} />
                          <button
                            className="flex w-full justify-between p-2 text-xs"
                            onClick={() => navigator.clipboard.writeText(color.hex)}
                          >
                            <code>{color.hex}</code>
                            <span>{(color.frequency * 100).toFixed(1)}%</span>
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              {tool === "qrcode" && currentQrPreview && (
                <div className="card">
                  <h2 className="mb-3 font-semibold">Live QR preview</h2>
                  <div className="flex flex-wrap items-center gap-3">
                    <img
                      alt="Live QR code preview"
                      src={currentQrPreview.image_data_url}
                      className="h-40 w-40 rounded-lg border border-[var(--border-subtle)] bg-white p-2"
                    />
                    <div className="space-y-2 text-sm">
                      <p>{currentQrPreview.notice || "Generated with backend contrast selection."}</p>
                      {currentQrPreview.warning && <p className="text-amber-600">{currentQrPreview.warning}</p>}
                      <p>Contrast ratio: {currentQrPreview.contrast_ratio}</p>
                      <button
                        data-testid="qr-download"
                        className="btn-primary"
                        disabled={!qrResult || qrDirty || qrStale}
                        onClick={() => qrResult && saveBlob(qrResult.image_data_url, qrResult.filename)}
                      >
                        <Download size={16} /> Download generated QR
                      </button>
                    </div>
                  </div>
                </div>
              )}
              {printMode && (
                <div className="fixed inset-0 z-50 bg-black/80 p-4">
                  <button
                    className="absolute right-5 top-5 z-10 rounded-full bg-white p-3 text-black"
                    onClick={() => setPrintMode(false)}
                  >
                    <X />
                  </button>
                  <Suspense fallback={<div className="flex h-full items-center justify-center text-white">Loading print preview…</div>}>
                    <ThreeToolInspector
                      mode="print"
                      sourceCanvas={printCanvas}
                      renderVersion={0}
                      palette={[]}
                      pixelCloud={[]}
                      isDark={dark}
                    />
                  </Suspense>
                </div>
              )}
            </section>
            <aside className="space-y-4">
              {isResults && savedJob && (
                <div className="card">
                  <h2 className="mb-3 font-semibold">Job outputs</h2>
                  <div className="space-y-2">
                    {savedJob.outputs.map((output, i) => (
                      <button
                        key={output.output_filename}
                        onClick={() => setSavedIndex(i)}
                        className={`block w-full truncate rounded-lg p-2 text-left text-sm ${i === savedIndex ? "bg-[var(--bg-subtle)] font-semibold" : ""}`}
                      >
                        {output.input_filename}
                        {savedJob.type === "metadata" && (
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
                      onClick={() => setSavedIndex((i) => Math.max(0, i - 1))}
                    >
                      <ArrowLeft size={17} />
                    </button>
                    <span className="self-center text-xs">
                      {savedJob.outputs.length ? savedIndex + 1 : 0} / {savedJob.outputs.length}
                    </span>
                    <button
                      className="icon-button"
                      onClick={() =>
                        setSavedIndex((i) => Math.min(savedJob.outputs.length - 1, i + 1))
                      }
                    >
                      <ArrowRight size={17} />
                    </button>
                  </div>
                  {savedJob.status === "succeeded" && (
                    <button
                      className="btn-secondary mt-3 w-full"
                      onClick={() =>
                        saveBlob(
                          `/download/${savedJob.id}/${savedJob.outputs[savedIndex]?.output_filename}`,
                        )
                      }
                    >
                      <Download size={16} /> Download image
                    </button>
                  )}
                </div>
              )}
              {!isResults && tool === "metadata" && (
                <div className="card space-y-3">
                  <div className="flex items-center justify-between">
                    <h2 className="font-semibold">Metadata details</h2>
                    <button
                      data-testid="metadata-reset"
                      className="text-sm text-[var(--accent-brand)]"
                      disabled={!selectedSource}
                      onClick={resetMetadata}
                    >
                      Reset
                    </button>
                  </div>
                  {selectedSource && (
                    <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                      Live preview sends this image to the renderer. Generate saves the full-resolution result.
                    </p>
                  )}
                  {selectedSource ? (
                    <>
                      <label className="field-label">
                        Photo title
                        <input
                          data-testid="metadata-title"
                          className="field"
                          value={selectedSource.metadataDraft.photoName}
                          onChange={(e) => updateDraft("photoName", e.target.value)}
                        />
                      </label>
                      <label className="field-label">
                        Location
                        <input
                          data-testid="metadata-address"
                          className="field"
                          placeholder="Address or place name"
                          value={selectedSource.metadataDraft.address}
                          onChange={(e) => updateDraft("address", e.target.value)}
                          onBlur={() => void commitAddress(selectedSource)}
                          onKeyDown={(event) => {
                            if (event.key === "Enter") {
                              event.preventDefault();
                              void commitAddress(selectedSource);
                            }
                          }}
                        />
                        <span className="mt-1 block text-xs text-[var(--fg-muted)]">
                          Leave the field or press Enter to look up coordinates.
                        </span>
                        {addressLookup?.sourceId === selectedSource.id && addressLookup.address === selectedSource.metadataDraft.address.trim() && (
                          <span
                            data-testid="metadata-location-status"
                            aria-live="polite"
                            className={`mt-1 block text-xs ${addressLookup.status === "error" ? "text-red-600" : "text-[var(--fg-secondary)]"}`}
                          >
                            {addressLookup.status === "pending"
                              ? "Looking up coordinates…"
                              : addressLookup.status === "resolved"
                                ? "Coordinates filled from this address."
                                : addressLookup.message}
                          </span>
                        )}
                      </label>
                      <div className="grid grid-cols-2 gap-2">
                        <label className="field-label">
                          Latitude
                          <input
                            data-testid="latitude"
                            className="field"
                            value={selectedSource.metadataDraft.latitude}
                            onChange={(e) => updateDraft("latitude", e.target.value)}
                            placeholder="Optional"
                          />
                        </label>
                        <label className="field-label">
                          Longitude
                          <input
                            data-testid="longitude"
                            className="field"
                            value={selectedSource.metadataDraft.longitude}
                            onChange={(e) => updateDraft("longitude", e.target.value)}
                            placeholder="Optional"
                          />
                        </label>
                      </div>
                      <fieldset className="space-y-2">
                        <legend className="field-label mb-2">Style</legend>
                        <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4">
                          {metadataStyles.map(({ value, label }) => (
                            <button
                              key={value}
                              type="button"
                              data-testid={`metadata-style-${value}`}
                              aria-pressed={selectedSource.metadataDraft.overlayStyle === value}
                              className={`rounded-lg border px-2 py-2 text-xs font-medium ${selectedSource.metadataDraft.overlayStyle === value ? "border-[var(--accent-brand)] bg-[var(--bg-subtle)] text-[var(--accent-brand)]" : "border-[var(--border-subtle)] text-[var(--fg-secondary)]"}`}
                              onClick={() => updateDraft("overlayStyle", value)}
                            >
                              {label}
                            </button>
                          ))}
                        </div>
                      </fieldset>
                      <label className="field-label">
                        Export appearance
                        <select
                          data-testid="metadata-theme"
                          className="field"
                          value={selectedSource.metadataDraft.themeTone}
                          onChange={(event) => updateDraft("themeTone", event.target.value as Draft["themeTone"])}
                        >
                          <option value="linen-light">Light</option>
                          <option value="slate-dark">Dark</option>
                        </select>
                      </label>
                      <div className="space-y-2 text-sm">
                        <label className="flex items-center gap-2">
                          <input
                            data-testid="metadata-show-gps"
                            type="checkbox"
                            checked={selectedSource.metadataDraft.showGpsCoordinates}
                            onChange={(event) => updateDraft("showGpsCoordinates", event.target.checked)}
                          />
                          Show GPS coordinates
                        </label>
                        <label className="flex items-center gap-2">
                          <input
                            data-testid="metadata-show-colors"
                            type="checkbox"
                            checked={selectedSource.metadataDraft.showColorStrip}
                            onChange={(event) => updateDraft("showColorStrip", event.target.checked)}
                          />
                          Show color strip
                        </label>
                      </div>
                      <label className="field-label">
                        Print ratio
                        <RatioSelect
                          value={selectedSource.metadataDraft.aspectRatio}
                          onChange={(value) => updateDraft("aspectRatio", value)}
                        />
                      </label>
                      <p className="text-xs text-[var(--fg-muted)]">
                        Print ratios add padding around the complete design. Default keeps {selectedSource.metadataDraft.overlayStyle === "original" ? "the original photo’s print ratio" : "this style’s natural dimensions"}.
                      </p>
                      <GenerateActions
                        busy={busy}
                        disabled={!sources.length}
                        one={() => void generateMetadata(false)}
                        all={() => void generateMetadata(true)}
                      />
                    </>
                  ) : (
                    <p className="text-sm text-[var(--fg-secondary)]">
                      Add an image to edit metadata settings.
                    </p>
                  )}
                </div>
              )}
              {!isResults && tool === "border" && (
                <div className="card space-y-4">
                  <div className="flex items-center justify-between">
                    <h2 className="font-semibold">White border</h2>
                    <button
                      className="text-sm text-[var(--accent-brand)]"
                      onClick={() => {
                        setBorderSize(10);
                        setBorderRatio("4:5");
                      }}
                    >
                      Reset
                    </button>
                  </div>
                  <label className="field-label">
                    Border size <span>{borderSize}%</span>
                    <input
                      type="range"
                      min="0"
                      max="50"
                      value={borderSize}
                      onChange={(e) => setBorderSize(Number(e.target.value))}
                    />
                  </label>
                  <label className="field-label">
                    Aspect ratio
                    <RatioSelect value={borderRatio} onChange={setBorderRatio} />
                  </label>
                  <GenerateActions
                    busy={busy}
                    disabled={!sources.length}
                    one={() => void generateBorder(false)}
                    all={() => void generateBorder(true)}
                  />
                </div>
              )}
              {!isResults && tool === "palette" && (
                <div className="card space-y-4">
                  <div className="flex items-center justify-between">
                    <h2 className="font-semibold">Palette extraction</h2>
                    <button
                      className="text-sm text-[var(--accent-brand)]"
                      onClick={() => setPaletteCount(7)}
                    >
                      Reset
                    </button>
                  </div>
                  <label className="field-label">
                    Number of colors: {paletteCount}
                    <input
                      type="range"
                      min="1"
                      max="32"
                      value={paletteCount}
                      onPointerDown={() => { palettePointerActive.current = true; }}
                      onPointerUp={() => { palettePointerActive.current = false; setPaletteDispatchRevision((revision) => revision + 1); }}
                      onPointerCancel={() => { palettePointerActive.current = false; setPaletteDispatchRevision((revision) => revision + 1); }}
                      onBlur={() => { if (palettePointerActive.current) { palettePointerActive.current = false; setPaletteDispatchRevision((revision) => revision + 1); } }}
                      onKeyUp={() => setPaletteDispatchRevision((revision) => revision + 1)}
                      onChange={(e) => setPaletteCount(Number(e.target.value))}
                    />
                  </label>
                  <button
                    data-testid="palette-generate"
                    disabled={!selectedSource || busy}
                    onClick={() => void generatePalette()}
                    className="btn-primary w-full"
                  >
                    <WandIcon busy={busy} /> Generate palette
                  </button>
                  {selectedArtifact && (
                    <button
                      className="btn-secondary w-full"
                      disabled={isStale || selectedArtifact.job.status !== "succeeded"}
                      onClick={() =>
                        saveBlob(
                          `/download/${selectedArtifact.job.id}/${selectedArtifact.job.outputs[selectedArtifact.index].output_filename}`,
                        )
                      }
                    >
                      <Download size={16} /> Download palette PNG
                    </button>
                  )}
                </div>
              )}
              {!isResults && tool === "qrcode" && (
                <div className="card space-y-3">
                  <div className="flex items-center justify-between">
                    <h2 className="font-semibold">QR code</h2>
                    <button className="text-sm text-[var(--accent-brand)]" onClick={resetQr}>
                      Reset
                    </button>
                  </div>
                  <label className="field-label">
                    Destination URL
                    <input
                      data-testid="qr-url"
                      className="field"
                      type="url"
                      placeholder="https://example.com"
                      value={qrUrl}
                      onChange={(e) => setQrUrl(e.target.value)}
                    />
                  </label>
                  {!isValidQrDraft(qrUrl) && qrUrl.trim() && (
                    <p className="text-xs text-rose-600" role="alert">Enter an absolute HTTP(S) URL with a hostname.</p>
                  )}
                  <label className="field-label">
                    Reference image
                    <select
                      data-testid="qr-reference"
                      className="field"
                      value={qrUseReference ? qrReferenceId : ""}
                      onChange={(e) => {
                        setQrReferenceId(e.target.value);
                        setQrUseReference(!!e.target.value);
                      }}
                    >
                      <option value="">No reference (automatic colors)</option>
                      {sources.map((source) => (
                        <option key={source.id} value={source.id}>
                          {source.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field-label">
                    Format
                    <select
                      data-testid="qr-format"
                      className="field"
                      value={qrFormat}
                      onChange={(e) => {
                        const value = e.target.value as "PNG" | "JPEG";
                        setQrFormat(value);
                        if (value === "JPEG") setQrTransparent(false);
                      }}
                    >
                      <option>PNG</option>
                      <option>JPEG</option>
                    </select>
                  </label>
                  {qrFormat === "PNG" && (
                    <label className="flex items-center gap-2 text-sm">
                      <input
                        data-testid="qr-transparent"
                        type="checkbox"
                        checked={qrTransparent}
                        onChange={(e) => setQrTransparent(e.target.checked)}
                      />{" "}
                      Transparent background
                    </label>
                  )}
                  <div className="grid grid-cols-2 gap-2">
                    <label className="field-label">
                      Foreground
                      <input
                        data-testid="qr-foreground"
                        type="color"
                        className="field h-10 p-1"
                        value={qrColors.foreground}
                        disabled={busy}
                        onChange={(e) => {
                          setQrColors({ ...qrColors, foreground: e.target.value });
                          setQrManualColors(true);
                          setQrDirty(true);
                        }}
                      />
                    </label>
                    <label className="field-label">
                      Background
                      <input
                        data-testid="qr-background"
                        type="color"
                        className="field h-10 p-1"
                        value={qrColors.background}
                        disabled={busy}
                        onChange={(e) => {
                          setQrColors({ ...qrColors, background: e.target.value });
                          setQrManualColors(true);
                          setQrDirty(true);
                        }}
                      />
                    </label>
                  </div>
                  <button
                    data-testid="qr-reset-colors"
                    className="btn-secondary w-full"
                    disabled={!qrManualColors}
                    onClick={() => {
                      setQrManualColors(false);
                      setQrColors(qrInitialColors);
                      setQrDirty(false);
                    }}
                  >
                    Reset to automatic colors
                  </button>
                  <button
                    data-testid="qr-generate"
                    className="btn-primary w-full"
                    disabled={busy || !isValidQrDraft(qrUrl)}
                    onClick={generateQr}
                  >
                    <WandIcon busy={qrPreviewPending} /> {qrPreviewPending ? "Preparing preview…" : "Generate QR"}
                  </button>
                  {qrPreviewPending && <p className="text-xs text-[var(--fg-muted)]">Updating the preview with the latest settings.</p>}
                  {qrPreviewError && <p className="text-xs text-rose-600" role="alert">{qrPreviewError}</p>}
                  {qrResult && (
                    qrStale && (
                      <p className="text-xs text-amber-600">
                        QR settings changed — Generate again to refresh the downloadable result.
                      </p>
                    )
                  )}
                  {qrManualColors && (
                    <button
                      data-testid="qr-apply-colors"
                      className="btn-secondary w-full"
                      disabled={busy || !isValidQrDraft(qrUrl)}
                      onClick={generateQr}
                    >
                      <Check size={16} /> Generate with these colors
                    </button>
                  )}
                </div>
              )}
              {selectedArtifact && ["metadata", "border"].includes(tool) && (
                <div className="card">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-semibold">
                      Generated result{tool === "metadata" ? ` · ${metadataStyleLabel(selectedArtifact.job.outputs[selectedArtifact.index]?.metadata_options?.overlayStyle)}` : ""}
                    </span>
                    {isStale ? (
                      <span className="text-xs text-amber-600">
                        Settings changed — Generate to update
                      </span>
                    ) : (
                      <Check size={16} />
                    )}
                  </div>
                  <button
                    data-testid="generated-download"
                    className="btn-secondary mt-3 w-full"
                    disabled={isStale || selectedArtifact.job.status !== "succeeded"}
                    onClick={() =>
                      saveBlob(
                        `/download/${selectedArtifact.job.id}/${selectedArtifact.job.outputs[selectedArtifact.index]?.output_filename}`,
                      )
                    }
                  >
                    <Download size={16} /> Download image
                  </button>
                </div>
              )}
              {isStale && (
                <div className="notice">
                  Settings changed — Generate to update. Previous preview is retained.
                </div>
              )}
            </aside>
          </div>
        </main>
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
      <footer className="mx-auto flex max-w-[1800px] items-center justify-between px-4 py-5 text-xs text-[var(--fg-muted)] md:px-8">
        <span>Image Processing Toolkit</span>
        <button className="flex items-center gap-1" onClick={() => navigateTool("home")}>
          <Home size={13} /> Home
        </button>
      </footer>
    </div>
  );
}
