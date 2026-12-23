# Developer smoke helper: reports real Win32 window state as JSON.
#   -Overlay <hwnd> [-Others <hwnd,...>]  -> visible flags, topmost flag, foreground window, z-order rank
#   -Keys "<SendKeys string>"              -> sends keystrokes to the foreground app (e.g. "^%r" = Ctrl+Alt+R)
#   -Launch notepad                         -> starts Notepad and returns once it is in the foreground
param([string]$Hwnds = "", [string]$Keys = "", [string]$Launch = "")
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Text;
public static class VxW {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  public static List<IntPtr> ZOrder() { var l = new List<IntPtr>(); EnumWindows((h, p) => { l.Add(h); return true; }, IntPtr.Zero); return l; }
  public static string Title(IntPtr h) { var s = new StringBuilder(256); GetWindowText(h, s, 256); return s.ToString(); }
}
'@ -ErrorAction SilentlyContinue
$launchedPid = 0
if ($Launch -eq "notepad") {
  $before = @(Get-Process Notepad -ErrorAction SilentlyContinue | ForEach-Object Id)
  Start-Process notepad.exe | Out-Null
  for ($i = 0; $i -lt 50; $i++) {
    Start-Sleep -Milliseconds 200
    $new = @(Get-Process Notepad -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id })
    $fg = [VxW]::GetForegroundWindow()
    if ($new.Count -gt 0) {
      $launchedPid = $new[0].Id
      if ([VxW]::Title($fg) -match "Notepad") { break }
      [void](New-Object -ComObject WScript.Shell).AppActivate($launchedPid)
    }
  }
}
if ($Keys) { (New-Object -ComObject WScript.Shell).SendKeys($Keys); Start-Sleep -Milliseconds 300 }
$z = [VxW]::ZOrder()
$fg = [VxW]::GetForegroundWindow()
$pidOut = 0; [void][VxW]::GetWindowThreadProcessId($fg, [ref]$pidOut)
$fgProc = (Get-Process -Id $pidOut -ErrorAction SilentlyContinue).ProcessName
$result = [ordered]@{ launched_pid = $launchedPid; foreground = @{ title = [VxW]::Title($fg); process = $fgProc; rank = $z.IndexOf($fg); hwnd = "$([long]$fg)" }; windows = @() }
foreach ($h in ($Hwnds -split "," | Where-Object { $_ })) {
  $ptr = [IntPtr][long]$h
  $ex = [VxW]::GetWindowLong($ptr, -20)
  $result.windows += [ordered]@{ hwnd = $h; title = [VxW]::Title($ptr); visible = [VxW]::IsWindowVisible($ptr); topmost = (($ex -band 0x8) -ne 0); rank = $z.IndexOf($ptr) }
}
$result | ConvertTo-Json -Depth 4 -Compress
