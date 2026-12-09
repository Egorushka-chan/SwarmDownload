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
  - control-message RTT on a dedicated tiny channel (`ctl`, 16-byte ping/pong every 250 ms,
    both directions) — mirrors the app's `send.offer`/`send.ack` dispatch path under bulk
    contention; added 2026-12-09 for the Chrome/Edge/Opera cross-screening,
  - event-loop lag (50 ms setInterval drift), longtask counts,
  - window `visibilityState` transition log, ICE candidate-pair routes (incl.
    `currentRoundTripTime`).
  The sender mirrors `PeerBlocks.sendBlock` semantics: frame = min(frame, maxMessageSize),
  waits on `bufferedamountlow` above the high-water mark, one outstanding direction at a time.
- `run_dc_matrix.py` — Playwright harness. Launches 2–3 persistent browser profiles from any
  combination of executables, performs the full SDP handshake through `page.evaluate`
  (no signaling server), applies per-slot window states, polls `bench.progress()` every second
  (harness-side wall-clock time series per connection), and writes one evidence JSON.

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
- Evidence JSONs live under `experiments/webrtc/.local/` (gitignored). Copy summaries into
  `docs/PERFORMANCE_AUDIT.md` once findings are established.
- This benchmark intentionally contains **no application code**: it measures the browser
  network stack and process scheduling only. Findings here justify (but do not replace) the
  2 GiB acceptance runs through the real entry points required by AGENTS.md.