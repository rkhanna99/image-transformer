import { FileImage, FolderOpen, Home, ImagePlus, Palette, type LucideIcon } from "lucide-react";
import type { ToolId } from "../types/toolkit";

export interface ToolDefinition {
  id: ToolId;
  path: string;
  label: string;
  icon: LucideIcon;
  hint: string;
  description: string;
}

export const TOOL_IDS: ToolId[] = ["home", "metadata", "border", "palette", "qrcode"];

export const TOOL_CATALOG: Record<ToolId, ToolDefinition> = {
  home: {
    id: "home",
    path: "/",
    label: "Overview",
    icon: Home,
    hint: "",
    description: "",
  },
  metadata: {
    id: "metadata",
    path: "/metadata",
    label: "Metadata",
    icon: FileImage,
    hint: "EXIF · GPS",
    description: "Compose location and photo details onto your image.",
  },
  border: {
    id: "border",
    path: "/border",
    label: "White Border",
    icon: FolderOpen,
    hint: "1:1 · 4:5 · 16:9",
    description: "Add a white print border at your chosen ratio.",
  },
  palette: {
    id: "palette",
    path: "/palette",
    label: "Color Palette",
    icon: Palette,
    hint: "1–32 COLORS",
    description: "Extract backend-matched swatches and frequencies.",
  },
  qrcode: {
    id: "qrcode",
    path: "/qr-code",
    label: "QR Code",
    icon: ImagePlus,
    hint: "URL · COLOR",
    description: "Create a downloadable QR code from a URL.",
  },
};

export const TOOL_CARDS = TOOL_IDS.filter((id) => id !== "home").map((id) => TOOL_CATALOG[id]);

export function toolForPath(path: string): ToolId {
  return TOOL_IDS.find((id) => TOOL_CATALOG[id].path === path) || "home";
}
