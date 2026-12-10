# P2: Chrome for Testing revision bisection on branch 158.0.8127.
# Opera Neon's Chromium base is 158.0.8127.37 (fast build in the battery era); Chrome stable
# 158.0.8127.108 is the slow build. Nearest available CfT builds: .36 (below Opera base) and
# .107 (below Chrome stable). 64 MiB single flow, matching the battery-era m1 measurements.
# Question: if .36 is fast and .107 is slow, the anomaly was introduced between those
# revisions in Google builds; if both are fast or both slow, the anomaly is not a Google
# revision regression (Opera patches/config or environment).
# Run after the net-log runs to keep measurements clean.

$ErrorActionPreference = 'Continue'
$cft36 = 'experiments/webrtc/.local/cft/158.0.8127.36/chrome-win64/chrome.exe'
$cft107 = 'experiments/webrtc/.local/cft/158.0.8127.107/chrome-win64/chrome.exe'
$neon = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$run = 'experiments/webrtc/run_dc_matrix.py'
$ev = 'experiments/webrtc/.local'

& $py $run --browser-a $cft36 --browser-b $cft36 --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 `
  --tag cft36 --evidence "$ev/cft36.json"
& $py $run --browser-a $cft107 --browser-b $cft107 --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 `
  --tag cft107 --evidence "$ev/cft107.json"
& $py $run --browser-a $neon --browser-b $neon --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 `
  --tag cft-ref-opera --evidence "$ev/cft-ref-opera.json"
& $py $run --browser-a $edge --browser-b $edge --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 `
  --tag cft-ref-edge --evidence "$ev/cft-ref-edge.json"
"=== CfT bisection runs complete ==="
