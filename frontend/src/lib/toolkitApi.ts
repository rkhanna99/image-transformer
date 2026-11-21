import type { BorderSubmission, MetadataBatchSubmission, MetadataSubmission, PalettePreviewResponse, PreviewSourceResponse, ProcessingJob, QrCodeResult, ResolvedLocation } from '../types/toolkit';

class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiRequestError';
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const data: unknown = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = data && typeof data === 'object' && 'error' in data && typeof data.error === 'string'
      ? data.error
      : `Request failed (${response.status})`;
    throw new ApiRequestError(message, response.status);
  }
  return data as T;
}

async function requestBlob(path: string, init?: RequestInit): Promise<Blob> {
  const response = await fetch(path, init);
  if (!response.ok) {
    const data: unknown = await response.json().catch(() => ({}));
    const message = data && typeof data === 'object' && 'error' in data && typeof data.error === 'string'
      ? data.error
      : `Request failed (${response.status})`;
    throw new ApiRequestError(message, response.status);
  }
  return response.blob();
}

export function registerPreviewSource(file: File): Promise<PreviewSourceResponse> {
  const form = new FormData();
  form.append('image', file);
  return requestJson('/api/preview-sources', { method: 'POST', body: form });
}

export async function releasePreviewSource(sourceId: string): Promise<void> {
  const response = await fetch(`/api/preview-sources/${encodeURIComponent(sourceId)}`, { method: 'DELETE' });
  if (!response.ok && response.status !== 404) throw new Error(`Request failed (${response.status})`);
}

export function requestMetadataPreview(
  sourceId: string,
  revision: number,
  settings: MetadataSubmission,
): Promise<Blob> {
  return requestBlob('/api/previews/metadata', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_id: sourceId, revision, settings }),
  });
}

export function resolveAddress(address: string): Promise<ResolvedLocation> {
  return requestJson('/api/location/resolve', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ address }),
  });
}

export function requestPalettePreview(sourceId: string, count: number): Promise<PalettePreviewResponse> {
  return requestJson('/api/previews/palette', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_id: sourceId, count }),
  });
}

function multipartFile(file: File, field: string, payload: unknown): FormData {
  const form = new FormData();
  form.append(field, file);
  form.append('payload', JSON.stringify(payload));
  return form;
}

export function submitMetadataImage(file: File | null, payload: MetadataSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  if (file) form.append('image', file);
  form.append('payload', JSON.stringify(payload));
  return requestJson('/process-image', { method: 'POST', body: form });
}

export function submitMetadataBatch(files: File[], payload: MetadataBatchSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  files.forEach((file) => form.append('images', file));
  form.append('payload', JSON.stringify(payload));
  return requestJson('/process-images', { method: 'POST', body: form });
}

export function submitBorderBatch(files: File[], payload: BorderSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  files.forEach((file) => form.append('images', file));
  form.append('payload', JSON.stringify(payload));
  return requestJson('/white-border', { method: 'POST', body: form });
}

export function submitPalette(file: File | null, colorCount: number, clientImageId: string, sourceId?: string): Promise<ProcessingJob> {
  const form = new FormData();
  if (file) form.append('image', file);
  if (sourceId) form.append('source_id', sourceId);
  form.append('num_colors', String(colorCount));
  form.append('clientImageId', clientImageId);
  return requestJson('/api/palette', { method: 'POST', body: form });
}

export function requestQrCode(form: FormData): Promise<QrCodeResult> {
  return requestJson('/api/qr-code', { method: 'POST', body: form });
}

export function getJob(jobId: string): Promise<ProcessingJob> {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}`);
}

export function refreshJob(statusUrl: string, signal?: AbortSignal): Promise<ProcessingJob> {
  return requestJson(statusUrl, { signal });
}
