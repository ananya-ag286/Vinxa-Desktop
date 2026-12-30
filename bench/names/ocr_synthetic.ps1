# Windows built-in OCR (Windows.Media.Ocr) on a SYNTHETIC participant-grid image drawn here. No screen or window is captured.
# Measures availability, latency and memory only. Run in Windows PowerShell 5.1.
Add-Type -AssemblyName System.Runtime.WindowsRuntime, System.Drawing
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }

$tmp = Join-Path $env:TEMP 'vinxa_synthetic_grid.png'
$names = @('Rahul Sharma', 'Priya Nair', 'Ananya Gupta', 'Karan (Guest)', 'Meera Iyer', 'Dev')
$w = 1280; $h = 720
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.Clear([System.Drawing.Color]::FromArgb(32, 33, 36))
$font = New-Object System.Drawing.Font 'Segoe UI', 14
$tileW = 400; $tileH = 300
for ($i = 0; $i -lt 6; $i++) {
    $x = 20 + ($i % 3) * ($tileW + 20); $y = 40 + [math]::Floor($i / 3) * ($tileH + 20)
    $g.FillRectangle((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(60, 64, 67))), $x, $y, $tileW, $tileH)
    if ($i -eq 1) { $g.DrawRectangle((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(66, 133, 244)), 4), $x, $y, $tileW, $tileH) }   # synthetic "active" border
    $g.DrawString($names[$i], $font, [System.Drawing.Brushes]::White, $x + 10, $y + $tileH - 34)
}
$g.Dispose(); $bmp.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { 'OCR engine unavailable (no OCR language installed)'; exit 1 }
"OCR language: $($engine.RecognizerLanguage.LanguageTag); available: $(($([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) | ForEach-Object { $_.LanguageTag }) -join ',')"
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($tmp)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$proc = Get-Process -Id $PID
$ws0 = $proc.WorkingSet64; $cpu0 = $proc.TotalProcessorTime.TotalMilliseconds
$times = @()
for ($k = 0; $k -lt 12; $k++) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $res = Await ($engine.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
    $sw.Stop(); $times += $sw.Elapsed.TotalMilliseconds
}
$proc.Refresh()
"Recognised lines: $(($res.Lines | ForEach-Object { $_.Text }) -join ' | ')"
$sorted = $times | Sort-Object
"1280x720 latency ms: first {0:N0}, median {1:N0}, max {2:N0}" -f $times[0], $sorted[[int]($sorted.Count / 2)], $sorted[-1]
"CPU ms per recognition (process total): {0:N0}" -f (($proc.TotalProcessorTime.TotalMilliseconds - $cpu0) / 12)
"Working set MB: before {0:N0}, after {1:N0}" -f ($ws0 / 1MB), ($proc.WorkingSet64 / 1MB)
Remove-Item $tmp -ErrorAction SilentlyContinue
