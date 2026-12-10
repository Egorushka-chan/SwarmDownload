# Portable DataChannel benchmark (audit §16.5)

Self-contained folder: copy `experiments/webrtc/` (or at minimum `bench.html`,
`run_dc_matrix.py`, `analyze_netlog.py`, `summarize_dc.py` and this `portable/`
directory) to any Windows 10/11 PC and run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File portable\run_probe.ps1 `
  [-Mib 16] [-BrowserA <path-to-opera/chrome/edge>] [-BrowserB <path>] [-OutDir <dir>]
```

## What it measures (and why these signatures)

The original-host investigation (audit §13-§15) reduced the slow draw to a
**sender-side SCTP regime**: the association is established with a collapsed
congestion window and never recovers, pacing itself at ~1-3 packets per
~0.2-0.4 ms cycle (measured 7.93 MiB/s where fast draws do 17-45 MiB/s with
bursts of 4 = the `max_burst` cap). A single early packet gap is sufficient to
collapse cwnd at protocol level (§16.4). The probe reproduces both sides:

1. **Browser probe** (net-log based, no WPT/admin needed): single directed flow
   `A=B`, 16 MiB, fresh profiles, both directions. Reports per direction:
   send rate, control-channel RTT, receiver frame-gap pattern, and the
   net-log per-socket packet analysis (`analyze_netlog.py`): sender stall
   pattern vs steady pacing, packet sizes, sender/receiver byte counts.
   - slow-draw signature on the original host: rate 4-8 MiB/s, **no**
     multi-second receiver gaps in the modern regime, ctl RTT 0.5-150 ms
     (host-state dependent), sender steady pacing or burst+stall.
2. **Native dcSCTP stand** (prebuilt `portable\stand\dcsctp_real.exe`, 1.2 MB,
   real UDP + threads + timers, exact Chromium-158 dcSCTP revision): three runs
   — clean, one early dropped packet, three — at dispatch latency 100 μs
   (calibrated to the browser's measured internal cycle). Reference outcome on
   the original host: clean ≫ drop1/drop3 (collapse/pin law); the drop case
   shows burst depth 1-3 and no recovery inside the transfer.
3. **Optional kernel ETW** if WPT (xperf) is installed — `..\run_etw.ps1`
   (one UAC prompt) captures context switches, ReadyThread attribution and
   kernel UDP events around the probe; `..\analyze_etw.py` parses the dump.

## Prerequisites

- Python 3.8+ with `playwright` (`pip install playwright`).
- At least one Chromium-family browser (Opera Neon / Chrome / Edge); two
  different builds make the browser-factor contrast, but a single build also
  works (the draw is per-association, not per-build).
- No admin needed for steps 1-2; one UAC prompt for the optional ETW step.
- Disk: ~1 GB of evidence per full run (net-log dumps + JSONL).

## Building the stand from sources

`portable\src\` carries the full stand sources (`real.cpp` — real UDP sockets,
Windows threads, system timers; `sim.cpp` — discrete-event virtual clock; the
`shim\` headers; `build.ps1`). The stand binaries in `stand\` were built from
exactly these sources against the dcSCTP revision fb1c41a (Chromium 158). To
rebuild elsewhere:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File portable\src\build.ps1 `
  -Dcsctp C:\path\to\dcsctp-tree [-Zig C:\path\to\zig.exe]
```

`-Dcsctp` points at a tree containing `net\dcsctp`, `rtc_base` and `api` of the
fb1c41a revision (see the header comment in `src\build.ps1` for the exact file
list). Zig c++ 0.14.x is the supported compiler (mingw-w64 target
x86_64-windows-gnu). Successors overwrite `stand\` binaries manually if wanted.

## Reading the results

Copy `-OutDir` back and attach it to the audit. Verdict heuristics:

- If browser probes land at 4-8 MiB/s while the stand's clean case is ≫ its
  drop case, the host reproduces the collapse-prone environment (compare the
  burst/`cwnd` traces in `stand-*.jsonl` with `analyze_law.py`).
- If all browser probes are fast (≥ 12 MiB/s), the host is in a good state —
  rerun later or reduce ambient load; the draw odds are host-state dependent
  (§15.7-§15.9).
- The decisive discriminator between "browser is slow because of its SCTP
  regime" and "host network filtering" is in the net-log: sender-gated traffic
  (receiver gaps mirror sender stalls, bytes 1:1) = SCTP regime (§15.4);
  in-flight loss or per-packet wire pacing below the sender's stall pattern =
  host filtering.
