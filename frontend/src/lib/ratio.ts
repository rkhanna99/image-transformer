export const MAX_RATIO_TERM = 100_000;

export const RATIO_OPTIONS = [
  "Default",
  "1:1",
  "4:5",
  "3:4",
  "4:3",
  "5:4",
  "3:2",
  "2:3",
  "8:10",
  "10:8",
  "11:14",
  "14:11",
  "16:9",
  "9:16",
  "Custom",
] as const;

export const QUICK_RATIOS = ["Default", "1:1", "4:5", "3:2", "16:9"] as const;

export type ParsedRatio =
  | { state: "ready"; kind: "default"; value: "Default" }
  | { state: "ready"; kind: "preset"; value: string }
  | { state: "ready"; kind: "custom"; value: string }
  | { state: "incomplete"; message: string }
  | { state: "invalid"; message: string };

const presetValues = new Set<string>(RATIO_OPTIONS.filter((ratio) => ratio !== "Default" && ratio !== "Custom"));
const ratioMessage = `Enter a positive W:H ratio with terms from 1 to ${MAX_RATIO_TERM}.`;

export function parseRatioDraft(value: string): ParsedRatio {
  if (typeof value !== "string") return { state: "invalid", message: ratioMessage };

  const normalized = value.trim();
  if (normalized === "Default" || normalized === "DEFAULT") {
    return { state: "ready", kind: "default", value: "Default" };
  }
  if (normalized === "Custom" || normalized === "") {
    return { state: "incomplete", message: ratioMessage };
  }
  if (presetValues.has(normalized)) return { state: "ready", kind: "preset", value: normalized };

  const match = /^([1-9][0-9]*):([1-9][0-9]*)$/.exec(normalized);
  if (!match) {
    if (/^[1-9][0-9]*:$/.test(normalized) || /^[1-9][0-9]*$/.test(normalized)) {
      return { state: "incomplete", message: ratioMessage };
    }
    return { state: "invalid", message: ratioMessage };
  }

  const width = Number(match[1]);
  const height = Number(match[2]);
  if (
    !Number.isSafeInteger(width) ||
    !Number.isSafeInteger(height) ||
    width > MAX_RATIO_TERM ||
    height > MAX_RATIO_TERM
  ) {
    return { state: "invalid", message: ratioMessage };
  }
  return { state: "ready", kind: "custom", value: `${width}:${height}` };
}

export function ratioSelectValue(value: string): string {
  const parsed = parseRatioDraft(value);
  if (parsed.state !== "ready") return "Custom";
  return parsed.kind === "custom" ? "Custom" : parsed.value;
}

export function isRatioSendable(value: string): boolean {
  return parseRatioDraft(value).state === "ready";
}
