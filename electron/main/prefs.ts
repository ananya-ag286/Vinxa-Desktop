// Non-sensitive app preferences owned by Electron main (overlay placement and style).
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { OverlayPrefs } from "../shared/contract";

export interface Bounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface PrefsFile {
  overlay: OverlayPrefs;
  overlayBounds: Bounds | null;
}

const DEFAULTS: PrefsFile = { overlay: { fontSize: 18, opacity: 0.94 }, overlayBounds: null };

export class Prefs {
  private data: PrefsFile;
  private timer: NodeJS.Timeout | null = null;

  constructor(private file: string) {
    try {
      const raw = JSON.parse(readFileSync(file, "utf8")) as Partial<PrefsFile>;
      this.data = { ...DEFAULTS, ...raw, overlay: sanitizeOverlay({ ...DEFAULTS.overlay, ...(raw.overlay ?? {}) }) };
    } catch {
      this.data = structuredClone(DEFAULTS);
    }
  }

  static in(userData: string) {
    return new Prefs(join(userData, "preferences.json"));
  }

  get overlay(): OverlayPrefs {
    return { ...this.data.overlay };
  }

  setOverlay(patch: Partial<OverlayPrefs>): OverlayPrefs {
    this.data.overlay = sanitizeOverlay({ ...this.data.overlay, ...patch });
    this.save();
    return this.overlay;
  }

  get overlayBounds(): Bounds | null {
    return this.data.overlayBounds;
  }

  set overlayBounds(b: Bounds | null) {
    this.data.overlayBounds = b;
    this.save();
  }

  private save() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      try {
        writeFileSync(this.file, JSON.stringify(this.data, null, 2));
      } catch {
        /* non-critical */
      }
    }, 400);
  }
}

export function sanitizeOverlay(p: OverlayPrefs): OverlayPrefs {
  const fontSize = Number.isFinite(p.fontSize) ? Math.round(Math.min(28, Math.max(14, p.fontSize))) : 18;
  const opacity = Number.isFinite(p.opacity) ? Math.min(1, Math.max(0.6, p.opacity)) : 0.94;
  return { fontSize, opacity: Math.round(opacity * 100) / 100 };
}
