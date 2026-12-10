# P2b: does the fast/slow mode follow the binary, its image name, or its location?
#
# Context (18:40-18:42 on 2026-12-09): CfT 158.0.8127.36 and .107 both ran the slow mode
# (6.4-6.8 MiB/s, ctl p50 ~142-160 ms) while stock Opera Neon escaped to the fast mode
# (18.4-18.6 MiB/s, ctl p50 0.5 ms) minutes after being slow all session. The gate seems to
# key on the binary somehow, so:
#   1. opera-copy      - Opera install dir copied into .local, launched from there.
#                        Same binary bytes, different path. Fast => binary-intrinsic;
#                        slow => path/name/environment keyed.
#   2. opera-stock-ctl - stock Opera control in the same minute window.
#   3. edge-ctl        - stock Edge control in the same minute window.
#   4. chrome-as-opera - CfT chrome.exe copied to opera.exe in its own dir; tests an
#                        image-name-keyed gate on a Google binary.
# Measurement-only; no production code touched.

$ErrorActionPreference = 'Continue'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$run = 'experiments/webrtc/run_dc_matrix.py'
$ev = 'experiments/webrtc/.local'
$src = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60"
$dst = "$ev/opera-copy/141.0.6089.60"
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'

if (-not (Test-Path "$dst/opera.exe")) {
  "copying Opera installation..."
  New-Item -ItemType Directory -Force -Path "$ev/opera-copy" | Out-Null
  Copy-Item $src $dst -Recurse -Force
}
"copied opera.exe: $((Get-Item "$dst/opera.exe").Length) bytes"

& $py $run --browser-a "$dst/opera.exe" --browser-b "$dst/opera.exe" --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 --tag opera-copy --evidence "$ev/opera-copy.json"

& $py $run --browser-a "$src/opera.exe" --browser-b "$src/opera.exe" --mib 64 --directions A=B --states A=foreground,B=background --repeat 1 --tag opera-stock-ctl --evidence "$ev/opera-stock-ctl.json"

& $py $run --browser-a $edge --browser-b $edge --mib 64 --directions A=B --states A=foreground,B=background --repeat 1 --tag edge-ctl --evidence "$ev/edge-ctl.json"

$cftdir = "$ev/cft/158.0.8127.107/chrome-win64"
if (-not (Test-Path "$cftdir/opera.exe")) { Copy-Item "$cftdir/chrome.exe" "$cftdir/opera.exe" }
& $py $run --browser-a "$cftdir/opera.exe" --browser-b "$cftdir/opera.exe" --mib 64 --directions A=B --states A=foreground,B=background --repeat 2 --tag chrome-as-opera --evidence "$ev/chrome-as-opera.json"
"=== binary-location runs complete ==="
