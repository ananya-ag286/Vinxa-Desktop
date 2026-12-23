// Windows sometimes leaves keyboard focus on a window we just hid (the consent popup), so typing goes nowhere until the
// user clicks. After the popup closes we check, once, whether our own *hidden* window still holds the foreground and,
// only then, hand focus to the topmost ordinary window of another app (what Windows normally does itself).
// It never steals focus: it acts only when the foreground window is an invisible window of this process.
import { execFile, spawn, type ChildProcess } from "node:child_process";

const SCRIPT = `
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class VinxaFocus {
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr h);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int s);
  public static string Run(uint own) {
    IntPtr fg = GetForegroundWindow();
    uint fp; GetWindowThreadProcessId(fg, out fp);
    if (fg == IntPtr.Zero || fp != own || IsWindowVisible(fg)) return "unchanged";
    IntPtr target = IntPtr.Zero;
    EnumWindows((h, l) => {
      uint p; GetWindowThreadProcessId(h, out p);
      int ex = GetWindowLong(h, -20);
      int cloaked; DwmGetWindowAttribute(h, 14, out cloaked, 4);
      if (p == own || !IsWindowVisible(h) || IsIconic(h) || GetWindowTextLength(h) == 0 || cloaked != 0) return true;
      if ((ex & 0x80) != 0 || (ex & 0x08000000) != 0 || (ex & 0x8) != 0) return true; // tool, no-activate and topmost windows
      target = h; return false;
    }, IntPtr.Zero);
    if (target == IntPtr.Zero) return "no target";
    return SetForegroundWindow(target) ? "restored" : "refused";
  }
}
'@
`;
// The helper compiles the Win32 calls while the popup is on screen (so the work does not happen when it closes), then
// waits for one "release" line on stdin.
const HELPER = SCRIPT + `
[Console]::Out.WriteLine("ready")
$line = [Console]::In.ReadLine()
if ($line -eq "release") { [Console]::Out.WriteLine([VinxaFocus]::Run([uint32]$OWN_PID)) }
`;

let helper: { child: ChildProcess; ready: boolean; out: string } | null = null;

function script(body: string, ownPid: number): string {
  return body.replace("$OWN_PID", String(ownPid));
}

/** Call when the consent popup opens: prepares the (idle) helper so that releasing focus later is instant. */
export function prepareFocusRelease(ownPid: number = process.pid): void {
  if (process.platform !== "win32" || !Number.isInteger(ownPid) || ownPid <= 0) return;
  helper?.child.kill();
  const child = spawn("powershell.exe", ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script(HELPER, ownPid)],
    { windowsHide: true, stdio: ["pipe", "pipe", "ignore"] });
  const h = { child, ready: false, out: "" };
  helper = h;
  child.stdout?.on("data", (d: Buffer) => { h.out += d.toString(); if (h.out.includes("ready")) h.ready = true; });
  child.on("error", () => { if (helper === h) helper = null; });
  child.on("exit", () => { if (helper === h) helper = null; });
}

/** Call after the popup was hidden. Does nothing unless our own invisible window still holds the foreground. */
export function releaseStuckFocus(ownPid: number = process.pid, report?: (result: string) => void): void {
  if (process.platform !== "win32" || !Number.isInteger(ownPid) || ownPid <= 0) return;
  const h = helper;
  if (h) {
    helper = null;
    let reply = "";
    h.child.stdout?.on("data", (d: Buffer) => { reply += d.toString(); });
    h.child.on("exit", () => report?.(reply.replace("ready", "").trim() || "no reply"));
    h.child.stdin?.write("release\n");
    h.child.stdin?.end();
    setTimeout(() => h.child.kill(), 15_000).unref();
    return;
  }
  execFile("powershell.exe", ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script(SCRIPT + "\n[VinxaFocus]::Run([uint32]$OWN_PID)", ownPid)],
    { windowsHide: true, timeout: 15_000 }, (err, out, errOut) => report?.(err ? `error ${String(errOut || err.message).slice(0, 200)}` : out.trim()));
}