import { useCallback, useEffect, useRef, useState } from "react";
import { registerPreviewSource, releasePreviewSource, resolveAddress } from "../lib/toolkitApi";
import type { AddressLookupState } from "../features/metadata/types";
import type { MetadataDraft, ToolId, WorkspaceImage } from "../types/toolkit";
import { WorkspaceSourceRemovedError } from "./stagedSources";

const createId = () => crypto.randomUUID();

export function defaultMetadataDraft(filename: string): MetadataDraft {
  return {
    address: "",
    latitude: "",
    longitude: "",
    photoName: filename.replace(/\.[^.]+$/, ""),
    aspectRatio: "Default",
    overlayStyle: "original",
    themeTone: "linen-light",
    showGpsCoordinates: true,
    showColorStrip: true,
  };
}

interface UseWorkspaceSourcesOptions {
  navigateRef: { current: (tool: ToolId) => void };
}

export function useWorkspaceSources({ navigateRef }: UseWorkspaceSourcesOptions) {
  const [sources, setSources] = useState<WorkspaceImage[]>([]);
  const sourcesRef = useRef<WorkspaceImage[]>([]);
  sourcesRef.current = sources;
  const [selected, setSelected] = useState("");
  const mountedRef = useRef(false);
  const [addressLookup, setAddressLookup] = useState<AddressLookupState | null>(null);
  const addressLookupRevisions = useRef(new Map<string, number>());
  const resolvedAddressBySource = useRef(new Map<string, string>());
  const addressLookupPromises = useRef(
    new Map<
      string,
      {
        address: string;
        promise: Promise<{ latitude: number; longitude: number } | null>;
      }
    >(),
  );
  const previewSourceRegistrations = useRef(new Map<string, Promise<string | null>>());
  const previewSourceRegistrationChain = useRef<Promise<void>>(Promise.resolve());
  const previewSourceUseCounts = useRef(new Map<string, number>());

  const ingest = useCallback((files: FileList | File[], targetTool?: ToolId) => {
    const items = Array.from(files).filter((file) => file.size > 0);
    if (!items.length) return;
    const created: WorkspaceImage[] = items.map((file) => ({
      id: createId(),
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
    setSources((previous) => [...previous, ...created]);
    setSelected((previous) => previous || created[0]?.id || "");
    if (targetTool) navigateRef.current(targetTool);
  }, []);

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
      sourcesRef.current.forEach((source) => URL.revokeObjectURL(source.previewUrl));
    };
  }, []);

  const removeSource = useCallback((id: string) => {
    addressLookupRevisions.current.set(id, (addressLookupRevisions.current.get(id) || 0) + 1);
    addressLookupPromises.current.delete(id);
    resolvedAddressBySource.current.delete(id);
    setAddressLookup((current) => (current?.sourceId === id ? null : current));
    const removed = sourcesRef.current.find((item) => item.id === id);
    if (removed?.previewSourceId && !previewSourceUseCounts.current.has(removed.previewSourceId)) {
      void releasePreviewSource(removed.previewSourceId).catch(() => {});
    }
    sourcesRef.current = sourcesRef.current.filter((item) => item.id !== id);
    setSources((previous) => {
      const source = previous.find((item) => item.id === id);
      if (source) URL.revokeObjectURL(source.previewUrl);
      return previous.filter((item) => item.id !== id);
    });
    setSelected((previous) =>
      previous === id ? sourcesRef.current.find((item) => item.id !== id)?.id || "" : previous,
    );
  }, []);

  const updateDraft = useCallback(
    <K extends keyof MetadataDraft>(field: K, value: MetadataDraft[K]) => {
      const source = sourcesRef.current.find((item) => item.id === selected);
      if (!source) return;
      const sourceId = source.id;
      let clearResolvedCoordinates = false;
      if (field === "address" || field === "latitude" || field === "longitude") {
        addressLookupRevisions.current.set(
          sourceId,
          (addressLookupRevisions.current.get(sourceId) || 0) + 1,
        );
        addressLookupPromises.current.delete(sourceId);
        setAddressLookup((current) => (current?.sourceId === sourceId ? null : current));
        if (field === "address") {
          const resolvedAddress = resolvedAddressBySource.current.get(sourceId);
          clearResolvedCoordinates = !!resolvedAddress && String(value).trim() !== resolvedAddress;
          if (clearResolvedCoordinates) resolvedAddressBySource.current.delete(sourceId);
        } else {
          resolvedAddressBySource.current.delete(sourceId);
        }
      }
      setSources((previous) =>
        previous.map((item) =>
          item.id === sourceId
            ? {
                ...item,
                metadataDraft: {
                  ...item.metadataDraft,
                  [field]: value,
                  ...(clearResolvedCoordinates ? { latitude: "", longitude: "" } : {}),
                },
              }
            : item,
        ),
      );
    },
    [selected],
  );

  const resetDraft = useCallback((source: WorkspaceImage) => {
    addressLookupRevisions.current.set(
      source.id,
      (addressLookupRevisions.current.get(source.id) || 0) + 1,
    );
    addressLookupPromises.current.delete(source.id);
    resolvedAddressBySource.current.delete(source.id);
    setAddressLookup((current) => (current?.sourceId === source.id ? null : current));
    setSources((previous) =>
      previous.map((item) =>
        item.id === source.id ? { ...item, metadataDraft: defaultMetadataDraft(item.name) } : item,
      ),
    );
  }, []);

  const commitAddress = useCallback(
    (source: WorkspaceImage): Promise<{ latitude: number; longitude: number } | null> => {
      const address = source.metadataDraft.address.trim();
      if (
        !address ||
        (source.metadataDraft.latitude.trim() && source.metadataDraft.longitude.trim())
      ) {
        setAddressLookup((current) => (current?.sourceId === source.id ? null : current));
        return Promise.resolve(null);
      }
      const pending = addressLookupPromises.current.get(source.id);
      if (pending?.address === address) return pending.promise;
      const revision = (addressLookupRevisions.current.get(source.id) || 0) + 1;
      addressLookupRevisions.current.set(source.id, revision);
      setAddressLookup({ sourceId: source.id, address, status: "pending" });
      let promise: Promise<{ latitude: number; longitude: number } | null>;
      promise = resolveAddress(address)
        .then((coordinates) => {
          const latest = sourcesRef.current.find((item) => item.id === source.id);
          if (
            addressLookupRevisions.current.get(source.id) !== revision ||
            !latest ||
            latest.metadataDraft.address.trim() !== address
          )
            return null;
          setSources((previous) =>
            previous.map((item) =>
              item.id === source.id
                ? {
                    ...item,
                    metadataDraft: {
                      ...item.metadataDraft,
                      latitude: String(coordinates.latitude),
                      longitude: String(coordinates.longitude),
                    },
                  }
                : item,
            ),
          );
          resolvedAddressBySource.current.set(source.id, address);
          setAddressLookup({ sourceId: source.id, address, status: "resolved" });
          return coordinates;
        })
        .catch((error: unknown) => {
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
        })
        .finally(() => {
          if (addressLookupPromises.current.get(source.id)?.promise === promise)
            addressLookupPromises.current.delete(source.id);
        });
      addressLookupPromises.current.set(source.id, { address, promise });
      return promise;
    },
    [],
  );

  const ensurePreviewSource = useCallback(
    async (candidate: WorkspaceImage, force = false): Promise<string | null> => {
      const inFlight = previewSourceRegistrations.current.get(candidate.id);
      if (inFlight) return inFlight;
      const currentSource = sourcesRef.current.find((item) => item.id === candidate.id);
      if (!force && currentSource?.previewSourceId) return currentSource.previewSourceId;
      if (!currentSource) throw new WorkspaceSourceRemovedError();
      const registration = previewSourceRegistrationChain.current
        .then(async () => {
          const latest = sourcesRef.current.find((item) => item.id === candidate.id);
          if (!latest) throw new WorkspaceSourceRemovedError();
          if (!force && latest.previewSourceId) return latest.previewSourceId;

          const result = await registerPreviewSource(latest.file).catch((error: unknown) => {
            if (!mountedRef.current || !sourcesRef.current.some((item) => item.id === candidate.id))
              throw new WorkspaceSourceRemovedError();
            throw error;
          });
          if (!mountedRef.current || !sourcesRef.current.some((item) => item.id === candidate.id)) {
            void releasePreviewSource(result.source_id).catch(() => {});
            throw new WorkspaceSourceRemovedError();
          }
          const updateSource = (items: WorkspaceImage[]) =>
            items.map((item) =>
              item.id === candidate.id
                ? {
                    ...item,
                    previewSourceId: result.source_id,
                    width: result.width,
                    height: result.height,
                  }
                : item,
            );
          sourcesRef.current = updateSource(sourcesRef.current);
          setSources(updateSource);
          return result.source_id;
        });
      const trackedRegistration = registration.finally(() =>
        previewSourceRegistrations.current.delete(candidate.id),
      );
      previewSourceRegistrations.current.set(candidate.id, trackedRegistration);
      previewSourceRegistrationChain.current = trackedRegistration.then(
        () => undefined,
        () => undefined,
      );
      return trackedRegistration;
    },
    [],
  );

  const retainPreviewSource = useCallback((sourceId: string) => {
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
  }, []);

  return {
    sources,
    setSources,
    sourcesRef,
    selected,
    setSelected,
    selectedSource: sources.find((item) => item.id === selected) || null,
    mountedRef,
    addressLookup,
    setAddressLookup,
    addressLookupRevisions,
    addressLookupPromises,
    resolvedAddressBySource,
    previewSourceUseCounts,
    ingest,
    removeSource,
    updateDraft,
    resetDraft,
    commitAddress,
    ensurePreviewSource,
    retainPreviewSource,
  };
}
