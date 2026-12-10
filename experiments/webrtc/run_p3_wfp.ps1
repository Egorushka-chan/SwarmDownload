# P3 elevated diagnostics around the fast/slow-mode mystery (user-approved 2026-12-09).
#
# Per user decision: `netsh wfp show state` alone is NOT sufficient to rule out H-A (it shows
# current filters but not the dynamic decisions of third-party drivers). This script therefore
# uses `netsh wfp capture start/stop` (live WFP event capture) during the probe window,
# plus full state/filter snapshots and Defender NIS status.
#
# Run while run_fast_watchdog.ps1 is probing: the capture then covers both slow probes and
# (with luck) a fast window, enabling a slow-vs-fast WFP comparison.
#
# If launched without elevation it relaunches itself with a UAC prompt; results land in
# -OutDir either way. No production code is touched.

param(
  [int]$CaptureSeconds = 5400,
  [string]$OutDir = 'S:\repos\SwarmDownload\experiments\webrtc\.local\p3',
  [string]$WatchLog = 'S:\repos\SwarmDownload\experiments\webrtc\.local\watchdog\watchdog.log'
)

$ErrorActionPreference = 'Continue'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = ([Security.Principal.WindowsPrincipal]$identity).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
  "Not elevated — relaunching with a UAC prompt (approve it). Results: $OutDir"
  Start-Process pwsh -Verb RunAs -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $PSCommandPath,
    '-CaptureSeconds', $CaptureSeconds, '-OutDir', $OutDir)
  return
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$log = "$OutDir\p3-$stamp.log"

function Step([string]$text) {
  $line = "$(Get-Date -Format 'HH:mm:ss') $text"
  Write-Host $line
  Add-Content -Path $log -Value $line
}

Step "P3 elevated diagnostics started (admin session)"
Step "whoami: $(whoami)"

# 1. Live WFP event capture; run probes (watchdog) while this is active.
# Known issue (2026-12-09): `netsh wfp capture start ... | Add-Content` never returns —
# the capture session keeps the pipeline's handle open, so the script hung at this line
# and capture stop had to be run manually. Fire-and-forget with Start-Process avoids the
# hang; the capture file lands in -OutDir because stop runs with that working directory.
Step "netsh wfp capture start (${CaptureSeconds}s) — run the probes NOW"
Start-Process -FilePath netsh -ArgumentList 'wfp', 'capture', 'start' `
  -WindowStyle Hidden -RedirectStandardOutput "$OutDir\capture-start-$stamp.txt" `
  -RedirectStandardError "$OutDir\capture-start-$stamp.err.txt"
Start-Sleep -Seconds 5
# Poll the watchdog log: stop the capture exactly when a fast draw is caught (or on
# timeout). This removes the luck factor: the previous fixed-duration capture stopped
# ~9 minutes before the 19:47:05 fast event.
Step "watching $WatchLog for FAST MODE (timeout ${CaptureSeconds}s)"
$deadline = (Get-Date).AddSeconds($CaptureSeconds)
$caught = $false
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 15
  try {
    if ((Test-Path $WatchLog) -and ((Get-Content $WatchLog -Tail 1) -match 'FAST MODE')) {
      $caught = $true
      Step "FAST MODE seen in watchdog log — capturing ~60 more seconds of the window, then stopping"
      Start-Sleep -Seconds 60
      break
    }
  } catch { }
}
Step ("capture stop (fastCaught={0})" -f $caught)
Start-Process -FilePath netsh -ArgumentList 'wfp', 'capture', 'stop' `
  -WorkingDirectory $OutDir -WindowStyle Hidden -Wait `
  -RedirectStandardOutput "$OutDir\capture-stop-$stamp.txt" `
  -RedirectStandardError "$OutDir\capture-stop-$stamp.err.txt"
Get-ChildItem $OutDir -Filter '*.cab' -ErrorAction SilentlyContinue |
  Move-Item -Destination $OutDir -ErrorAction SilentlyContinue

# 2. Static snapshots for the same moment.
Step "netsh wfp show state"
& netsh wfp show state "file=$OutDir\state-$stamp.xml" 2>&1 | Add-Content $log
Step "netsh wfp show filters"
& netsh wfp show filters "file=$OutDir\filters-$stamp.xml" 2>&1 | Add-Content $log
Step "netsh wfp show caps / registries"
& netsh wfp show caps 2>&1 | Add-Content $log
& netsh wfp show sysperf 2>&1 | Add-Content $log

# 3. Defender network-inspection status.
Step "Defender status snapshot"
Get-MpComputerStatus | Select-Object AMServiceEnabled, AntispywareEnabled, AntivirusEnabled,
  RealTimeProtectionEnabled, NetworkInspectionSystemEnabled, BehaviorMonitorEnabled,
  IoavProtectionEnabled, NISEnabled, AntivirusSignatureLastUpdated |
  Out-File "$OutDir\defender-status-$stamp.txt"
Get-MpPreference | Select-Object DisableNetworkInspectionSystem, DisableRealtimeMonitoring,
  DisableBehaviorMonitoring, DisableIOAVProtection |
  Out-File "$OutDir\defender-preference-$stamp.txt"

Step "done — artifacts:"
Get-ChildItem $OutDir | ForEach-Object { Step ("  {0}  {1,12:N0} B" -f $_.Name, $_.Length) }
Step "hand the results back to the agent for analysis"
