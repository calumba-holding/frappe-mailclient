import { createTauriPlatformBridge, isTauriRuntime } from "@/platform/tauri";
import type { PlatformBridge } from "@/platform/types";
import { createWebPlatformBridge } from "@/platform/web";

let activePlatform: PlatformBridge | null = null;

export function getPlatform(): PlatformBridge {
  if (!activePlatform) {
    activePlatform = isTauriRuntime() ? createTauriPlatformBridge() : createWebPlatformBridge();
  }
  return activePlatform;
}

export function isDesktopPlatform(): boolean {
  return getPlatform().kind === "desktop";
}

export { normalizeServerUrl, parseMailtoUri, type DesktopMenuAction } from "@/platform/types";
