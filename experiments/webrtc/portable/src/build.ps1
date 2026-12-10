# Build the dcsctp stands from sources (portable bundle).
#
# Requires, passed via -Dcsctp:
#   - a zig c++ 0.14.x toolchain (pass -Zig with the zig.exe path, or have zig on PATH)
#   - the dcSCTP sources of the exact revision the audit uses (fb1c41a, Chromium 158):
#     fetch https://chromium.googlesource.com/external/webrtc/+/fb1c41a/net/dcsctp
#     and rtc_base/api dependencies, or copy them from a checkout:
#       net/dcsctp/**, rtc_base/strings/string_builder.cc, rtc_base/strings/string_format.cc,
#       api/units/{time_delta,timestamp,data_rate}.cc
#     -Dcsctp must point at the directory that CONTAINS net\ and rtc_base\ and api\.
#
# Produces dcsctp_real.exe (real UDP sockets, Windows threads, system timers) and
# dcsctp_sim.exe (discrete-event virtual clock) next to this script.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1 `
#     -Dcsctp C:\path\to\dcsctp-tree [-Zig C:\path\to\zig.exe]
param(
  [Parameter(Mandatory = $true)][string]$Dcsctp,
  [string]$Zig = ''
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$src = (Resolve-Path $Dcsctp).Path

if (-not (Test-Path (Join-Path $src 'net\dcsctp'))) {
  throw "no net\dcsctp under $src - pass the tree that contains net\, rtc_base\, api\"
}
if ($Zig -and (Test-Path $Zig)) { $zig = $Zig }
else { $zig = (Get-Command zig -ErrorAction SilentlyContinue).Source }
if (-not $zig) { throw 'zig not found - pass -Zig with the zig.exe path' }

$core = Get-ChildItem -Recurse (Join-Path $src 'net\dcsctp') -Include *.cc -File |
  Where-Object {
    $rel = $_.FullName.Replace("$src\", '')
    $rel -notmatch '_test\.cc$' -and
    $_.Name -notmatch '^mock_' -and
    $rel -notmatch 'fuzzers|testing' -and
    $rel -notmatch 'handover_testing' -and
    $_.Name -notin @('task_queue_timeout.cc', 'text_pcap_packet_observer.cc')
  } |
  ForEach-Object { $_.FullName }
$core += @(
  (Join-Path $src 'rtc_base\strings\string_builder.cc'),
  (Join-Path $src 'rtc_base\strings\string_format.cc'),
  (Join-Path $src 'api\units\time_delta.cc'),
  (Join-Path $src 'api\units\timestamp.cc'),
  (Join-Path $src 'api\units\data_rate.cc')
)
foreach ($f in $core) {
  if (-not (Test-Path $f)) { throw "missing source: $f" }
}

function Build-One([string]$cpp, [string]$out, [string]$extraLibs) {
  $ErrorActionPreference = 'Continue'
  & $zig c++ -std=c++23 -target x86_64-windows-gnu -O1 -g0 `
    '-I' (Join-Path $here 'shim') '-I' $src `
    (Join-Path $here $cpp) $core '-o' (Join-Path $here $out) $extraLibs *>&1 |
    Out-File (Join-Path $here "build-$out.log") -Encoding utf8
  $rc = $LASTEXITCODE
  $ErrorActionPreference = 'Stop'
  if ($rc -ne 0) {
    Write-Output "BUILD FAILED for $out ($rc) - see build-$out.log"
    Get-Content (Join-Path $here "build-$out.log") -TotalCount 20
    exit $rc
  }
  Write-Output "built $out"
}

Build-One 'real.cpp' 'dcsctp_real.exe' '-lws2_32'
Build-One 'sim.cpp' 'dcsctp_sim.exe' ''
Write-Output 'done'
