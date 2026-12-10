# ETW kernel capture around one single-flow DataChannel bench run
# (PERFORMANCE_AUDIT.md §15.13 decisive probe 2: wake timestamps of the network
# process during a slow draw, expected ~200-300 ms quanta).
#
# Kernel flags: PROC_THREAD+LOADER (process/thread inventory + thread names),
# NETWORK (UDP send/recv with sizes, addresses, PID), CSWITCH (context switches
# with wait reasons), DISPATCHER (ReadyThread: who readied whom).
# Chromium 158 no longer exports its trace events to ETW (--trace-export-events-to-etw
# removed upstream; binary grep confirmed absent in Edge 158 / Opera 141), so the
# app-level attribution comes from the companion net-log, not ETW.
#
# Self-elevates via UAC (kernel tracing needs admin), same pattern as run_p3_wfp.ps1.
# Measurement-only; no production code touched.

param(
  [string]$Tag = 'etw-smoke',
  [string]$BrowserA = "$env:LOCALAPPDATA/Programs/Opera Neon/141.0.6089.60/opera.exe",
  [string]$BrowserB = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  [double]$Mib = 16,
  [string]$Directions = 'A=B',
  [int]$SmokeSeconds = 0,          # >0: capture N seconds of a synthetic UDP pinger instead of a bench run
  [int]$RedrawAttempts = 0,        # >0: run_redraw.py association-redraw session instead of the matrix (§16.8)
  [double]$ProbeMib = 4,
  [switch]$SkipNetLog,
  [switch]$SkipDump
)

$ErrorActionPreference = 'Continue'

# --- resolve everything to absolute paths before any elevation relaunch -------
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$xperf = 'C:\Program Files (x86)\Windows Kits\10\Windows Performance Toolkit\xperf.exe'
$matrix = Join-Path $PSScriptRoot 'run_dc_matrix.py'
$dir = Join-Path (Join-Path $PSScriptRoot '.local') (Join-Path 'etw' $Tag)
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$dir = (Resolve-Path $dir).Path
$log = Join-Path $dir 'capture.log'
$doneFlag = Join-Path $dir 'done.flag'
$etl = Join-Path $dir "$Tag.etl"

function Log([string]$message) {
  $line = "$(Get-Date -Format 'HH:mm:ss.fff') $message"
  Write-Host $line
  Add-Content -Path $log -Value $line
}

# --- self-elevation ----------------------------------------------------------
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Log "not elevated — relaunching via UAC; log: $log"
  $args = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
    '-Tag', $Tag, '-BrowserA', "`"$BrowserA`"", '-BrowserB', "`"$BrowserB`"",
    '-Mib', $Mib, '-Directions', $Directions, '-SmokeSeconds', $SmokeSeconds,
    '-RedrawAttempts', $RedrawAttempts, '-ProbeMib', $ProbeMib)
  if ($SkipNetLog) { $args += '-SkipNetLog' }
  if ($SkipDump) { $args += '-SkipDump' }
  $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList $args -Verb RunAs -WorkingDirectory $PSScriptRoot -PassThru
  $proc.WaitForExit()
  if (Test-Path $doneFlag) { Log "elevated capture finished (exit $($proc.ExitCode))" }
  else { Log "elevated capture ended WITHOUT done flag — check $log" }
  return
}

Set-Content -Path $doneFlag -Value 'running' -ErrorAction SilentlyContinue
Log "=== ETW capture '$Tag' start (elevated PID $PID) ==="
Log "out: $etl"

# --- stale session cleanup ---------------------------------------------------
& $xperf -stop 2>$null | Out-Null

# --- start kernel session ----------------------------------------------------
# PROC_THREAD/LOADER: PID/TID/image map (+ thread names); NETWORK: UDP/TCP packets;
# CSWITCH: context switches + wait reasons; DISPATCHER: ReadyThread (who readied whom).
# NOTE: this WPT build rejects kernel flags on *named* loggers (0x3ec) on this OS,
# so the classic NT Kernel Logger is used (single instance machine-wide).
$flags = 'PROC_THREAD+LOADER+NETWORK+CSWITCH+DISPATCHER+TIMER'
Log "xperf start (NT Kernel Logger): $flags"
& $xperf -on $flags -f "$dir\kernel.raw.etl" 2>&1 | ForEach-Object { Log "xperf: $_" }
$started = $LASTEXITCODE -eq 0
if (-not $started) { Log "FATAL: xperf start failed ($LASTEXITCODE)" }

if ($started) {
  try {
    if ($SmokeSeconds -gt 0) {
      Log "smoke: $SmokeSeconds s synthetic UDP pinger (python sender + receiver)"
      $recvCode = @'
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(('127.0.0.1', 56007))
s.settimeout(1.0)
end = time.time() + float(sys.argv[1])
n = 0
while time.time() < end:
    try:
        data, addr = s.recvfrom(65536)
        n += 1
        print(f'{time.time():.6f} recv {len(data)} from {addr}', flush=True)
    except socket.timeout:
        pass
print(f'receiver done: {n} datagrams', flush=True)
'@
      $sendCode = @'
import socket, sys, time, random
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dst = ('127.0.0.1', 56007)
payload = b'x' * 1200
end = time.time() + float(sys.argv[1]) - 2.0
n = 0
while time.time() < end:
    # burst of 20 datagrams, then 50-450 ms dead air (mimics burst/stall cadence)
    for _ in range(20):
        s.sendto(payload, dst); n += 1
        time.sleep(0.0005)
    time.sleep(random.uniform(0.05, 0.45))
print(f'sender done: {n} datagrams', flush=True)
'@
      $recvFile = Join-Path $dir 'udp_recv.py'
      $sendFile = Join-Path $dir 'udp_send.py'
      Set-Content -Path $recvFile -Value $recvCode -Encoding UTF8
      Set-Content -Path $sendFile -Value $sendCode -Encoding UTF8
      $rp = Start-Process -FilePath $py -ArgumentList $recvFile, $SmokeSeconds -WorkingDirectory $dir -RedirectStandardOutput (Join-Path $dir 'udp_recv.out') -PassThru
      $sp = Start-Process -FilePath $py -ArgumentList $sendFile, $SmokeSeconds -WorkingDirectory $dir -RedirectStandardOutput (Join-Path $dir 'udp_send.out') -PassThru
      $rp.WaitForExit() | Out-Null
      $sp.WaitForExit() | Out-Null
      Log "smoke pinger finished (recv exit $($rp.ExitCode), send exit $($sp.ExitCode))"
    } elseif ($RedrawAttempts -gt 0) {
      Log "redraw: run_redraw A=$BrowserA B=$BrowserB attempts=$RedrawAttempts probe=$ProbeMib MiB"
      & $py (Join-Path $PSScriptRoot 'run_redraw.py') --browser-a $BrowserA --browser-b $BrowserB `
        --attempts $RedrawAttempts --probe-mib $ProbeMib --tag $Tag --real-ips `
        --evidence (Join-Path $dir "$Tag.json") 2>&1 | ForEach-Object { Log "redraw: $_" }
      Log "redraw finished (exit $LASTEXITCODE)"
    } else {
      $nlArgs = @()
      if (-not $SkipNetLog) { $nlArgs = @('--net-log', $dir) }
      Log "bench: run_dc_matrix A=$BrowserA B=$BrowserB mib=$Mib directions=$Directions"
      & $py $matrix --browser-a $BrowserA --browser-b $BrowserB --mib $Mib --directions $Directions `
        --states A=foreground,B=background --real-ips @nlArgs --repeat 1 `
        --tag $Tag --evidence (Join-Path $dir "$Tag.json") 2>&1 | ForEach-Object { Log "bench: $_" }
      Log "bench finished (exit $LASTEXITCODE)"
    }
  } finally {
    Log 'xperf stop...'
    & $xperf -stop -d $etl 2>&1 | ForEach-Object { Log "xperf: $_" }
    Log "etl written: $etl ($([Math]::Round((Get-Item $etl -ErrorAction SilentlyContinue).Length / 1MB, 1)) MB)"
    if (-not $SkipDump) {
      $dump = Join-Path $dir "$Tag.dump.txt"
      Log "dumping events (a dumper)..."
      & $xperf -i $etl -o $dump -a dumper 2>&1 | ForEach-Object { Log "xperf: $_" }
      Log "dump: $dump ($([Math]::Round((Get-Item $dump -ErrorAction SilentlyContinue).Length / 1MB, 1)) MB)"
      $stats = Join-Path $dir "$Tag.tracestats.txt"
      & $xperf -i $etl -o $stats -a tracestats 2>&1 | ForEach-Object { Log "xperf: $_" }
    }
  }
} else {
  & $xperf -stop 2>$null | Out-Null
}

Set-Content -Path $doneFlag -Value "done exit=$LASTEXITCODE"
Log "=== capture '$Tag' done ==="
