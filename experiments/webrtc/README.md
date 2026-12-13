# Isolated WebRTC DataChannel benchmark (E2 screening)

Purpose: separate **browser effects** from **participant-role / environment effects** for the
Edge DataChannel anomaly (`docs/PERFORMANCE_AUDIT.md` §3.1) before spending any 2 GiB
acceptance benchmark. This harness carries raw in-memory DataChannel traffic only — no OPFS,
no HTTP source, no SignalR, no SwarmDownload scheduler, no file dialogs.

## Components

- `bench.html` — self-contained participant page. Exposes `window.bench` (init / offer /
  answer / complete / start / progress / dump). Measures, per directed connection:
  - negotiated `sctp.maxMessageSize` (falls back to 16 KiB, same as the app),
  - sender backpressure: cumulative wait time, wait count, max wait, drained bytes and
    average drain rate (threshold identical to the app: `BUFFER_LIMIT` = 1 MiB, low
    threshold = half), plus a 100 ms `bufferedAmount` time series,
  - receiver frame inter-arrival gaps (raw samples + p50/p90/p99/max),
  - control-message RTT: 16-byte ping/pong every 250 ms, mirroring the app's
    `send.offer`/`send.ack` dispatch path under bulk contention. Three placements:
    `ctl-mode separate` (dedicated tiny `ctl` channel, the default), `ctl-mode shared`
    (pings interleaved into the bulk stream from the sending loop), `ctl-mode off`;
    with `separate`, `--ctl-pings both|sender|receiver` restricts which side emits
    pings (derived from `--directions`). Added 2026-12-09 for the cross-screening and
    the mechanism battery,
  - event-loop lag (50 ms setInterval drift), longtask counts,
  - window `visibilityState` transition log, ICE candidate-pair routes (incl.
    `currentRoundTripTime` and, since the interface-matrix work, the selected pair's
    `localIp`/`remoteIp`/ports plus every gathered local candidate), and a build-agnostic
    `getStats` snapshot poller
    (SCTP/candidate-pair/data-channel rows + row-type census) when `--stats-interval > 0`
    (neither Edge 158 nor Opera Neon 141 exposes SCTP congestion counters via getStats;
    the census is recorded anyway),
  - interface forcing (`--iface`): keep only SDP candidates whose address carries the given
    prefix, so the association binds to one chosen local interface. Requires `--real-ips`
    (`--disable-features=WebRtcHideLocalIpsWithMdns`) — Chromium otherwise hides host IPs
    behind mDNS names. Measurement-only: this binds sockets to an interface IP and never
    reconfigures adapters or tunnels (pritunl0 is the corporate WireGuard VPN).
  The sender mirrors `PeerBlocks.sendBlock` semantics: frame = min(frame, maxMessageSize),
  waits on `bufferedamountlow` above the high-water mark, one outstanding direction at a time.
- `run_dc_matrix.py` — Playwright harness. Launches 2–3 persistent browser profiles from any
  combination of executables, performs the full SDP handshake through `page.evaluate`
  (no signaling server), applies per-slot window states, polls `bench.progress()` every second
  (harness-side wall-clock time series per connection), records browser process command lines
  (parent + children, resolved by `--user-data-dir`), and writes one evidence JSON
  (`dc-matrix/2`). `--allow-timeout` captures partial evidence
  (progress series + dumps, `timedOut: true`) instead of aborting — required for stall runs
  such as the 16 MiB sender-buffer deadlock.
- `summarize_dc.py` — per-flow table + per-browser-pair medians for cross-browser evidence.
- `analyze_mechanism.py` — per-config comparison lines (rate, drain, backpressure, control
  RTT, per-sample drain / stall share from the `bufferedAmount` series) + per-tag medians
  for the mechanism battery (`cross-m*.json`).
- `analyze_iface.py` — interface-matrix tables: passive runs grouped by the binding ICE
  selected (does the binding predict the rate?), forced runs grouped by interface × build,
  and the interfaces each peer offered versus the pair it selected (`iface-*.json`).
- `run_iface_matrix.ps1` — the P1 interface matrix: passive Opera/Edge/mixed runs plus
  both-peers-forced runs over every local IPv4 interface (Wi-Fi, Radmin VPN, Hyper-V
  default switch, WSL switch, pritunl0), single flow A=B, 16 MiB, 2 repeats each.
- `run_cft.ps1` — the P2 revision bisection: Chrome for Testing 158.0.8127.36 vs .107
  (both A=B single flow, 64 MiB) plus stock Opera/Edge controls in the same minutes.
- `run_binary_location.ps1` — the P2b binary-vs-environment discriminator: Opera copied to
  a new path (same bytes), stock controls, and CfT chrome.exe launched as `opera.exe`.
- `run_fast_watchdog.ps1` — fast-mode watchdog: probes Opera every ~90 s with a 16 MiB
  single flow; EVERY probe runs with net-log (the mode is fixed at association setup, so
  post-hoc capture would risk losing the state). Slow probes are deleted after logging;
  fast probes keep their dumps and trigger two confirmation runs.
- `run_p3_wfp.ps1` — elevated P3 diagnostics: live `netsh wfp capture start/stop` around
  the probe window plus `show state`/`show filters` snapshots and Defender NIS status.
  Relaunches itself with a UAC prompt when run without elevation.
- `run_cross_fast_check.ps1` — fired immediately after a fast catch: Edge / CfT .107 /
  Opera controls in the same minutes to test whether the elevated-odds state is
  binary-agnostic.
- `run_netlog.ps1` — NetLog capture runs (single flow A=B, Opera / Edge / Opera with
  battery-era flags) writing per-slot Chromium net-log dumps.
- `analyze_netlog.py` — UDP packet-level view of net-log dumps: per-socket send/receive
  counts, rates, and inter-event gap distributions; localizes a slow DataChannel to sender
  writes, receiver reads, or an idle wire.
- `run_etw.ps1` — kernel-ETW capture around bench sessions (classic NT Kernel Logger;
  self-elevates via one UAC prompt). Modes: slow/fast captures (§16.2/§16.7) and
  `-RedrawAttempts` (trace across a multi-attempt redraw session, §16.8.3).
- `run_etw_watchdog.ps1` — fast-draw ETW watchdog: probes Opera↔Opera with the kernel
  trace running on every probe until a fast draw is caught (§16.7, `wdetw-*`).
- `analyze_etw.py` — ETW dump parser: UDP/DTLS packet timelines per pid/port flow,
  context-switch and readiness rows for sender-thread forensics; feeds the analyses below.
- `analyze_setup.py` — §16.8.1 setup-window forensics: first-seconds packet timelines
  (STUN/DTLS control plane vs DATA-class bulk) of slow vs fast captures.
- `analyze_clusters.py` — §16.8.3 per-attempt cluster analysis for ETW traces spanning
  redraw sessions (attempts split by fresh 5-tuples; per-attempt rate, dead airs, SACK
  cadence; sackGap printed in µs).
- `run_redraw.py` — association-redraw driver (§16.8.2) and the §16.9 causal-test
  harness: K fresh associations in one page pair (`bench.offer/answer/complete` +
  `bench.probe`); options: `--recv-stall-ms/--recv-stall-every` (receiver JS dispatch
  stall), `--ns-freeze-ms/--ns-freeze-after-ms` (suspends the receiver's network service
  once mid-transfer; the process owning the socket is found via `--user-data-dir`),
  per-attempt receiver gap arrays and sender `bufferedAmount` series in the evidence JSON.
- `run_inassoc.py` — in-association regime-switch driver (§17.3): ONE association,
  K phases (base / idle / receiver NS freeze ≥ RTO / receiver JS stall / dribbled
  sender input / burst-after-dribble) probing the same RTCPeerConnection, with fresh
  associations at the end as the redraw control.
- `analyze_sctp_log.py` reads each profile's `chrome_debug.log` separately.
  Windows CfT 158.0.8127.107 exposed DATA and SACK with
  `--extra-arg=--enable-logging --extra-arg=--v=1`. Run with synthetic traffic
  only and keep the raw logs private. They contain plaintext payloads.
  Use `python analyze_sctp_log.py --selftest` for the wire and timing fixtures.
- `patches/dcsctp-diag-logging.patch` adds socket timestamps, identity, timer fires
  and congestion-window samples. The parser links each T3 to the next outbound
  DATA and identifies repeated TSNs. See [§19](../../docs/PERFORMANCE_AUDIT.md#19-pre-build-scope-and-acceptance-2026-12-12)
  for capture commands, validation evidence and the remaining Chromium build check.
- `run_localize.py` — §16.9.1 localization ladder: baseline → page reload → new tab
  (either side) → new context → kill one renderer → kill network service → full browser
  restart, with renderer/NS pid verification (psutil) at every level.
- `.local/` scripts (gitignored, referenced from the audit): `deadair_context.py`
  (sender-thread state in the §16.8.3 dead airs), `port_owner.py` (UDP socket owner +
  suspend check), `gap_anatomy.py`, `burst_correlate.py` (§16.9 receiver-gap/bufferedAmount
  correlation); key evidence is duplicated into `evidence/`.

## Experiments and what answers them

| # | Question | Configuration |
| --- | --- | --- |
| S1 | Is Edge↔Edge slow in isolation (no room, no scheduler)? | `--browser-a Edge --browser-b Edge --browser-c Edge` |
| S2 | Opera↔Opera baseline in isolation | all three slots Opera Neon |
| S3 | Does slowness follow the browser or the slot/role? | rotate Edge through slots: (Edge,Opera,Opera), (Opera,Edge,Opera), (Opera,Opera,Edge) |
| S4 | Does window state matter? | `--states` per slot: foreground / background / minimized / occluded |
| S5 | Is the post-HTTP aggregate drop per-connection or supply exhaustion? | inspect `progressSeries` of a mesh run: if fast links finish early and slow links keep their rate, the drop is exhaustion (H-A), not throttling |
| S6 | Is the bottleneck Edge-specific or Chromium-wide? (Chrome added 2026-12-09) | `--browser-a Chrome --browser-b Chrome --browser-c Chrome`; compare with S1/S2 |
| S7 | Cross-browser pairs under a Latin square (every browser in every slot once) | (Edge,Chrome,Opera), (Chrome,Opera,Edge), (Opera,Edge,Chrome) — every browser pair appears in both directions |
| M1 | Is the ceiling per connection, per process, or shared? (mechanism battery 2026-12-09) | `--directions A=B` (1 flow), `--directions A=B,C` (2 flows), default mesh (6 flows), one browser build; compare per-flow vs aggregate |
| M2 | Does the sender-buffer size change the ceiling? | `--high-water 262144/1048576/4194304/8388608/16777216` on a single flow; 16 MiB deadlocks both builds (`--allow-timeout` to capture the stall) |
| M3 | Does the message size change the ceiling? | `--frame 16384/65536/131072/262144` (256 KiB = negotiated `sctp.maxMessageSize`) |
| M4 | Does control-message placement change bulk throughput? | `--ctl-mode shared` vs `separate` vs `off`, plus `--ctl-pings sender/receiver` for attribution |
| I1 | Does the rate depend on which local interface ICE binds the association to? (interface matrix 2026-12-09; follows the §14 finding that escapes cluster in one time window coinciding with host adapter events) | `run_iface_matrix.ps1`: passive runs (binding recorded, rate correlated) + `--iface <prefix>` forcing both peers onto each of wifi / radmin / defswitch / wsl / pritunl, for Opera, Edge, and mixed Edge→Opera |

Controls required for every run (recorded in the evidence JSON): system available memory and
swap at start/end, LLM-process presence (`llmProcessesStart/End`), browser process RSS and page
faults at run end, and the exact flag list. Run the screening matrix **twice**: once with the
local LLM fully unloaded (stop LM Studio / any local inference before launching) and once with
it loaded, to bound the scheduling-interference effect. Keep disk idle (no builds, no Docker
volume churn) during runs; the page never touches disk, but paging from memory pressure would.

## Running

```powershell
$neon = Get-ChildItem "$env:LOCALAPPDATA/Programs/Opera Neon" -Directory |
  Sort-Object Name -Descending | Select-Object -First 1
$opera = Join-Path $neon.FullName 'opera.exe'
$edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
$py = 'C:/Programmimg Work Soft/Python313/python.exe'
$ev = 'experiments/webrtc/.local'

# S1 Edge-Edge (mesh, 64 MiB per directed connection)
& $py experiments/webrtc/run_dc_matrix.py --browser-a $edge --browser-b $edge --browser-c $edge `
  --mib 64 --tag s1-edge3 --evidence "$ev/s1-edge3.json"
# S2 Opera-Opera
& $py experiments/webrtc/run_dc_matrix.py --browser-a $opera --browser-b $opera --browser-c $opera `
  --mib 64 --tag s2-opera3 --evidence "$ev/s2-opera3.json"
# S3 slot rotation (Edge in A, then B, then C)
& $py experiments/webrtc/run_dc_matrix.py --browser-a $edge --browser-b $opera --browser-c $opera --tag s3-edge-a --evidence "$ev/s3-edge-a.json"
& $py experiments/webrtc/run_dc_matrix.py --browser-a $opera --browser-b $edge --browser-c $opera --tag s3-edge-b --evidence "$ev/s3-edge-b.json"
& $py experiments/webrtc/run_dc_matrix.py --browser-a $opera --browser-b $opera --browser-c $edge --tag s3-edge-c --evidence "$ev/s3-edge-c.json"
# S4 window states on the mixed layout
& $py experiments/webrtc/run_dc_matrix.py --browser-a $edge --browser-b $opera --browser-c $opera `
  --states A=foreground,B=background,C=minimized --tag s4-states --evidence "$ev/s4-states.json"
```

Notes:

- `--mib` is the payload **per directed connection**; a 3-slot mesh produces 6 directed flows.
- `--repeat N` reruns the whole matrix with fresh profiles; compare medians, not single runs.
- `--no-throttle-flags` removes the backgrounding-suppression flags; use it to test whether
  Edge's own efficiency mode (not the harness flags) is responsible.
- Evidence JSONs live under `experiments/webrtc/.local/` (gitignored) and are duplicated into
  `experiments/webrtc/evidence/` once findings are established (same convention as
  `experiments/room/evidence/`); summaries go into `docs/PERFORMANCE_AUDIT.md`.
- This benchmark intentionally contains **no application code**: it measures the browser
  network stack and process scheduling only. Findings here justify (but do not replace) the
  2 GiB acceptance runs through the real entry points required by AGENTS.md.

See [one-PC and two-PC LAN comparison](LAN.md) for the six-flow experiment.
