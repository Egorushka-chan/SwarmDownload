# NetLog capture runs (audit plan item 6, P1b).
# Captures Chromium net-log for single-flow A=B runs to localize the ~400 ms receiver-gap
# stalls seen on pritunl-bound associations: sender UDP writes vs receiver UDP reads.
# Three configurations: Opera (real IPs), Edge (real IPs), Opera with mDNS-era flags
# (no --real-ips, identical to the battery-era flag set).
# NOTE: run only when no other VPN/disk/network load (e.g. CfT download) is active.

$ErrorActionPreference = 'Continue'
$neon = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$run = 'experiments/webrtc/run_dc_matrix.py'
$ev = 'experiments/webrtc/.local'
$nl = 'experiments/webrtc/.local/netlog'

& $py $run --browser-a $neon --browser-b $neon --mib 16 --directions A=B --states A=foreground,B=background `
  --real-ips --net-log $nl --repeat 2 --tag nl-opera --evidence "$ev/nl-opera.json"
& $py $run --browser-a $edge --browser-b $edge --mib 16 --directions A=B --states A=foreground,B=background `
  --real-ips --net-log $nl --repeat 2 --tag nl-edge --evidence "$ev/nl-edge.json"
& $py $run --browser-a $neon --browser-b $neon --mib 16 --directions A=B --states A=foreground,B=background `
  --net-log $nl --repeat 2 --tag nl-opera-mdns --evidence "$ev/nl-opera-mdns.json"

"=== net-log runs complete ==="
foreach ($f in Get-ChildItem $nl -Filter 'nl-*.json') {
  "analyze $($f.Name):"
  & $py experiments/webrtc/analyze_netlog.py $f.FullName
}
