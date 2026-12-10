# Cross-binary fast-window check: fire IMMEDIATELY after the watchdog catches a fast
# window. If the window is a host-wide state, Edge and CfT .107 will be fast too right now;
# if only Opera is fast, the binary-keyed gate (§15.6) is confirmed live.
# 16 MiB single flow A=B, --real-ips, no net-log (the fast profile is already captured by
# the watchdog's kept dumps).

$ErrorActionPreference = 'Continue'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$run = 'experiments/webrtc/run_dc_matrix.py'
$ev = 'experiments/webrtc/.local'
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
$cft107 = "$ev/cft/158.0.8127.107/chrome-win64/chrome.exe"
$opera = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"

& $py $run --browser-a $edge --browser-b $edge --mib 16 --directions A=B --states A=foreground,B=background --real-ips --repeat 1 --tag xfast-edge --evidence "$ev/xfast-edge.json"
& $py $run --browser-a $cft107 --browser-b $cft107 --mib 16 --directions A=B --states A=foreground,B=background --real-ips --repeat 1 --tag xfast-cft107 --evidence "$ev/xfast-cft107.json"
& $py $run --browser-a $opera --browser-b $opera --mib 16 --directions A=B --states A=foreground,B=background --real-ips --repeat 1 --tag xfast-opera-ctl --evidence "$ev/xfast-opera-ctl.json"
"=== cross-binary fast check complete ==="
