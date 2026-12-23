// Credit-free desktop smoke for the experimental speaker features (developer only).
// - Audio: a synthetic multi-speaker meeting made locally with Windows' built-in voices (scripts/make_multispeaker_fixture.py).
// - Speech and notes: developer mock providers, so no Gnani or Evon request is made and no credits are used.
// - The CAM++ model (28 MB, no credits) is downloaded once through the Settings UI and reused afterwards.
// Screenshots go to test-results/smoke/. All Electron/Python processes of the run are stopped at the end.
//   npm run smoke:speakers
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { killSmokeProcesses } from "./smoke-cleanup.mjs";
const require = createRequire(import.meta.url);
const npm = process.platform === "win32" ? "npm.cmd" : "npm";
const python = resolve("backend", ".venv", "Scripts", "python.exe");

killSmokeProcesses(); // leftovers of an earlier run would hold the single-instance lock
const fixture = spawnSync(python, [resolve("scripts", "make_multispeaker_fixture.py")], { stdio: "inherit" });
if (fixture.status !== 0) process.exit(fixture.status ?? 1);
const built = spawnSync(npm, ["run", "build"], { stdio: "inherit", shell: true });
if (built.status !== 0) process.exit(built.status ?? 1);
const fx = resolve("test-results", "fixtures");
const env = {
  ...process.env,
  VINXA_SMOKE_DIR: resolve("test-results/smoke"),
  VINXA_SMOKE_SCENARIO: "speakers",
  VINXA_DEV_MOCK_STT: "1",
  VINXA_DEV_MOCK_SCRIPT: resolve(fx, "ms_script.json"),
  VINXA_DEV_REPLAY_MIC: resolve(fx, "ms_mic.wav"),
  VINXA_DEV_REPLAY_SYSTEM: resolve(fx, "ms_system.wav"),
};
const child = spawn(require("electron"), ["."], { env, stdio: ["ignore", "pipe", "inherit"] });
let passed = false;
child.stdout.on("data", (d) => {
  const text = d.toString();
  process.stdout.write(text);
  if (text.includes("SMOKE PASS")) passed = true;
});
const finish = () => {
  clearTimeout(timer);
  killSmokeProcesses();
  console.log(passed ? "\nSpeaker smoke test passed." : "\nSpeaker smoke test FAILED.");
  process.exit(passed ? 0 : 1);
};
const timer = setTimeout(() => { child.kill(); finish(); }, 600_000);
child.on("exit", () => setTimeout(finish, 500));
