// Credit-free desktop smoke for offline transcription (developer only): the real local Whisper base model transcribes a replayed
// synthetic meeting through the real UI. No Gnani, no Evon, no microphone. Screenshots go to test-results/smoke/.
//   npm run smoke:offline        (needs: backend\requirements-offline.txt installed and the model files in bench\models, or VINXA_OFFLINE_PACK_SRC)
import { spawn, spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { killSmokeProcesses } from "./smoke-cleanup.mjs";
const require = createRequire(import.meta.url);
const npm = process.platform === "win32" ? "npm.cmd" : "npm";
killSmokeProcesses();
const built = spawnSync(npm, ["run", "build"], { stdio: "inherit", shell: true });
if (built.status !== 0) process.exit(built.status ?? 1);
// A flat folder with the pack files (what the Import button expects) built from the benchmark copy if no folder is given.
let pack = process.env.VINXA_OFFLINE_PACK_DIR ?? resolve("test-results", "fixtures", "offline_pack");
if (!process.env.VINXA_OFFLINE_PACK_DIR && !existsSync(resolve(pack, "model.bin"))) {
  mkdirSync(pack, { recursive: true });
  for (const f of ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]) copyFileSync(resolve("bench", "models", "whisper", "base", f), resolve(pack, f));
  copyFileSync(resolve("bench", "models", "silero_vad.onnx"), resolve(pack, "silero_vad.onnx"));
}
const env = {
  ...process.env,
  VINXA_SMOKE_DIR: resolve("test-results/smoke"),
  VINXA_SMOKE_SCENARIO: "offline",
  VINXA_OFFLINE_PACK_DIR: pack,
  VINXA_DEV_REPLAY_MIC: resolve("backend/tests/fixtures/audio/meeting_mic.wav"),
  VINXA_DEV_REPLAY_SYSTEM: resolve("backend/tests/fixtures/audio/meeting_system.wav"),
};
const child = spawn(require("electron"), ["."], { env, stdio: ["ignore", "pipe", "inherit"] });
let passed = false;
child.stdout.on("data", (d) => { const t = d.toString(); process.stdout.write(t); if (t.includes("SMOKE PASS")) passed = true; });
const finish = () => { clearTimeout(timer); killSmokeProcesses(); console.log(passed ? "\nOffline smoke test passed." : "\nOffline smoke test FAILED."); process.exit(passed ? 0 : 1); };
const timer = setTimeout(() => { child.kill(); finish(); }, 400_000);
child.on("exit", () => setTimeout(finish, 500));
