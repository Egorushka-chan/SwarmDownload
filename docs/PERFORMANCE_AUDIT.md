# SwarmDownload Performance Audit — Consolidated Context

Status labels: **[CONFIRMED]** = directly observable in code and/or measured E1 evidence.
**[REFUTED]** = an earlier hypothesis disproved by measurement. **[HYPOTHESIS]** = plausible
mechanism, needs the proposed experiment. This file is the single source of truth for continuing
the audit work in a new session. No application behavior was changed; the only working-tree
edits are measurement-only E1 instrumentation (see §10).

Scope: HTTP range scheduler, WebRTC block exchange, OPFS block storage, integrity verification,
and the local 2 GiB benchmark (original result 1.587×; target 2.3×; theoretical max 3×).

Environment of all runs: one Windows PC (26H2, build 26300), local PostgreSQL 17 (Docker),
HTTP source over loopback with per-slot pacing (A/B/C = 3.2/4/3.6 MiB/s), direct host/UDP WebRTC
(all routes verified `host/host, udp`). Browsers: A = Edge 158.0.4370.61, B/C = Opera Neon
(Chrome 158.0.8127.37). File 2 147 483 884 B, block size 4 MiB → 513 blocks (last one partial).

## 1. Work completed so far

1. E1 instrumentation implemented (measurement-only, bounded memory):
   - `src/client/src/perf/e1.ts` — bounded collector (4096 samples/category), per-connection labels.
   - `src/client/src/blocks/opfs.worker.ts` — commit stage breadcrumbs (hash/write/flush/map) and
     export stage timings (digest/pipe/hash/read).
   - `src/client/src/blocks/OpfsStorage.ts` — forwards worker breadcrumbs to the main-thread collector.
   - `src/client/src/room/PeerBlocks.ts` — per-connection labels ("A"/"B"/"C"), send.offer /
     send.frames / send.ack spans, dc.assemble / dc.commit spans, send.buffered gauge.
   - `src/client/src/room/RoomConnection.ts` — passes `member.slot` as the connection label.
   - `src/client/src/room/BlockExchange.ts` — commit.worker / commit.rpc spans.
   - `src/client/src/room/transfer.ts` — http.blockHash / http.workerCommit / http.rpc spans.
   - `experiments/room/run_ranges_windows.py` — collects `window.__e1.dump()` into the evidence JSON.
2. Smoke run at 288 MiB validated collection: speedup 1.601× (`experiments/room/.local/e1-results/smoke-288.json`).
3. Full 2 GiB reproduction run with E1 data: `experiments/room/.local/e1-results/2gib-e1.json`.
   Result: swarm 420.762 s, solo 709.215 s → **speedup 1.686×** (original benchmark: 1.587×;
   within run-to-run variance). All exported SHA-256 values verified; `repeatedWorkBytes = 0`.

## 2. Corrections to the initial static audit (all verified against code)

| # | Initial claim | Verdict | Ground truth |
| --- | --- | --- | --- |
| 1 | Worker uses noble SHA-256 for block hashing | **[REFUTED]** | `OpfsFile.commit()` calls `blockHash()` (`src/client/src/blocks/layout.ts:28-30`) = native `crypto.subtle.digest`. Noble (`opfs.worker.ts:2`) is used **only** for the incremental full-file digest in `export()` and the saved-file re-hash (`hashStream`). |
| 2 | "Use crypto.subtle for the export bulk passes" | **[REFUTED as stated]** | `crypto.subtle.digest()` is one-shot; it cannot stream. Buffering 2 GiB in memory would violate the bounded-memory criterion. Correct direction: incremental WASM SHA-256 (experiment E6 below). |
| 3 | `restore()` re-verifies uncommitted blocks | **[REFUTED]** | `OpfsFile.restore()` (`opfs.worker.ts:38-50`) verifies only blocks listed in `map.json`. The journal is the single source of truth for what counts as downloaded; payload bytes without journal entries are never recovered. |
| 4 | Aggregate receipt intervals represent per-connection latency | **[REFUTED]** | E1 now labels every span by remote peer; per-connection tables are in §3.1. |
| 5 | Local execution rules out network-stack limitations | **[REFUTED]** | Confirmed by measurement: Edge-involving DataChannel connections are 8–22× slower than Opera↔Opera **on loopback**. The bottleneck is inside the browser network stack / process scheduling, not the external network. |

Additional correction to the older static audit's phase arithmetic: it reported T₃ = 445.763 s
from `final-2gib.json`; the reproduction measured 420.762 s. Both give speedup ≈ 1.6×; treat
420–446 s as the run-to-run band, not a fixed constant.

## 3. Measured baseline (2 GiB reproduction, `2gib-e1.json`)

### 3.1 Per-connection DataChannel throughput — the dominant finding

`dc.assemble` = first-frame → last-frame arrival of one 4 MiB block on the receiver
(`PeerBlocks.ts:163`). Effective rate = 4 MiB / mean:

| Connection | n blocks | mean assemble | effective rate |
| --- | --- | --- | --- |
| A (Edge) ← B (Opera) | 93 | 2304 ms | **1.7 MiB/s** |
| A (Edge) ← C (Opera) | 262 | 807 ms | **5.0 MiB/s** |
| B (Opera) ← A (Edge) | 95 | 1407 ms | **2.8 MiB/s** |
| B (Opera) ← C (Opera) | 230 | 106 ms | **37.7 MiB/s** |
| C (Opera) ← A (Edge) | 154 | 1289 ms | **3.1 MiB/s** |
| C (Opera) ← B (Opera) | 188 | 110 ms | **36.3 MiB/s** |

Pattern consistent across both runs (288 MiB smoke shows the same shape) and in both directions:
**every connection touching Edge is 8–22× slower than Opera↔Opera on loopback.**
Control-message latency shows the same asymmetry: `send.offer` (offer→accept RTT) is 3.2–3.7 ms
for B↔C but 125–285 ms for Edge-involving connections; `send.ack` is 42–55 ms (B↔C) vs
536–835 ms (Edge-involving). Small control messages being 20–50× slower points at process/thread
scheduling and message-dispatch latency on the Edge side rather than raw SCTP bandwidth —
**[HYPOTHESIS, experiment E2/E3 below]**.

### 3.2 Ruled out by measurement (not bottlenecks)

- **OPFS commit chain**: `worker.hash` ≈ 3 ms, `worker.write` ≈ 2 ms, `worker.flush` ≈ 3–9 ms,
  `worker.map` ≈ 2–3 ms per block; `worker.commitTotal` mean 9–17 ms; total ≈ 7–9 s per client
  over 513 blocks. This **[REFUTES]** the old audit's H1 (per-block `flush()` dominance) and
  H3 (noble block-hash dominance) as explanations of the ~1.1 s/block period.
- **SignalR per-block RPC**: `commit.rpc` / `http.rpc` ≈ 0.7–2.7 ms each. **[REFUTES]** old H4
  as a dominant contributor.
- **HTTP path**: `http.blockHash` ≈ 3 ms, `http.workerCommit` ≈ 15 ms per block; origin pacing
  matches configured limits exactly (UI: 3.1/3.82/3.5 MiB/s vs limits 3.2/4/3.6); lease handover
  gaps 0.01–0.03 s; `repeatedWorkBytes = 0`. The HTTP side is at line rate, as designed.
  **[CONFIRMED — old audit's B3 stands: do not touch the scheduler.]**
- **Sender flow control**: `send.buffered` peaks at 1 114 112 B (= 1 MiB `BUFFER_LIMIT` + one
  64 KiB frame) on every connection including the fast ones — the throttle in `PeerBlocks.ts:89`
  works as designed and is not itself the limiter.

### 3.3 Export tail

`export.totalMs` per client at 2 GiB: solo 53.7 s; swarm A/B/C 61.0/70.0/67.9 s (all three export
concurrently at the end, inflating each other). Decomposition: noble full-file digest ≈ 22.5–24.3 s
(`digestMs`), second full verification pass over the saved file ≈ 22.9–24.9 s (`hashMs`), OPFS read
≈ 1 s, remainder is pipe/write time. Export is a serial tail after the last block arrives: ~8% of
solo time, ~15% of swarm time.

### 3.4 Phase decomposition and speedup arithmetic

```
  0 ─────────── ~204 s ─────────────────── 360–394 s ── 420.8 s
  │  HTTP phase   │  P2P collection tail  │  export+verify
  │  at line rate │  ~160–190 s ← BOTTLENECK │  ~54–70 s
```

- Solo (709 s) is paced-HTTP-bound by construction: 640 s + export.
- In swarm, each client downloads ~1/3 over HTTP (~190–205 s) and ~2/3 (~1.4 GiB) over
  DataChannel. Because Edge-involving connections run at 1.7–5 MiB/s instead of ~36 MiB/s, the P2P
  phase stretches to ~300+ s and is the critical path (A saves last at 420.8 s; A's receipts
  continue until 359.8 s).
- If all connections ran at Opera↔Opera speed, the P2P phase would shrink to ~20–50 s and swarm
  completion would be bounded by max(HTTP share) + export ≈ 260–275 s → speedup ≈ 2.6–2.7×,
  **meeting the 2.3× target**.
- The literal 3× ceiling is not reachable under current limits even with perfect P2P: swarm
  completion is bounded by the slowest client's HTTP share plus the serial export tail (~263 s vs
  the 236 s that 3× would require). Reaching ~3× would additionally need a cheaper export
  (R4 below) or different limits.

## 4. Hypothesis ledger (old audit → current status)

| Old hypothesis | Status after E1 measurement |
| --- | --- |
| H1: per-block `SyncAccessHandle.flush()` dominates | **[REFUTED]** as dominant — mean 3–9 ms; total flush time ≈ 3–5 s per client over the whole run. |
| H2: 64-message-per-block DataChannel overhead | **[PARTIALLY REFUTED]** — Opera↔Opera sustains 36–38 MiB/s with the same 64 KiB framing, so framing alone cannot explain the Edge anomaly. Frame size remains a lever to test (E5). |
| H3: noble JS SHA-256 in worker commit path | **[REFUTED]** for commit (native `crypto.subtle`, ≈3 ms/block). **[CONFIRMED]** for export (~46 s of the ~54–70 s tail is two noble passes over 2 GiB). |
| H4: SignalR per-block RPC | **[REFUTED]** as dominant — 0.7–2.7 ms each. Batching is unnecessary for performance at these rates. |
| H5: React/UI churn per checkpoint | Not directly measured; unlikely to be dominant given §3.2 totals. Low priority. |
| B1: stop-and-wait protocol is the structural bottleneck | **[CONFIRMED as structure]** — one outstanding block per peer; ack sent only after the full commit chain. But the measured ~1.1 s/block period is dominated by **DataChannel transfer on Edge-involving connections**, not by the commit chain. Pipelining (R2) would help only after the Edge anomaly is root-caused or mitigated. |
| Old audit's "~190 s tail = 43% of T₃" | **[CONFIRMED in shape]** — reproduction shows a ~160–190 s P2P collection tail; same conclusion: removing it yields ≈2.6–2.7×. |
| Unexplained: B/C receipt-rate halving after ~200 s | Still open; now merged with the user's new observation (§5). |

## 5. New observation (user-reported during benchmarking)

> While HTTP downloads are active, aggregate P2P throughput ≈ 6.5 MiB/s; once all HTTP downloads
> finish, P2P throughput drops to 1.5–2 MiB/s.

This matches the old audit's "B/C receipt-rate halving after ~200 s" and is consistent with §3.1:
the aggregate is dragged down by the slow Edge-involving connections. Candidate explanations, all
**[HYPOTHESIS]** until measured:

- **H-A (supply-side cascade)**: during the HTTP phase, every client continuously produces fresh
  blocks, keeping offer loops and SCTP send windows warm; after HTTP ends, remaining demand
  concentrates on the slowest links and the fast Opera↔Opera paths go idle (nothing left to send
  that peers don't already have).
- **H-B (browser throttling)**: Edge (or backgrounded Opera windows) throttles timers/message
  dispatch once the page is no longer "busy" — the harness flags disable backgrounding, but
  Edge-specific efficiency features may still engage.
- **H-C (congestion control)**: SCTP/DTLS congestion windows shrink after idle periods and
  ramp slowly on loopback.
- **H-D (Defender/AV)**: real-time scanning of the multi-GB OPFS payload engages mid/late run.

Test: instrument receipt-rate and `bufferedAmount` **as a time series** (not just aggregates) in
the E2/E3 runs and correlate the drop point with (a) HTTP production stopping, (b) browser,
(c) AV activity. If H-A holds, the fix is offer-loop policy, not the transport.

**Resolution (2026-12-09, §10):** H-A **CONFIRMED** — per-connection time series of
`2gib-e1.json` show the fast Opera↔Opera receipts completing their useful work and going quiet
while every Edge-involving stream stays flat; there is no per-connection post-HTTP drop to
explain. H-B **REFUTED** as a window-state effect: foreground/background/minimized/occluded
made no difference in the isolated matrix (§10.1).

## 6. Experiment backlog (prioritized; none of E2+ executed yet)

All experiments reuse `experiments/room/run_ranges_windows.py` and the acceptance methodology in
`docs/ACCEPTANCE.md`. Run 3–5× with fresh profiles; report median + spread.

- **E2 — Browser-swap matrix (decisive for the Edge anomaly).** **Screening phase done
  2026-12-09 via the isolated matrix (§10): slowness follows Edge, not the slot, not the window
  state.** The 2 GiB acceptance runs through the real entry points remain open as the validation
  step.
- **E3 — Edge throttling controls.** Repeat E2(a) with Edge efficiency-mode/sleeping-tabs disabled
  via flags and edge://settings/system (record what was changed), and with process priority pinned
  by the harness. Check whether `dc.assemble` converges to the Opera↔Opera level.
- **E4 — Main-thread vs network split.** Add a `PerformanceObserver` longtask recorder to the
  harness OBSERVE script; compare frame inter-arrival gaps with main-thread busy time on Edge vs
  Opera windows during one minute of a run. Separates transport slowness from dispatch contention.
- **E5 — Frame size and pipelining probe (harness-side only).** Raise `FRAME` toward
  `sctp.maxMessageSize` and/or allow two blocks in flight per connection behind a flag; measure
  `dc.assemble` / `send.ack`. Must not change protocol semantics for acceptance runs. Note
  `PeerConnection.maxMessageSize` falls back to 16 KiB if `rtc.sctp` is unavailable — log the
  negotiated value.
- **E6 — Incremental WASM SHA-256 for export.** Prototype in a scratch page; compare `digestMs` +
  `hashMs` against noble at 2 GiB. Keep double-verification semantics (in-pipe digest + saved-file
  re-hash). Expected cut: ~46 s of hashing → a few seconds.
- **E7 — Memory budget check.** Re-run with `--measure-resources` to record peak RSS per client
  alongside E1 spans (confirms the bounded-memory claim: 4096 samples/category, 1 MiB send limit,
  5 MiB receive guard).
- **E8 — Post-HTTP P2P drop time series (§5).** Time-resolved receipt rate + `bufferedAmount` +
  AV/Defender state; folded into E2/E3 runs to avoid extra 20-minute benchmarks.

## 7. Recommendations (prioritized; none implemented — audit only)

| # | Change | Expected impact | Complexity | Integrity/recovery/memory safety |
| --- | --- | --- | --- | --- |
| R1 | Root-cause the Edge DataChannel anomaly via E2/E3/E4; if browser-specific throttling is confirmed, document it as a measurement-environment constraint and/or neutralize it in the harness (flags/priority), **not** in app code | Up to ≈2.6–2.7× speedup (meets 2.3× target) | Low–medium (experiments only) | None — measurement/harness change |
| R2 | Pipeline the block protocol: bounded window of k blocks in flight per connection, keep per-block SHA-256 verification and ack-after-commit semantics | Recovers ~25% per-connection stop-and-wait loss; matters after R1 | Medium | Window bounded → memory bounded; ack-after-commit preserved |
| R3 | Larger DataChannel frames (up to negotiated `sctp.maxMessageSize`) | Fewer message events; helps if dispatch latency is the cause | Low | No semantic change; frame size already negotiated per peer |
| R4 | Incremental WASM SHA-256 for both export passes (E6) | Cuts ~40 s of the 54–70 s export tail at 2 GiB | Medium | Same verification semantics; memory bounded by chunk size |
| R5 | Serialize/overlap the three concurrent end-of-run exports under CPU contention | Minor; removes export inflation in swarm | Medium | Export still verifies full file before declaring success |

Explicitly do **not** do (carried from the static audit, still valid):
- Do not change the HTTP scheduler or lease sizing — measured at line rate with 0.01 s handover gaps.
- Do not weaken integrity checks for speed. Per-block SHA-256 on P2P receipt, the file-level digest
  comparison, and the read-back verification are acceptance criteria. The only candidate removal is
  the tautological worker re-hash of HTTP-sourced blocks (main thread already hashed with
  `crypto.subtle`; worker re-hashes the same bytes) — deliberate, documented decision if ever made.
- Do not trade away recovery semantics silently. Any batching/flushing change widens a
  crash-consistency window; each must be written into `docs/ARCHITECTURE.md` and re-validated
  against the F9/F16 recovery scenarios before adoption.

## 8. Open items

- ~~Root cause of the Edge DataChannel anomaly (browser vs slot vs AV) undetermined~~
  **Browser factor established (§10): Edge is 4–9× slower than Opera on the same machine with no
  application code involved — in every slot position, every window state, and headless; no Edge
  enterprise policies exist on this host.** The *mechanism inside Edge* is still unidentified;
  next probes: chrome://net-export trace comparison, WFP/Defender network-inspection check,
  alternate Edge build/channel.
- ~~§5 post-HTTP P2P drop unexplained~~ **Resolved: supply-side exhaustion (H-A), §10.2(4).**
- Memory peaks not recorded for any 2 GiB run yet (`--measure-resources` not passed) — E7.
- E1 evidence lives under `experiments/room/.local/` which is **gitignored**; if the evidence must
  survive in git, copy `2gib-e1.json` / `smoke-288.json` to `experiments/room/evidence/`.

## 9. Constraints for any future work (unchanged)

- Preserve protocol semantics, per-block integrity guarantees, journal-first recovery
  (`restore()` semantics), and bounded client memory (1 MiB send limit, 5 MiB receive guard,
  bounded E1 collectors).
- No application-behavior changes until the user approves optimizations based on this audit.
- AGENTS.md rules apply: no fake implementations, E2E acceptance through real entry points,
  no silent decisions, SOLID, one type per `.cs` file, namespaces mirror folders.

## 10. E2 screening — isolated DataChannel matrix (2026-12-09)

Methodology refinement before any further 2 GiB benchmark: built `experiments/webrtc/` — an
isolated in-memory WebRTC DataChannel benchmark (no OPFS, no HTTP source, no SignalR, no
scheduler) plus the Playwright harness `run_dc_matrix.py`. Per directed connection the bench
records: negotiated `sctp.maxMessageSize`, cumulative backpressure wait + drained bytes and
drain rate, frame inter-arrival gaps, event-loop lag, visibility transitions, and ICE routes;
the harness additionally records system available memory, browser-process page faults, and
LLM-process presence. Every slot runs in a fresh profile; window state is controllable per
slot; Edge is rotated through slots by executable combination. Commands: `experiments/webrtc/README.md`.

### 10.1 Screening results (64 MiB per directed connection, one run each, loopback, one PC)

| Configuration | Per-flow send rate | 6-flow aggregate |
| --- | --- | --- |
| S1 Edge×3 | 1.5–3.3 MiB/s | ≈13.6 MiB/s |
| S2 Opera×3 | 10.4–57.2 MiB/s | ≈129 MiB/s |
| S3 Edge in slot A / B / C | Edge flows 1.8–4.9 MiB/s **in every position**; Opera↔Opera 10–31 MiB/s | — |
| S4 Edge×3 minimized / occluded | 1.9–4.8 MiB/s | ≈17.4 / ≈20.5 MiB/s |
| S5 Edge×3 headless | 2.1–4.4 MiB/s | ≈19.4 MiB/s |

The isolated magnitudes match the in-app anomaly (§3.1: Edge-involving 1.7–5.0 MiB/s), so the
bench reproduces the app-level effect without any application code.

### 10.2 Findings

1. **[CONFIRMED — browser factor]** Every connection touching Edge is 4–9× slower than
   Opera↔Opera on the same machine, same flags, with the app entirely absent. The slowness
   follows the Edge executable through all slot rotations, all window states, and headless;
   no Edge enterprise policies exist on this host (HKLM/HKCU checked). This refutes the
   slot/environment/harness explanation and confines the anomaly to Edge itself.
2. **[CONFIRMED — backpressure paces everything]** In every run of every configuration the
   sender's cumulative backpressure wait equals its total transfer time: senders are ~100%
   backpressure-bound. The discriminating metric is the **drain rate** (Edge 1.5–4.8 vs Opera
   10–57 MiB/s), not peak `bufferedAmount` — identical peaks hide different drains.
3. **[MEASURED]** Negotiated `sctp.maxMessageSize` = 262 144 B in both browsers; 64 KiB frames
   sent (same as the app). Event-loop lag p99 ≈ 13 ms is identical across browsers and window
   states — the main thread is not the bottleneck. Edge receivers show occasional multi-second
   frame-delivery stalls (max gap 12–22 s); Opera receivers also show up to ~3 s stalls under
   six-flow contention, so long stalls are not Edge-exclusive — but Edge's **aggregate ceiling**
   (~13–20 MiB/s regardless of how six flows are distributed) is.
4. **[RESOLVED — §5 drop is supply exhaustion]** Per-connection time series of the existing
   2 GiB E1 evidence (`dc.assemble` samples, 20 s bins over arrival timestamps): C←B sustains
   3.8–5.0 MiB/s until ~170 s, decays through ~190 s and **stops entirely at ~188 s**; B←C shows
   the same shape (decaying to 0.4–1.4 MiB/s after ~190 s). All four Edge-involving receipt
   streams stay flat at 1–3 MiB/s for their whole run — there is no post-HTTP per-connection
   drop. The observed "aggregate 6.5 → 1.5–2 MiB/s" is fast Opera↔Opera links finishing their
   useful work while only the slow Edge links remain. H-A confirmed; H-B refuted as a
   window-state effect; no evidence for H-C/H-D (Edge connections are flat from the start).

### 10.3 Consequences for the acceptance plan

- The 2.3× target cannot be met while one of three clients is Edge **and** the Edge anomaly
  persists: the P2P tail is set by the Edge links (~1.5–5 MiB/s). Options to decide (no
  production change made): (a) find and neutralize the Edge mechanism (net-export trace
  comparison, WFP/Defender inspection check, alternate Edge build/channel); (b) run the
  acceptance matrix with three Opera clients as baseline and document Edge as an environment
  constraint; (c) protocol mitigations (pipelining R2, frame size R3) — these treat symptoms
  while the per-flow Edge ceiling remains.
- The post-HTTP aggregate drop no longer motivates any transport change: it is demand-side
  exhaustion, i.e. the system working as designed.

### 10.4 Reproducing the screening

`experiments/webrtc/README.md` lists the S1–S5 commands and controls (fresh profiles, system
memory, page faults, LLM-process presence recorded per run). Evidence JSONs live under
`experiments/webrtc/.local/` (gitignored). The §10.2(4) analysis used the existing
`experiments/room/.local/e1-results/2gib-e1.json` (`dc.assemble` samples per connection label,
20 s bins).