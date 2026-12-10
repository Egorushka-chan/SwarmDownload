# Interface-binding matrix (audit plan item 6, P1).
# Forces both peers of a single-flow A=B association onto one local interface at a time and
# measures the per-interface rate for each browser build, plus passive (unforced) runs whose
# evidence records the binding ICE actually selected. Measurement-only: sockets are bound to
# an interface IP; no adapter, tunnel, or system state is touched.
# NOTE: pritunl0 is the corporate WireGuard VPN - this script only BINDS to its IP, it never
# toggles or reconfigures the tunnel.

$ErrorActionPreference = 'Continue'
$neon = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$ev = 'experiments/webrtc/.local'
$run = 'experiments/webrtc/run_dc_matrix.py'

"=== pre-checks: LLM processes, Docker ==="
Get-Process | Where-Object { $_.Name -match 'lmstudio|ollama|llama' } | Select-Object Name, Id
try { docker ps --format '{{.Names}}' 2>&1 | Select-Object -First 3 } catch { "docker not running" }

"=== passive runs (record the binding ICE selects) ==="
& $py $run --browser-a $neon --browser-b $neon --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
  --repeat 2 --tag iface-passive-o --evidence "$ev/iface-passive-o.json"
& $py $run --browser-a $edge --browser-b $edge --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
  --repeat 2 --tag iface-passive-e --evidence "$ev/iface-passive-e.json"
& $py $run --browser-a $edge --browser-b $neon --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
  --repeat 2 --tag iface-passive-mix --evidence "$ev/iface-passive-mix.json"

"=== forced single-interface runs ==="
foreach ($cfg in @(
  @('wifi',      '192.168.3.'),
  @('radmin',    '26.156.91.'),
  @('defswitch', '172.23.96.'),
  @('wsl',       '172.21.64.'),
  @('pritunl',   '10.10.67.')
)) {
  $tag = $cfg[0]; $prefix = $cfg[1]
  "=== forced $tag ($prefix) ==="
  & $py $run --browser-a $neon --browser-b $neon --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
    --iface $prefix --repeat 2 --tag "iface-$tag-o" --evidence "$ev/iface-$tag-o.json"
  & $py $run --browser-a $edge --browser-b $edge --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
    --iface $prefix --repeat 2 --tag "iface-$tag-e" --evidence "$ev/iface-$tag-e.json"
  & $py $run --browser-a $edge --browser-b $neon --mib 16 --directions A=B --real-ips --states A=foreground,B=background `
    --iface $prefix --repeat 2 --tag "iface-$tag-mix" --evidence "$ev/iface-$tag-mix.json"
}
"=== matrix complete ==="
