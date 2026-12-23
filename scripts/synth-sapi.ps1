# Developer helper: synthesizes short speech clips with the Windows built-in text-to-speech voices (offline, no network).
# Input: a JSON array of { voice, text, out } objects. Output: 16 kHz, 16-bit, mono WAV files.
param([Parameter(Mandatory = $true)][string]$JobsFile)
Add-Type -AssemblyName System.Speech
$jobs = Get-Content -Raw -Encoding UTF8 $JobsFile | ConvertFrom-Json
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$installed = $synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($job in $jobs) {
  $name = $installed | Where-Object { $_ -like "*$($job.voice)*" } | Select-Object -First 1
  if (-not $name) { Write-Error "Voice '$($job.voice)' is not installed. Installed: $($installed -join ', ')"; exit 2 }
  $synth.SelectVoice($name)
  $synth.SetOutputToWaveFile($job.out, $format)
  $synth.Speak($job.text)
  $synth.SetOutputToNull()
}
$synth.Dispose()
