import type {
  JobOutput,
  PalettePreviewResponse,
  PaletteSwatch,
  PreviewSourceResponse,
  ProcessingJob,
  QrCodeResult,
  ResolvedLocation,
} from "../types/toolkit";

const INVALID_RESPONSE_MESSAGE = "The server returned an unexpected response.";

export class ApiResponseError extends Error {
  constructor() {
    super(INVALID_RESPONSE_MESSAGE);
    this.name = "ApiResponseError";
  }
}

function invalidResponse(): never {
  throw new ApiResponseError();
}

function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return invalidResponse();
  return value as Record<string, unknown>;
}

function nonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function finiteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function positiveInteger(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) > 0;
}

function relativeUrl(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.startsWith("/") &&
    !value.startsWith("//") &&
    !/[\\\u0000-\u001f]/.test(value)
  );
}

function safeFilename(value: unknown): value is string {
  return (
    nonEmptyString(value) &&
    value !== "." &&
    value !== ".." &&
    !/[\\/\u0000-\u001f]/.test(value)
  );
}

function readSwatch(value: unknown): PaletteSwatch {
  const swatch = record(value);
  if (
    typeof swatch.hex !== "string" ||
    !/^#[0-9a-f]{6}$/i.test(swatch.hex) ||
    !finiteNumber(swatch.frequency) ||
    swatch.frequency <= 0 ||
    swatch.frequency > 1
  ) {
    return invalidResponse();
  }
  return { hex: swatch.hex, frequency: swatch.frequency };
}

export function readPreviewSourceResponse(value: unknown): PreviewSourceResponse {
  const response = record(value);
  if (!nonEmptyString(response.source_id) || !positiveInteger(response.width) || !positiveInteger(response.height)) {
    return invalidResponse();
  }
  return {
    source_id: response.source_id,
    width: response.width,
    height: response.height,
  };
}

export function readResolvedLocationResponse(value: unknown): ResolvedLocation {
  const response = record(value);
  if (
    !finiteNumber(response.latitude) ||
    response.latitude < -90 ||
    response.latitude > 90 ||
    !finiteNumber(response.longitude) ||
    response.longitude < -180 ||
    response.longitude > 180
  ) {
    return invalidResponse();
  }
  return { latitude: response.latitude, longitude: response.longitude };
}

export function readPalettePreviewResponse(
  value: unknown,
  expected?: { sourceId: string; count: number },
): PalettePreviewResponse {
  const response = record(value);
  if (
    !nonEmptyString(response.source_id) ||
    !Number.isSafeInteger(response.count) ||
    (response.count as number) < 1 ||
    (response.count as number) > 32 ||
    !Array.isArray(response.palette) ||
    response.palette.length < 1 ||
    response.palette.length > (response.count as number)
  ) {
    return invalidResponse();
  }
  if (expected && (response.source_id !== expected.sourceId || response.count !== expected.count)) {
    return invalidResponse();
  }
  return {
    source_id: response.source_id,
    count: response.count as number,
    palette: response.palette.map(readSwatch),
  };
}

const METADATA_STYLES = new Set(["original", "card", "overlay", "film"]);
const METADATA_TONES = new Set(["linen-light", "slate-dark"]);

function readJobOutput(value: unknown): JobOutput {
  const output = record(value);
  if (!safeFilename(output.output_filename)) return invalidResponse();

  const result: JobOutput = { output_filename: output.output_filename };
  for (const key of ["input_filename", "preview_filename"] as const) {
    const filename = output[key];
    if (filename === undefined || filename === null) continue;
    if (!safeFilename(filename)) return invalidResponse();
    result[key] = filename;
  }

  if (Object.prototype.hasOwnProperty.call(output, "client_image_id")) {
    if (output.client_image_id !== null && typeof output.client_image_id !== "string") return invalidResponse();
    result.client_image_id = output.client_image_id as string | null;
  }
  if (Object.prototype.hasOwnProperty.call(output, "photo_title")) {
    if (output.photo_title !== null && typeof output.photo_title !== "string") return invalidResponse();
    result.photo_title = output.photo_title as string | null;
  }
  if (output.metadata_options !== undefined && output.metadata_options !== null) {
    const options = record(output.metadata_options);
    const normalized: NonNullable<JobOutput["metadata_options"]> = {};
    if (options.overlayStyle !== undefined) {
      if (typeof options.overlayStyle !== "string" || !METADATA_STYLES.has(options.overlayStyle)) return invalidResponse();
      normalized.overlayStyle = options.overlayStyle as NonNullable<JobOutput["metadata_options"]>["overlayStyle"];
    }
    if (options.themeTone !== undefined) {
      if (typeof options.themeTone !== "string" || !METADATA_TONES.has(options.themeTone)) return invalidResponse();
      normalized.themeTone = options.themeTone as NonNullable<JobOutput["metadata_options"]>["themeTone"];
    }
    for (const key of ["showGpsCoordinates", "showColorStrip"] as const) {
      if (options[key] !== undefined) {
        if (typeof options[key] !== "boolean") return invalidResponse();
        normalized[key] = options[key];
      }
    }
    if (Object.keys(normalized).length > 0) result.metadata_options = normalized;
  }
  return result;
}

function readRelativeUrls(value: unknown): string[] {
  if (!Array.isArray(value) || !value.every(relativeUrl)) return invalidResponse();
  return value;
}

function readFilenames(value: unknown): string[] {
  if (!Array.isArray(value) || !value.every(safeFilename)) return invalidResponse();
  return value;
}

export function readProcessingJob(value: unknown): ProcessingJob {
  const response = record(value);
  if (
    !nonEmptyString(response.id) ||
    (response.type !== "metadata" && response.type !== "border" && response.type !== "palette") ||
    !nonEmptyString(response.source) ||
    (response.status !== "queued" && response.status !== "running" && response.status !== "succeeded" && response.status !== "failed") ||
    !positiveInteger(response.total_items) ||
    !nonEmptyString(response.created_at) ||
    !nonEmptyString(response.updated_at) ||
    !relativeUrl(response.results_page_url) ||
    !relativeUrl(response.status_url)
  ) {
    return invalidResponse();
  }

  const status = response.status;
  const outputs = response.outputs === undefined || response.outputs === null
    ? []
    : Array.isArray(response.outputs)
      ? response.outputs.map(readJobOutput)
      : invalidResponse();
  const totalItems = response.total_items as number;
  if (
    ((status === "queued" || status === "running") && outputs.length !== 0) ||
    (status === "succeeded" && (outputs.length === 0 || outputs.length !== totalItems)) ||
    (status === "failed" && outputs.length > totalItems)
  ) {
    return invalidResponse();
  }

  const previewUrls = readRelativeUrls(response.preview_urls);
  const imageUrls = readRelativeUrls(response.image_urls);
  const downloadFilenames = readFilenames(response.download_filenames);
  if (
    previewUrls.length !== outputs.length ||
    imageUrls.length !== outputs.length ||
    downloadFilenames.length !== outputs.length ||
    downloadFilenames.some((filename, index) => filename !== outputs[index].output_filename)
  ) {
    return invalidResponse();
  }

  const result: ProcessingJob = {
    id: response.id,
    type: response.type,
    source: response.source,
    status,
    total_items: totalItems,
    created_at: response.created_at,
    updated_at: response.updated_at,
    outputs,
    error: response.error === undefined || response.error === null
      ? null
      : typeof response.error === "string"
        ? response.error
        : invalidResponse(),
    preview_urls: previewUrls,
    image_urls: imageUrls,
    download_filenames: downloadFilenames,
    results_page_url: response.results_page_url,
    status_url: response.status_url,
  };

  if (response.palette !== undefined && response.palette !== null) {
    if (!Array.isArray(response.palette) || response.palette.length > 32) return invalidResponse();
    result.palette = response.palette.map(readSwatch);
  }
  return result;
}

function nullableText(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isBase64(value: string): boolean {
  if (value.length === 0 || value.length % 4 !== 0) return false;
  const padding = value.endsWith("==") ? 2 : value.endsWith("=") ? 1 : 0;
  const contentLength = value.length - padding;
  if ((padding === 2 && contentLength % 4 !== 2) || (padding === 1 && contentLength % 4 !== 3)) return false;
  for (let index = 0; index < contentLength; index++) {
    const code = value.charCodeAt(index);
    const base64Character =
      (code >= 65 && code <= 90) ||
      (code >= 97 && code <= 122) ||
      (code >= 48 && code <= 57) ||
      code === 43 ||
      code === 47;
    if (!base64Character) return false;
  }
  for (let index = contentLength; index < value.length; index++) {
    if (value.charCodeAt(index) !== 61) return false;
  }
  return true;
}

export function readQrCodeResult(value: unknown): QrCodeResult {
  const response = record(value);
  if (response.mime_type !== "image/png" && response.mime_type !== "image/jpeg") return invalidResponse();
  if (
    typeof response.image_data_url !== "string" ||
    !response.image_data_url.startsWith(`data:${response.mime_type};base64,`)
  ) {
    return invalidResponse();
  }
  const base64 = response.image_data_url.slice(`data:${response.mime_type};base64,`.length);
  if (!isBase64(base64)) return invalidResponse();
  if (
    !safeFilename(response.filename) ||
    (response.mime_type === "image/png" && !response.filename.toLowerCase().endsWith(".png")) ||
    (response.mime_type === "image/jpeg" && !/\.jpe?g$/i.test(response.filename)) ||
    !positiveInteger(response.width) ||
    !positiveInteger(response.height) ||
    !nonEmptyString(response.url) ||
    typeof response.foreground !== "string" ||
    !/^#[0-9a-f]{6}$/i.test(response.foreground) ||
    typeof response.background !== "string" ||
    !/^#[0-9a-f]{6}$/i.test(response.background) ||
    !Array.isArray(response.palette) ||
    !response.palette.every(color => typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color)) ||
    (response.color_source !== "default" && response.color_source !== "manual" && response.color_source !== "palette" && response.color_source !== "fallback") ||
    !nullableText(response.notice) ||
    typeof response.transparent_background !== "boolean" ||
    (response.contrast_ratio !== null && (!finiteNumber(response.contrast_ratio) || response.contrast_ratio < 1)) ||
    !nullableText(response.warning)
  ) {
    return invalidResponse();
  }
  return {
    image_data_url: response.image_data_url,
    mime_type: response.mime_type,
    filename: response.filename,
    width: response.width,
    height: response.height,
    url: response.url,
    foreground: response.foreground,
    background: response.background,
    palette: response.palette,
    color_source: response.color_source,
    notice: response.notice,
    transparent_background: response.transparent_background,
    contrast_ratio: response.contrast_ratio,
    warning: response.warning,
  };
}
