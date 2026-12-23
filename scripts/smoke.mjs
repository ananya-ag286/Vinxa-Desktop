// Live desktop smoke test (developer only). Uses real Gnani credits (~80 s of audio x 2 streams).
// Builds the app, launches Electron with developer WAV replay devices, drives consent -> record ->
// pause/resume -> stop -> notes, and saves screenshots to test-results/smoke/.
//   npm run smoke:live
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { killSmokeProcesses } from "./smoke-cleanup.mjs";

const require = createRequire(import.meta.url);
const npm = process.platform === "win32" ? "npm.cmd" : "npm";
killSmokeProcesses();
const built = spawnSync(npm, ["run", "build"], { stdio: "inherit", shell: true });
if (built.status !== 0) process.exit(built.status ?? 1);

const env = {
  ...process.env,
  VINXA_SMOKE_DIR: resolve("test-results/smoke"),
  VINXA_DEV_REPLAY_MIC: resolve("backend/tests/fixtures/audio/meeting_mic.wav"),
  VINXA_DEV_REPLAY_SYSTEM: resolve("backend/tests/fixtures/audio/meeting_system.wav"),
};
const child = spawn(require("electron"), ["."], { env, stdio: ["ignore", "pipe", "inherit"] });
let passed = false;
child.stdout.on("data", (d) => {
  const text = d.toString();
  process.stdout.write(text);
  if (text.includes("SMOKE PASS")) passed = true;
});
const timer = setTimeout(() => child.kill(), 240_000);
child.on("exit", () => {
  clearTimeout(timer);
  killSmokeProcesses();
  console.log(passed ? "\nDesktop smoke test passed." : "\nDesktop smoke test FAILED.");
  process.exit(passed ? 0 : 1);
});
