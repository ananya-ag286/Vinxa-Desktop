// Development runner: Vite dev server + esbuild watch for Electron + Electron itself.
// Electron starts the Python backend child process; do not start the backend separately.
import { spawn } from "node:child_process";
import { existsSync, watch } from "node:fs";
import { createRequire } from "node:module";
import { setTimeout as sleep } from "node:timers/promises";
import { build } from "esbuild";
import { createServer } from "vite";

const require = createRequire(import.meta.url);
const electronPath = require("electron");

const server = await createServer({ configFile: "vite.config.ts" });
await server.listen();
const url = "http://127.0.0.1:5173/";

const options = { bundle: true, platform: "node", format: "cjs", target: "node22", external: ["electron"], logLevel: "warning" };
async function buildElectron() {
  await Promise.all([
    build({ ...options, entryPoints: ["electron/main/index.ts"], outfile: "dist-electron/main.cjs" }),
    build({ ...options, entryPoints: ["electron/preload/index.ts"], outfile: "dist-electron/preload.cjs" }),
  ]);
}
await buildElectron();

let child = null;
let restarting = false;
function startElectron() {
  child = spawn(electronPath, ["."], {
    stdio: "inherit",
    env: { ...process.env, VINXA_RENDERER_URL: url, VINXA_DEV: "1" },
  });
  child.on("exit", () => {
    if (!restarting) {
      server.close();
      process.exit(0);
    }
  });
}
startElectron();

// Restart Electron when main/preload sources change.
let timer = null;
watch("electron", { recursive: true }, () => {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      await buildElectron();
    } catch {
      return;
    }
    if (!child || !existsSync("dist-electron/main.cjs")) return;
    restarting = true;
    child.kill();
    await sleep(800);
    restarting = false;
    startElectron();
  }, 300);
});
