import type { MetadataStyle } from "../../types/toolkit";

export const METADATA_STYLES: { value: MetadataStyle; label: string }[] = [
  { value: "original", label: "Original" },
  { value: "card", label: "Card" },
  { value: "overlay", label: "Overlay" },
  { value: "film", label: "Film" },
];

export function metadataStyleLabel(style: MetadataStyle = "original") {
  return METADATA_STYLES.find((item) => item.value === style)?.label || "Original";
}
