// Developer smoke helper: stop any Electron or Python process that belongs to the smoke profile (test-results\smoke),
// including leftovers of an earlier run. It never touches processes that do not carry that folder in their command line
// (or whose parent is such an Electron process), so a normal Vinxa window is left alone.
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";

export function killSmokeProcesses() {
  const marker = resolve("test-results", "smoke").replaceAll("'", "''");
  const script = `
    $m = '${marker}'
    $all = Get-CimInstance Win32_Process
    $marked = $all | Where-Object { $_.Name -in 'electron.exe','python.exe' -and $_.CommandLine -and $_.CommandLine -like "*$m*" }
    $parents = $marked | Where-Object { $_.Name -eq 'electron.exe' } | ForEach-Object { $_.ParentProcessId }
    $mains = $all | Where-Object { $_.Name -eq 'electron.exe' -and $parents -contains $_.ProcessId }
    @($marked) + @($mains) | Sort-Object ProcessId -Unique | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`;
  spawnSync("powershell", ["-NoProfile", "-Command", script], { stdio: "ignore" });
}
