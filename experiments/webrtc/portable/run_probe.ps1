# Portable DataChannel benchmark — runs on any Windows 10/11 PC with the repo
# folder copied over (PERFORMANCE_AUDIT.md §16.5).
#
# Purpose: reproduce the slow-draw investigation outside the original host.
# Measures the same discriminating signatures with NO system installs:
#   1. Browser single-flow DataChannel probe (net-log based): rate, ctl RTT,
#      receiver gap pattern, sender stall pattern (analyze_netlog.py).
#   2. Native dcSCTP stand (prebuilt binaries, real UDP/threads/timers):
#      clean vs early-drop rates -> the collapse/pin law on the target PC.
#   3. Optional kernel ETW around the browser probe when WPT (xperf) is present.
#
# Prerequisites (no admin needed except the optional ETW step):
#   - Python 3.8+ with playwright  (pip install playwright; playwright install-deps
#     is not needed on Windows; browsers are found from their default locations)
#   - At least one Chromium-family browser: Opera Neon / Chrome / Edge
#   - To build the stand from sources instead of using bin/: zig c++ 0.14.x and
#     the dcSCTP sources under .local/dcsctp-src-r158 (see ../.local/dcsctp-sim/build.ps1)
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File portable\run_probe.ps1 `
#     [-Mib 16] [-BrowserA <exe>] [-BrowserB <exe>] [-OutDir portable\.local\run1]
#
# Evidence lands in -OutDir; copy the whole folder back for the audit.

param(
  [double]$Mib = 16,
  [string]$BrowserA = '',
  [string]$BrowserB = '',
  [string]$OutDir = ''
)

$ErrorActionPreference = 'Continue'
$here = $PSScriptRoot
$root = Split-Path $here -Parent   # experiments/webrtc/ (run_dc_matrix.py etc.)
if (-not $OutDir) { $OutDir = Join-Path $here '.local\probe' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$log = Join-Path $OutDir 'probe.log'

function Log([string]$m) {
  $line = "$(Get-Date -Format 'HH:mm:ss') $m"
  Write-Host $line
  Add-Content -Path $log -Value $line
}

# --- python -------------------------------------------------------------------
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $py) { Log 'FATAL: python not found on PATH'; exit 1 }
& $py -c 'import playwright' 2>$null
if ($LASTEXITCODE -ne 0) { Log 'FATAL: playwright not installed for python (pip install playwright)'; exit 1 }

# --- browsers -----------------------------------------------------------------
if (-not $BrowserA) {
  foreach ($cand in @("$env:LOCALAPPDATA\Programs\Opera Neon", "$env:LOCALAPPDATA\Programs\Opera")) {
    $exe = Get-ChildItem $cand -Recurse -Filter 'opera.exe' -ErrorAction SilentlyContinue |
      Sort-Object FullName -Descending | Select-Object -First 1
    if ($exe) { $BrowserA = $exe.FullName; break }
  }
}
if (-not $BrowserB) {
  foreach ($cand in @('C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
                      'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
                      "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
                      "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe")) {
    if (Test-Path $cand) { $BrowserB = $cand; break }
  }
}
if (-not (Test-Path $BrowserA) -or -not (Test-Path $BrowserB)) {
  Log "FATAL: browsers not resolved (A=$BrowserA B=$BrowserB) — pass -BrowserA/-BrowserB"
  exit 1
}
Log "browser A (sender first): $BrowserA"
Log "browser B: $BrowserB"

# --- 1. browser probes with net-log (both directions) --------------------------
foreach ($run in @(@('a2b', $BrowserA, $BrowserB), @('b2a', $BrowserB, $BrowserA))) {
  $tag = "probe-$($run[0])"
  $dir = Join-Path $OutDir $tag
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  Log "browser probe ${tag}: $($run[1]) -> $($run[2]), $Mib MiB, net-log on"
  & $py (Join-Path $root 'run_dc_matrix.py') --browser-a $run[1] --browser-b $run[2] `
    --mib $Mib --directions A=B --states A=foreground,B=background --real-ips `
    --net-log $dir --repeat 1 --tag $tag --evidence (Join-Path $dir "$tag.json") *> (Join-Path $dir 'bench.out')
  if (Test-Path (Join-Path $dir "$tag.json")) {
    $j = Get-Content (Join-Path $dir "$tag.json") -Raw | ConvertFrom-Json
    $recv = $j.runs[0].dumps.B.conns.A.recv
    $ctl = $j.runs[0].dumps.B.conns.A.ctl
    Log ("  {0}: rate={1:N2} MiB/s ctlRTT p50={2:N1} ms recvGap p99={3:N1} ms" -f `
      $tag, $recv.rateMibPerSecond, $ctl.rttP50, ($recv.gapP99 * 1000))
    Log "  net-log analysis:"
    foreach ($f in (Get-ChildItem $dir -Filter "$tag-*.json" -ErrorAction SilentlyContinue)) {
      & $py (Join-Path $root 'analyze_netlog.py') $f.FullName 2>&1 | ForEach-Object { Log "    $_" }
    }
  } else {
    Log "  $tag FAILED (see bench.out)"
  }
}

# --- 2. native dcSCTP stand (prebuilt binaries) --------------------------------
$real = Join-Path $here 'stand\dcsctp_real.exe'
if (Test-Path $real) {
  foreach ($case in @(@('stand-base', 0), @('stand-drop1', 1), @('stand-drop3', 3))) {
    $out = Join-Path $OutDir "$($case[0]).jsonl"
    Log "stand $($case[0]): clean vs early-drop, dispatch 100 us, sync pump"
    & $real --mib $Mib --frame 65536 --dispatch-us 100 --pump-sync --seconds 120 `
      --drop-first $case[1] --out $out --tag $case[0] | Out-Null
    $sum = Get-Content $out -Tail 1 -ErrorAction SilentlyContinue
    Log "  $sum"
  }
  Log "  reference: base >> drop1 = collapse/pin law present on this PC;"
  Log "  browser slow draw ~= drop1-class rate with bursts 1-3 packets/cycle"
} else {
  Log 'stand binaries not found (portable\stand\dcsctp_real.exe) — skipped'
}

# --- 3. optional ETW (Windows Performance Toolkit) -----------------------------
$xperf = 'C:\Program Files (x86)\Windows Kits\10\Windows Performance Toolkit\xperf.exe'
if (-not (Test-Path $xperf)) { $xperf = (Get-Command xperf -ErrorAction SilentlyContinue).Source }
if ($xperf -and (Test-Path $xperf)) {
  Log 'xperf found — ETW capture available via ..\run_etw.ps1 (needs one UAC elevation)'
} else {
  Log 'xperf (WPT) not installed — kernel ETW skipped; net-log signatures above are sufficient for the slow-draw test'
}

Log "done. evidence: $OutDir"
