// Credit-free desktop smoke for the experimental speaker identification (developer only).
// Uses the developer mock speech provider, so no Gnani/Evon request is made; the speaker model is downloaded
// once (28 MB, no credits) through the Settings UI and reused afterwards. Saves screenshots to test-results/smoke/.
//   npm run smoke:speakers
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { resolve } from "node:path";
const require = createRequire(import.meta.url);
const npm = process.platform === "win32" ? "npm.cmd" : "npm";
const built = spawnSync(npm, ["run", "build"], { stdio: "inherit", shell: true });
if (built.status !== 0) process.exit(built.status ?? 1);
const env = {
  ...process.env,
  VINXA_SMOKE_DIR: resolve("test-results/smoke"),
  VINXA_SMOKE_SCENARIO: "speakers",
  VINXA_DEV_MOCK_STT: "1",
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
const timer = setTimeout(() => child.kill(), 600_000);
child.on("exit", () => {
  clearTimeout(timer);
  console.log(passed ? "\nSpeaker smoke test passed." : "\nSpeaker smoke test FAILED.");
  process.exit(passed ? 0 : 1);
});
