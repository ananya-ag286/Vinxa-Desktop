// Bundles Electron main and preload (TypeScript) into CommonJS files in dist-electron/.
import { build, context } from "esbuild";

const watch = process.argv.includes("--watch");
const common = {
  bundle: true,
  platform: "node",
  format: "cjs",
  target: "node22",
  sourcemap: false,
  external: ["electron"],
  logLevel: "info",
};
const entries = [
  { entryPoints: ["electron/main/index.ts"], outfile: "dist-electron/main.cjs" },
  { entryPoints: ["electron/preload/index.ts"], outfile: "dist-electron/preload.cjs" },
];

if (watch) {
  for (const entry of entries) {
    const ctx = await context({ ...common, ...entry });
    await ctx.watch();
  }
} else {
  await Promise.all(entries.map((entry) => build({ ...common, ...entry })));
}
