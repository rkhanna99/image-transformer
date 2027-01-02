import { parseRatioDraft } from "./ratio";

export interface BorderPreviewGeometry {
  width: number;
  height: number;
  photoX: number;
  photoY: number;
  photoWidth: number;
  photoHeight: number;
}

function roundHalfToEven(numerator: number, denominator: number): number {
  const lower = Math.floor(numerator / denominator);
  const remainder = numerator - lower * denominator;
  const doubled = remainder * 2;
  if (doubled > denominator || (doubled === denominator && lower % 2 === 1)) return lower + 1;
  return lower;
}

/** Mirror create_simple_border so the browser preview uses export pixel geometry. */
export function calculateBorderPreviewGeometry(
  photoWidth: number,
  photoHeight: number,
  borderPercent: number,
  ratioSetting: string,
): BorderPreviewGeometry | null {
  if (![photoWidth, photoHeight, borderPercent].every(Number.isFinite) || photoWidth < 1 || photoHeight < 1) return null;

  let ratioWidth = photoWidth;
  let ratioHeight = photoHeight;
  const ratio = parseRatioDraft(ratioSetting);
  if (ratio.state !== "ready") return null;
  if (ratio.kind !== "default") {
    const [width, height] = ratio.value.split(":").map(Number);
    ratioWidth = width;
    ratioHeight = height;
  }

  const uniformBorder = Math.floor(Math.floor(Math.min(photoWidth, photoHeight) * borderPercent / 100) / 2);
  const framedWidth = photoWidth + uniformBorder * 2;
  const framedHeight = photoHeight + uniformBorder * 2;
  let width = framedWidth;
  let height = framedHeight;
  let paddingX = 0;
  let paddingY = 0;
  if (framedWidth * ratioHeight > framedHeight * ratioWidth) {
    height = roundHalfToEven(framedWidth * ratioHeight, ratioWidth);
    const padding = Math.max(0, height - framedHeight);
    paddingY = Math.floor(padding / 2);
  } else if (framedWidth * ratioHeight < framedHeight * ratioWidth) {
    width = roundHalfToEven(framedHeight * ratioWidth, ratioHeight);
    const padding = Math.max(0, width - framedWidth);
    paddingX = Math.floor(padding / 2);
  }

  return {
    width,
    height,
    photoX: uniformBorder + paddingX,
    photoY: uniformBorder + paddingY,
    photoWidth,
    photoHeight,
  };
}
