// Generates the app and tray icons as PNGs (no external tools). Run: npm run icons
// Design: rounded square in the brand accent with a three-bar "voice" glyph.
import { mkdirSync, writeFileSync } from "node:fs";
import { crc32, deflateSync } from "node:zlib";

const ACCENT = [47, 84, 235];
const INK = [39, 39, 42];
const RED = [220, 38, 38];
const AMBER = [217, 119, 6];

function png(size, pixel) {
  const SS = 4; // supersampling for anti-aliasing
  const raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    for (let x = 0; x < size; x++) {
      let r = 0, g = 0, b = 0, a = 0;
      for (let sy = 0; sy < SS; sy++) {
        for (let sx = 0; sx < SS; sx++) {
          const c = pixel((x + (sx + 0.5) / SS) / size, (y + (sy + 0.5) / SS) / size);
          if (c) {
            const ca = c[3] ?? 1;
            r += c[0] * ca; g += c[1] * ca; b += c[2] * ca; a += ca;
          }
        }
      }
      const o = y * (size * 4 + 1) + 1 + x * 4;
      const n = SS * SS;
      raw[o] = a ? Math.round(r / a) : 0;
      raw[o + 1] = a ? Math.round(g / a) : 0;
      raw[o + 2] = a ? Math.round(b / a) : 0;
      raw[o + 3] = Math.round((a / n) * 255);
    }
  }
  const chunk = (type, data) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type), data]);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(td) >>> 0);
    return Buffer.concat([len, td, crc]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; ihdr[9] = 6; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const roundedRect = (x, y, x0, y0, x1, y1, r) => {
  const cx = Math.min(Math.max(x, x0 + r), x1 - r);
  const cy = Math.min(Math.max(y, y0 + r), y1 - r);
  return (x - cx) ** 2 + (y - cy) ** 2 <= r * r && x >= x0 && x <= x1 && y >= y0 && y <= y1;
};

// Three vertical rounded bars, centered, heights 0.34 / 0.56 / 0.40 of the box.
function bars(x, y, cx, cy, scale) {
  const w = 0.085 * scale;
  const gap = 0.07 * scale;
  const heights = [0.34, 0.56, 0.4].map((h) => h * scale);
  for (let i = 0; i < 3; i++) {
    const bx = cx + (i - 1) * (w + gap);
    const h = heights[i];
    if (roundedRect(x, y, bx - w / 2, cy - h / 2, bx + w / 2, cy + h / 2, w / 2)) return true;
  }
  return false;
}

const appIcon = (x, y) => {
  if (!roundedRect(x, y, 0.04, 0.04, 0.96, 0.96, 0.22)) return null;
  return bars(x, y, 0.5, 0.5, 1) ? [255, 255, 255] : ACCENT;
};

const trayIcon = (dot) => (x, y) => {
  if (dot && (x - 0.78) ** 2 + (y - 0.24) ** 2 <= 0.2 ** 2) return dot;
  if (dot && (x - 0.78) ** 2 + (y - 0.24) ** 2 <= 0.27 ** 2) return null; // knockout ring
  return bars(x, y, 0.42, 0.55, 1.35) ? INK : null;
};

mkdirSync("resources", { recursive: true });
writeFileSync("resources/icon.png", png(256, appIcon));
writeFileSync("resources/tray-idle.png", png(32, trayIcon(null)));
writeFileSync("resources/tray-recording.png", png(32, trayIcon(RED)));
writeFileSync("resources/tray-paused.png", png(32, trayIcon(AMBER)));
console.log("icons written to resources/");
