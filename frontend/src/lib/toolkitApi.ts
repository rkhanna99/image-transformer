import {
  ApiResponseError,
  readPalettePreviewResponse,
  readPreviewSourceResponse,
  readProcessingJob,
  readQrCodeResult,
  readResolvedLocationResponse,
} from './apiResponses';
import type { BorderSubmission, MetadataBatchSubmission, MetadataSubmission, PalettePreviewResponse, PreviewSourceResponse, ProcessingJob, QrCodeResult, ResolvedLocation } from '../types/toolkit';

class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiRequestError';
  }
}

export function isApiRequestError(error: unknown): error is ApiRequestError {
  return error instanceof ApiRequestError;
}

const PREVIEW_REQUEST_DEADLINE_MS = 30_000;
const REGISTRATION_DEADLINE_MS = 60_000;

function timeoutError(): Error {
  const error = new Error('Preview request timed out.');
  error.name = 'TimeoutError';
  return error;
}

function consumerAbortError(signal: AbortSignal): Error {
  if (signal.reason instanceof Error) return signal.reason;
  const error = new Error('Preview request was aborted.');
  error.name = 'AbortError';
  return error;
}

/**
 * Bound the full request, including response decoding. Fetch's signal alone
 * cannot bound custom transports or a response body that stops streaming.
 */
function withDeadline<T>(
  signal: AbortSignal | undefined,
  deadlineMs: number,
  request: (requestSignal: AbortSignal) => Promise<T>,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const controller = new AbortController();
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const finish = (error: Error | null, value?: T) => {
      if (settled) return;
      settled = true;
      if (timer !== null) clearTimeout(timer);
      signal?.removeEventListener('abort', onConsumerAbort);
      if (error) reject(error);
      else resolve(value as T);
    };
    const onConsumerAbort = () => {
      const error = signal ? consumerAbortError(signal) : new Error('Preview request was aborted.');
      controller.abort(error);
      finish(error);
    };

    if (signal?.aborted) {
      onConsumerAbort();
      return;
    }
    signal?.addEventListener('abort', onConsumerAbort, { once: true });
    timer = setTimeout(() => {
      const error = timeoutError();
      controller.abort(error);
      finish(error);
    }, deadlineMs);

    Promise.resolve()
      .then(() => request(controller.signal))
      .then(
        value => finish(null, value),
        error => finish(error instanceof Error ? error : new Error('Preview request failed.')),
      );
  });
}

async function requestError(response: Response, signal?: AbortSignal | null): Promise<ApiRequestError> {
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    if (signal?.aborted) throw consumerAbortError(signal);
  }
  const message = data && typeof data === 'object' && 'error' in data && typeof data.error === 'string' && data.error
    ? data.error
    : `Request failed (${response.status})`;
  return new ApiRequestError(message, response.status);
}

async function requireSuccessfulResponse(response: Response, signal?: AbortSignal | null): Promise<void> {
  if (!response.ok) throw await requestError(response, signal);
}

async function requestJson<T>(
  path: string,
  read: (value: unknown) => T,
  init?: RequestInit,
  deadline?: { signal?: AbortSignal; timeoutMs: number },
): Promise<T> {
  const execute = async (requestInit?: RequestInit): Promise<T> => {
    const response = await fetch(path, requestInit);
    await requireSuccessfulResponse(response, requestInit?.signal);
    let data: unknown;
    try {
      data = await response.json();
    } catch {
      if (requestInit?.signal?.aborted) throw consumerAbortError(requestInit.signal);
      throw new ApiResponseError();
    }
    return read(data);
  };

  if (!deadline) return execute(init);
  return withDeadline(deadline.signal, deadline.timeoutMs, requestSignal =>
    execute({ ...init, signal: requestSignal }),
  );
}

async function requestBlobWithDeadline(
  path: string,
  init: RequestInit | undefined,
  signal: AbortSignal | undefined,
): Promise<Blob> {
  return withDeadline(signal, PREVIEW_REQUEST_DEADLINE_MS, async requestSignal => {
    const response = await fetch(path, { ...init, signal: requestSignal });
    await requireSuccessfulResponse(response, requestSignal);
    const contentType = response.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase();
    if (contentType !== 'image/jpeg') throw new ApiResponseError();
    const blob = await response.blob();
    if (blob.size === 0) throw new ApiResponseError();
    return blob;
  });
}

export function registerPreviewSource(file: File, signal?: AbortSignal): Promise<PreviewSourceResponse> {
  const form = new FormData();
  form.append('image', file);
  return requestJson(
    '/api/preview-sources',
    readPreviewSourceResponse,
    { method: 'POST', body: form },
    { signal, timeoutMs: REGISTRATION_DEADLINE_MS },
  );
}

export async function releasePreviewSource(sourceId: string): Promise<void> {
  const response = await fetch(`/api/preview-sources/${encodeURIComponent(sourceId)}`, { method: 'DELETE' });
  if (!response.ok && response.status !== 404) throw new Error(`Request failed (${response.status})`);
}

export function requestMetadataPreview(
  sourceId: string,
  revision: number,
  settings: MetadataSubmission,
  signal?: AbortSignal,
): Promise<Blob> {
  return requestBlobWithDeadline('/api/previews/metadata', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_id: sourceId, revision, settings }),
  }, signal);
}

export function resolveAddress(address: string): Promise<ResolvedLocation> {
  return requestJson('/api/location/resolve', readResolvedLocationResponse, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ address }),
  });
}

export function requestPalettePreview(sourceId: string, count: number, signal?: AbortSignal): Promise<PalettePreviewResponse> {
  return requestJson('/api/previews/palette', value => readPalettePreviewResponse(value, { sourceId, count }), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_id: sourceId, count }),
  }, { signal, timeoutMs: PREVIEW_REQUEST_DEADLINE_MS });
}

export function submitMetadataImage(file: File | null, payload: MetadataSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  if (file) form.append('image', file);
  form.append('payload', JSON.stringify(payload));
  return requestJson('/process-image', readProcessingJob, { method: 'POST', body: form });
}

export function submitMetadataBatch(files: File[], payload: MetadataBatchSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  files.forEach((file) => form.append('images', file));
  form.append('payload', JSON.stringify(payload));
  return requestJson('/process-images', readProcessingJob, { method: 'POST', body: form });
}

export function submitBorderBatch(files: File[], payload: BorderSubmission): Promise<ProcessingJob> {
  const form = new FormData();
  files.forEach((file) => form.append('images', file));
  form.append('payload', JSON.stringify(payload));
  return requestJson('/white-border', readProcessingJob, { method: 'POST', body: form });
}

export function submitPalette(file: File | null, colorCount: number, clientImageId: string, sourceId?: string): Promise<ProcessingJob> {
  const form = new FormData();
  if (file) form.append('image', file);
  if (sourceId) form.append('source_id', sourceId);
  form.append('num_colors', String(colorCount));
  form.append('clientImageId', clientImageId);
  return requestJson('/api/palette', readProcessingJob, { method: 'POST', body: form });
}

export function requestQrCode(form: FormData, signal?: AbortSignal): Promise<QrCodeResult> {
  return requestJson('/api/qr-code', readQrCodeResult, {
    method: 'POST',
    body: form,
  }, { signal, timeoutMs: PREVIEW_REQUEST_DEADLINE_MS });
}

export function getJob(jobId: string): Promise<ProcessingJob> {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}`, readProcessingJob);
}

export function refreshJob(statusUrl: string, signal?: AbortSignal): Promise<ProcessingJob> {
  return requestJson(statusUrl, readProcessingJob, { signal });
}
