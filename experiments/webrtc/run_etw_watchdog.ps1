# Fast-mode ETW watchdog (audit §16): hunts a fast per-association draw with the
# kernel trace running on EVERY probe (the mode is fixed at association setup, so
# a capture started after detection could lose the state). Keeps the full ETW +
# net-log evidence of fast probes; deletes slow-probe artifacts to bound disk use.
#
# Probe: Opera<->Opera single flow A=B, 16 MiB, fresh profiles, same pattern as
# run_fast_watchdog.ps1 (which found 1 fast draw in ~31 probes on 2026-12-09).
# Self-elevates once via UAC; measurement-only.

param(
  [int]$MaxAttempts = 40,
  [int]$EverySeconds = 60,
  [double]$FastThreshold = 12.0,
  [double]$Mib = 16
)

$ErrorActionPreference = 'Continue'

$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  $args = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
    '-MaxAttempts', $MaxAttempts, '-EverySeconds', $EverySeconds,
    '-FastThreshold', $FastThreshold, '-Mib', $Mib)
  Start-Process -FilePath 'powershell.exe' -ArgumentList $args -Verb RunAs -WorkingDirectory $PSScriptRoot | Out-Null
  Write-Host "relaunched elevated; watch experiments/webrtc/.local/etw/watchdog-etw.log"
  return
}

$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$xperf = 'C:\Program Files (x86)\Windows Kits\10\Windows Performance Toolkit\xperf.exe'
$matrix = Join-Path $PSScriptRoot 'run_dc_matrix.py'
$opera = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"
$wd = Join-Path (Join-Path $PSScriptRoot '.local') 'etw'
New-Item -ItemType Directory -Force -Path $wd | Out-Null
$log = Join-Path $wd 'watchdog-etw.log'
$flags = 'PROC_THREAD+LOADER+NETWORK+CSWITCH+DISPATCHER+TIMER'

function Log([string]$message) {
  $line = "$(Get-Date -Format 'HH:mm:ss') $message"
  Write-Host $line
  Add-Content -Path $log -Value $line
}

& $xperf -stop 2>$null | Out-Null
Log "watchdog-etw start: threshold=$FastThreshold MiB/s, probe=$Mib MiB, every=$EverySeconds s, max=$MaxAttempts"

for ($n = 1; $n -le $MaxAttempts; $n++) {
  $tag = "wdetw-$n"
  $dir = Join-Path $wd $tag
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $t0 = Get-Date
  $started = $false
  $null = & $xperf -on $flags -f (Join-Path $dir 'kernel.raw.etl') 2>&1
  if ($LASTEXITCODE -eq 0) { $started = $true } else { Log "$tag xperf start FAILED ($LASTEXITCODE)" }
  if ($started) {
    & $py $matrix --browser-a $opera --browser-b $opera --mib $Mib --directions A=B `
      --states A=foreground,B=background --real-ips --net-log $dir --repeat 1 `
      --tag $tag --evidence (Join-Path $dir "$tag.json") *> (Join-Path $dir "bench.out")
    & $xperf -stop -d (Join-Path $dir "$tag.etl") 2>&1 | Out-Null
    if (-not (Test-Path (Join-Path $dir "$tag.json"))) { Log "$tag probe FAILED (no evidence)"; continue }
    $j = Get-Content (Join-Path $dir "$tag.json") -Raw | ConvertFrom-Json
    $rate = [double]($j.runs[0].dumps.B.conns.A.recv.rateMibPerSecond)
    $ctl = $j.runs[0].dumps.B.conns.A.ctl.rttP50
    Log ("{0}: rate={1:N2} MiB/s ctlP50={2:N1} ms" -f $tag, $rate, $ctl)
    if ($rate -ge $FastThreshold) {
      Log "FAST MODE on $tag — keeping etl + netlog, dumping events"
      & $xperf -i (Join-Path $dir "$tag.etl") -o (Join-Path $dir "$tag.dump.txt") -a dumper 2>&1 | Out-Null
      & $xperf -i (Join-Path $dir "$tag.etl") -o (Join-Path $dir "$tag.tracestats.txt") -a tracestats 2>&1 | Out-Null
      Log "watchdog-etw DONE: fast capture at $dir"
      return
    }
    # slow probe: keep only the summary line + bench output, delete heavy artifacts
    Remove-Item (Join-Path $dir 'kernel.raw.etl') -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $dir "$tag.etl") -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $dir 'netlog') -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $dir "$tag.json") -Force -ErrorAction SilentlyContinue
    $elapsed = ((Get-Date) - $t0).TotalSeconds
    $sleep = [Math]::Max(5.0, $EverySeconds - $elapsed)
    Start-Sleep -Seconds $sleep
  } else {
    Start-Sleep -Seconds 15
  }
}
Log "watchdog-etw finished: no fast draw in $MaxAttempts attempts"
