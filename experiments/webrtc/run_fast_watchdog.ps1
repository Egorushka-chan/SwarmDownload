# Fast-mode watchdog. Hunts the Opera fast window (16.5-20.5 MiB/s, seen 18:41-18:46 on
# 2026-12-09, ~5-7 min long) and captures its packet-level profile.
#
# Per user decision (2026-12-09): the mode is fixed at association setup, so a capture
# started only AFTER a fast probe may lose the state. Therefore EVERY probe runs with
# net-log enabled from the start; fast probes keep their net-log dumps and evidence,
# slow probes are deleted after their summary line is logged.
#
# On a fast probe: keep artifacts, run two confirmation runs (tests whether the fast
# state persists across new associations), then stop.
#
# Measurement-only; no production code touched.

param(
  [int]$MaxAttempts = 60,
  [int]$EverySeconds = 90,
  [double]$FastThreshold = 12.0,
  [double]$Mib = 16
)

$ErrorActionPreference = 'Continue'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$run = 'experiments/webrtc/run_dc_matrix.py'
$opera = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe"
$wd = 'experiments/webrtc/.local/watchdog'
$kept = "$wd/kept"
New-Item -ItemType Directory -Force -Path $wd, $kept | Out-Null
$log = "$wd/watchdog.log"

function Log([string]$message) {
  $line = "$(Get-Date -Format 'HH:mm:ss') $message"
  Write-Host $line
  Add-Content -Path $log -Value $line
}

function Probe([string]$tag, [string]$netlogDir, [string]$evidencePath) {
  $out = "$wd/$tag.out"
  & $py $run --browser-a $opera --browser-b $opera --mib $Mib --directions A=B `
    --states A=foreground,B=background --real-ips --repeat 1 --net-log $netlogDir `
    --tag $tag --evidence $evidencePath *> $out
  if (-not (Test-Path $evidencePath)) { return $null }
  $j = Get-Content $evidencePath -Raw | ConvertFrom-Json
  $recv = $j.runs[0].dumps.B.conns.A.recv
  $ctl = $j.runs[0].dumps.B.conns.A.ctl
  $crt = ($j.runs[0].dumps.B.conns.A.route |
          Where-Object { $_.currentRoundTripTime -ne $null } |
          Select-Object -First 1).currentRoundTripTime
  return @{ rate = [double]($recv.rateMibPerSecond | ForEach-Object { if ($_) { $_ } else { 0 } })
            ctlP50 = $ctl.rttP50; iceCrt = $crt }
}

Log "watchdog start: threshold=$FastThreshold MiB/s, probe=$Mib MiB, every=$EverySeconds s, max=$MaxAttempts"

for ($n = 1; $n -le $MaxAttempts; $n++) {
  $tag = "wd-$n"
  $t0 = Get-Date
  $result = Probe $tag "$wd/netlog/$tag" "$wd/$tag.json"
  if ($null -eq $result) {
    Log "${tag}: probe FAILED (no evidence) — check $wd/$tag.out"
    continue
  }
  $rate = $result.rate
  Log ("{0}: rate={1:N2} MiB/s ctlP50={2:N1} ms iceCrt={3}{4}" -f `
    $tag, $rate, $result.ctlP50,
    $(if ($null -ne $result.iceCrt) { [Math]::Round($result.iceCrt * 1000, 1) } else { '?' }), '')
  if ($rate -ge $FastThreshold) {
    Log "FAST MODE on $tag — keeping netlog + evidence, running confirmations"
    Move-Item "$wd/netlog/$tag" "$kept/netlog-$tag"
    Move-Item "$wd/$tag.json" "$kept/$tag.json"
    Move-Item "$wd/$tag.out" "$kept/$tag.out"
    for ($c = 1; $c -le 2; $c++) {
      $ctag = "$tag-c$c"
      $r2 = Probe $ctag "$wd/netlog/$ctag" "$wd/$ctag.json"
      if ($null -eq $r2) { Log "${ctag}: FAILED"; continue }
      Log ("{0}: rate={1:N2} MiB/s ctlP50={2:N1} ms" -f $ctag, $r2.rate, $r2.ctlP50)
      Move-Item "$wd/netlog/$ctag" "$kept/netlog-$ctag"
      Move-Item "$wd/$ctag.json" "$kept/$ctag.json"
      Move-Item "$wd/$ctag.out" "$kept/$ctag.out"
    }
    Log "watchdog done: fast window captured, artifacts in $kept"
    return
  }
  # slow probe: delete dumps and evidence, keep the log line only
  Remove-Item "$wd/netlog/$tag" -Recurse -Force -ErrorAction SilentlyContinue
  Remove-Item "$wd/$tag.json" -Force -ErrorAction SilentlyContinue
  Remove-Item "$wd/$tag.out" -Force -ErrorAction SilentlyContinue
  $elapsed = ((Get-Date) - $t0).TotalSeconds
  $sleep = [Math]::Max(5.0, $EverySeconds - $elapsed)
  Start-Sleep -Seconds $sleep
}
Log "watchdog finished: no fast window in $MaxAttempts attempts"
