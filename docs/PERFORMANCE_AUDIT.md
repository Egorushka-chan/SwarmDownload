# SwarmDownload Performance Audit — Consolidated Context

Status labels: **[CONFIRMED]** = directly observable in code and/or measured E1 evidence.
**[REFUTED]** = an earlier hypothesis disproved by measurement. **[HYPOTHESIS]** = plausible
mechanism, needs the proposed experiment. This file is the single source of truth for continuing
the audit work in a new session.

**Current status (2026-12-12).** [§19](#19-pre-build-scope-and-acceptance-2026-12-12)
closes the §18.3 pre-build checks. Stock Windows CfT produced DATA and SACK dumps
with file logging and `--v=1`. The patch adds the socket clock, association identity,
timers and congestion state. Chromium has not been built. [§18](#18-follow-up-audit-of-the-measurement-tools-2026-12-12)
still applies to the 16 MiB stall, phase timing and product checks. [§20](#20-six-flow-comparison-across-two-physical-pcs-2026-12-12)
records the first split-host run. The same-build comparison remains open.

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
  state.** Validation step done 2026-12-09: 2 GiB acceptance runs through the real entry points
  with three Opera clients met the 2.3× target (§11); Edge-involving 2 GiB remains blocked by
  the §10 anomaly.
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
- **E6 — Incremental WASM SHA-256 for export.** **Done 2026-12-09 (§12)** — implemented in-app
  (`hash-wasm`, both export passes, semantics preserved); measured export 19.6–25.0 s at 2 GiB,
  was 52.4–60.0 s. The optional SIMD investigation is recorded in §12.1 as not needed for targets.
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
| R4 | Incremental WASM SHA-256 for both export passes (E6) — **done 2026-12-09, §12**: measured export 19.6–25.0 s at 2 GiB (was 52.4–60.0 s); noble removed | Cuts ~40 s of the 54–70 s export tail at 2 GiB — confirmed (~30–38 s cut) | Medium | Same verification semantics; memory bounded by chunk size — confirmed, peak WS also dropped |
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
  enterprise policies exist on this host.** The *mechanism* is still unidentified — and is now
  known to be **shared with Chrome** (§13): both Google-lineage builds ceiling at ≈2.5 MiB/s per
  flow while Opera Neon (same Chromium 158 family) sustains 13–40 MiB/s. The §14 mechanism
  battery **exonerated every transport parameter** (frame size, sender buffer, control-message
  placement — §14.7) and found the anomaly is a **bimodal, setup-time association state** with a
  rare escape variant (§14.5). Next probes (plan item 6): chrome://net-export trace comparison
  between a slow and an escaped association, WFP/Defender network-inspection check,
  alternate Edge/Chrome build or channel.
- ~~§5 post-HTTP P2P drop unexplained~~ **Resolved: supply-side exhaustion (H-A), §10.2(4).**
  Cross-validated live in §11: with all-Opera links there is no post-HTTP phase at all (tail ≈ 0.2 s).
- ~~Memory peaks not recorded for any 2 GiB run yet (`--measure-resources` not passed) — E7.~~
  **Done for the all-Opera runs (§11.1): peak working set 2.14–2.42 GiB per client, system
  available ≥ 37.9 GiB, swap ≤ 173 MiB.** The numeric memory-budget criterion itself remains
  open (no agreed threshold to measure against).
- E1 evidence lives under `experiments/room/.local/` which is **gitignored**. The §11 all-Opera
  evidence is duplicated into git at `experiments/room/evidence/2gib-opera-{screening,repeat}.json`
  (+ `-system.jsonl`); older `2gib-e1.json` / `smoke-288.json` remain gitignored unless copied.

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

## 11. All-Opera 2 GiB validation benchmark (2026-12-09)

Executes §10.3 option (b): validate the architecture against the 2.3× acceptance target with
three Opera clients, independently of the Edge transport anomaly. User-directed; no application
behavior changed (working tree clean apart from measurement-only helpers). Two full `comparison`
runs (swarm then solo) through the real entry points, fresh temp profiles each run.

Method: `run_ranges_windows.py --mode comparison --mib 2048 --limits 3.2 4 3.6
--measure-resources`, all three slots = Opera Neon 141.0.6089.60 (Chromium 158.0.8127.37),
PostgreSQL 17 (Docker, localhost). Unchanged from the original benchmark: deterministic ZIP64
fixture 2 147 483 884 B (SHA-256 `1b250ccddc308ada7c3654f793cabd478b6e792fbee35b458c778c576725dc84`),
block size 4 MiB (513 blocks), per-slot HTTP pacing over loopback, direct WebRTC, protocol and
integrity guarantees. New measurement-only helpers (committed):
`experiments/room/observe_system.py` (system memory/swap/CPU + LLM-process presence every 2 s,
same pattern as the §10 matrix) and `experiments/room/summarize_ranges.py` (report extraction).
Evidence: `experiments/room/.local/e1-results/2gib-opera-{screening,repeat}.json` (+ `.log`,
`.system.jsonl`), duplicated into git under `experiments/room/evidence/`.

### 11.1 Results

| Metric | Screening | Repeat |
| --- | --- | --- |
| Swarm T₃ | 268.865 s | 260.172 s |
| Solo T₁ | 708.896 s | 707.615 s |
| **Speedup T₁/T₃** | **2.637×** | **2.720×** |
| HTTP group end | 208.8 s | 204.5 s |
| Last DataChannel receipt | 209.0 s | 204.7 s |
| Global P2P tail | 0.2 s | 0.2 s |
| Export started (A/B/C) | 208.8 / 209.0 / 209.0 s | 204.7 / 204.5 / 204.7 s |
| Copies saved (A/B/C) | 268.9 / 267.8 / 265.9 s | 260.2 / 259.7 / 259.8 s |
| P2P receipts (A/B/C) | 352 / 324 / 346 | 356 / 321 / 345 |
| Export total (A/B/C) | 60.0 / 58.8 / 56.9 s | 55.5 / 55.1 / 55.1 s |
| Peak working set (A/B/C) | 2.271 / 2.421 / 2.419 GiB | 2.377 / 2.295 / 2.411 GiB |
| Solo peak working set | 2.162 GiB | 2.140 GiB |

Both runs verified: every exported copy equals the expected SHA-256 (independently re-read from
disk by the harness), all receipts' block SHA-256 matched the source, HTTP 206/Content-Range
responses matched assignments, every receipt route `host`↔`host` UDP. HTTP accounting identical
in both runs and to the original benchmark: 97 work requests, 2 139 095 276 B, `repeatedWorkBytes = 0`;
6 control requests, 25 165 824 B (16 777 216 B mandatory re-checks). Solo: 103 work requests,
0 repeated bytes.

Per-connection DataChannel (`dc.assemble`, exact bytes/total time; six flows concurrent with HTTP):

| Connection | Screening n / rate | Repeat n / rate |
| --- | --- | --- |
| A←B | 189 / 25.9 MiB/s | 192 / 23.5 MiB/s |
| A←C | 163 / 22.0 MiB/s | 164 / 22.1 MiB/s |
| B←A | 159 / 25.0 MiB/s | 155 / 23.1 MiB/s |
| B←C | 165 / 22.9 MiB/s | 166 / 23.3 MiB/s |
| C←A | 151 / 20.7 MiB/s | 154 / 24.4 MiB/s |
| C←B | 195 / 26.8 MiB/s | 191 / 24.7 MiB/s |

Control plane: `send.offer` 5.6–10.9 ms, `send.ack` 44.6–65.5 ms, `send.buffered` peaks at
1 114 112 B (= 1 MiB limit + one frame) on every connection. Commit chain (`worker.commitTotal`)
mean 9.2–19.2 ms, n = 513 per client — matches §3.2, not a bottleneck. Export decomposition
unchanged in shape: noble in-pipe digest ≈ 23 s + saved-file re-hash ≈ 23 s dominate the 55–60 s tail.

### 11.2 Findings

1. **[CONFIRMED — acceptance target met without Edge]** Speedup 2.637× and 2.720× ≥ 2.3×, in the
   2.6–2.7× band §3.4 predicted for all-Opera links. Swarm completion is bounded by the slowest
   HTTP share (A, ~203–209 s) plus the serial export tail — exactly the modeled arithmetic.
2. **[CONFIRMED — P2P collection tail eliminated]** Global tail between the last HTTP work byte
   and the last receipt is ~0.2 s (was ~160–190 s with Edge in the room). Per-client tails are
   −1.2…6.3 s: during the HTTP phase receivers keep up with block production at 20.7–26.8 MiB/s
   per connection, so P2P demand is satisfied before HTTP production stops. This validates the
   §10.2(4) supply-exhaustion model — with all links fast there is no post-HTTP phase at all.
3. **[MEASURED]** Uniform connection quality: all six directed flows within 20.7–26.8 MiB/s
   under concurrent HTTP+P2P load (vs 36–38 MiB/s idle single-flow Opera↔Opera, §10.2(3));
   the spread is load contention, not a per-link ceiling. Throughput is far above demand at
   2 GiB scale.
4. **[MEASURED — E7 memory]** Peak working set 2.14–2.42 GiB per client at ~0.54 s sampling
   (working set double-counts shared pages; same method as the original benchmark's
   1.655–2.344 GiB). System pressure negligible: available memory never below 37.9 GiB
   (≤41.4% used), swap ≤173 MiB. Bounded-memory design holds on the whole path (1 MiB send cap,
   5 MiB receive guard, bounded E1 collectors). The numeric memory-budget criterion remains open
   (no agreed threshold).
5. **[MEASURED — LLM activity]** Zero processes matching the §10 LLM pattern
   (`lm studio|ollama|llama.exe|lmstudio`) in 1 042 samples across both runs.
6. **Reproducibility**: speedup spread 2.637–2.720× (0.083), swarm 260–269 s, solo
   707.6–708.9 s, per-connection rates within ±2.1 MiB/s, export tails 55–60 s, identical HTTP
   accounting. Two runs are sufficient to establish the ≥2.3× result given both runs clear the
   target with ≥0.3× margin.
7. **Ceiling note**: with the current export tail, all-Opera completion ≥ slowest HTTP share +
   ~52 s ≈ 255 s → ceiling ≈ 2.78×. The literal 3× still requires R4 (cheaper export) or
   different limits; R1/R2/R3 (Edge root-cause, pipelining, frame size) are not needed for the
   2.3× target on this topology.

Caveats: (a) the block-map UI capture (harness pagination of `· HTTP` cells) recorded only 92 of
B's 189 HTTP blocks in the screening run and 1 of 103 in the repeat solo — harness capture
artifacts; authoritative accounting is the source log plus receipts and independent digests, all
of which are complete and verified. (b) The 2 GiB benchmark remains blocked for Edge-involving
combinations by the §10 anomaly; option (a) (Edge mechanism) investigations are still open and
unscheduled. (c) Evidence is duplicated into git under `experiments/room/evidence/`
(`2gib-opera-{screening,repeat}.json` + `-system.jsonl`); the same files plus console logs stay
under gitignored `.local/e1-results/`.

## 12. Export hashing migrated to streaming WASM SHA-256 (2026-12-09)

User-approved optimization (R4 / E6 from §6–§7). No verification semantics changed: the export
still computes an in-pipe digest while writing and independently re-hashes the saved file, both
chunked and memory-bounded. Only the hashing engine changed: the two export passes in
`opfs.worker.ts` now use incremental WASM SHA-256 (`src/client/src/blocks/streamHash.ts`,
`hash-wasm@4.13.0`) instead of `@noble/hashes`; `@noble/hashes` was removed from the client
dependencies. Per-block hashing stays on native `crypto.subtle` (≈3 ms/block, unchanged). Worker
bundle grew 10.7 → 23.7 kB (inlined WASM); digest verified against an independent SHA-256
implementation before the E2E run.

E2E validation through the real entry points (three Opera Neon clients, 2 GiB fixture, all
integrity checks green: independent disk digests, per-receipt block hashes, reference compare,
read-back verification, `repeatedWorkBytes = 0`, routes `host`↔`host` UDP). Evidence:
`experiments/room/.local/e1-results/2gib-opera-fast.json`, duplicated to
`experiments/room/evidence/` (+ `-system.jsonl`).

### 12.1 Export decomposition, before → after (2 GiB)

| Metric | Before (noble, §11) | After (WASM) |
| --- | --- | --- |
| In-pipe digest `digestMs` | 22.5–23.3 s | 5.5–5.7 s |
| Saved-file re-hash `hashMs` | 21.9–24.1 s | 5.6–6.2 s |
| Export total, solo | 52.4 s | 19.6 s |
| Export total, swarm A/B/C | 60.0 / 58.8 / 56.9 s | 25.0 / 23.9 / 21.7 s |
| Peak working set, solo | 2.140–2.162 GiB | 1.474 GiB |
| Peak working set, swarm A/B/C | 2.271–2.421 GiB | 1.549–1.584 GiB |

The effective update rate is ≈380–400 MB/s per pass — 4× noble's ≈95 MB/s and well below the
vendor's SIMD figures; the SIMD module likely did not engage. Chasing it is optional: the export
tail is no longer dominant, and remaining export time is dominated by the 2 GiB file write plus
OPFS read (`pipeMs` − `digestMs` ≈ 10.5–13.7 s, `readMs` ≈ 0.5 s), which hashing cannot remove.
The lower peak working set suggests noble's JS buffers were also a memory contributor.

### 12.2 Fast routine test profile (user decision)

Routine speedup tests now run the 2 GiB fixture with doubled source limits 6.4/8/7.2 MiB/s
(user-selected option; keeps 513 blocks, multi-GiB OPFS and export passes, and the memory check
in every routine test). Acceptance-grade runs keep 3.2/4/3.6 MiB/s; the §11 records (2.637× /
2.720×) remain the acceptance baseline. Documented in `experiments/room/README.md`.

Fast-profile validation run: swarm 131.004 s, solo 353.301 s (HTTP end 333.7 s + export
19.6 s) → **speedup 2.697×** ≥ 2.3×. HTTP group end 105.8 s, global P2P tail 0.2 s, per-connection
24.8–28.0 MiB/s, commit chain mean 9.2–11.7 ms, peak working set 1.47–1.58 GiB per client,
system available ≥ 38.7 GiB, swap ≤ 165 MiB, zero LLM processes in 261 samples. Solo test time
target ≈5 min: measured 5 min 53 s (2× faster than the 708.9 s baseline); residual time is
paced HTTP (333.7 s vs 320 s theoretical — control re-checks and block-boundary pacing) plus a
19.6 s export.

## 13. Cross-browser screening — Chrome added (2026-12-09)

Question: is the DataChannel bottleneck Edge-specific or does Chrome share it? Chrome
158.0.8127.108 was installed on the host. Bench tooling extended (measurement-only, no app
changes): `bench.html` gained a control-message RTT probe — a dedicated tiny DataChannel per
pair, 16-byte ping/pong every 250 ms in both directions, mirroring the app's
`send.offer`/`send.ack` dispatch path under bulk contention — and `experiments/webrtc/
summarize_dc.py` summarizes per-browser-pair medians. All bulk parameters identical to §10
(64 MiB per directed flow, 64 KiB frames, 1 MiB high-water, backgrounding-suppression flags,
fresh profiles, slot A foreground). 6 configurations × 2 repeats = 12 sequential runs on an
idle machine (Docker stopped, zero LLM processes, ≥ 41.5 GiB available throughout). Evidence:
`experiments/webrtc/.local/cross-*.json`.

### 13.1 Uniform triples (2 runs each)

| Browser | Per-flow send rates | Aggregate | Completion | ctl RTT p50 | recv gap p50 |
| --- | --- | --- | --- | --- | --- |
| Edge ×3 | 1.41–4.00 MiB/s | ≈13–15 MiB/s | 32.7 / 45.3 s | 320–1900 ms | 8–13 ms |
| Chrome ×3 | 1.39–4.41 MiB/s | ≈12–15 MiB/s | 44.2 / 46.2 s | 152–8544 ms | 10–12 ms |
| Opera ×3 | 7.50–40.52 MiB/s | ≈81–113 MiB/s | 8.5 / 6.1 s | 0.4–22 ms | 1–3 ms |

### 13.2 Slot rotations — Latin square (E,C,O), (C,O,E), (O,E,C), 2 repeats

Every browser occupied every slot once; no slot effect. Flows grouped by **sender** browser
across all six runs:

| Sender | Flows into | Range | Median |
| --- | --- | --- | --- |
| Opera | Edge / Chrome | 6.2–10.4 MiB/s | ≈8.6 MiB/s |
| Edge | Opera / Chrome | 1.5–4.6 MiB/s | ≈2.2 MiB/s |
| Chrome | Opera / Edge | 1.7–3.7 MiB/s | ≈2.4 MiB/s |

Pooled unordered-pair medians: Edge↔Chrome 2.20, Chrome↔Opera 4.97, Edge↔Opera 5.50 MiB/s.
Edge↔Chrome is slow in **both** directions — the two slow builds do not complement each other.

### 13.3 Findings

1. **[CONFIRMED — not Edge-specific]** Chrome×3 reproduces the Edge×3 ceiling almost exactly
   (per-flow 1.39–4.41 vs 1.41–4.00 MiB/s, completion 44–46 s vs 33–45 s) while Opera×3
   completes 6–9 s at 7.5–40.5 MiB/s per flow. The anomaly is shared by the two Google-lineage
   builds and absent in Opera Neon — the **same Chromium 158 engine family** (158.0.8127.37).
   This is a build/config difference between browser distributions, not Chromium-at-large, not
   an engine-version effect, and not the slot or window state.
2. **[CONFIRMED — sender-side]** Every slow flow is ~100% sender-backpressure-bound
   (cumulative backpressure wait ≈ transfer duration, ≈107 waits per 64 MiB = one per 1 MiB
   high-water cycle — §10.2(2) holds). In mixed runs the rate follows the **sender's** browser
   build (medians above). This refines §10's "slowness follows Edge": it follows the sending
   browser's build.
3. **[MEASURED — control-message latency]** The new probe reproduces the app-level signature in
   isolation, for both slow builds: Opera pairs 0.4–22 ms p50; Edge pairs 320–1900 ms p50;
   Chrome pairs 152–8544 ms p50, with tails to 20–32 s. Small-message dispatch under bulk load
   is 20–400× worse on Edge/Chrome — matching and exceeding the room-level
   `send.offer`/`send.ack` asymmetry (125–835 ms).
4. **[CONFIRMED — main thread exonerated again]** Event-loop lag p99 ≈ 13 ms in every browser,
   every run. The bottleneck lives in the browser network stack / process scheduling, not page
   execution.
5. Controls: negotiated `sctp.maxMessageSize` = 262 144 everywhere; routes `host`/UDP; LLM
   processes absent; system memory pressure absent.

### 13.4 Consequences

- **Chrome is not a workaround**: a Chrome-based room inherits the same ≈2.5 MiB/s
  per-connection ceiling; the 2.3× target would fail exactly as it does with Edge (§3.1).
- All-Opera remains the only fast topology on this PC; the §11 records (2.637×/2.720×) stand.
- The mechanism search now has two slow builds (Edge, Chrome) and one fast build (Opera Neon)
  on identical hardware to diff; the §10.3(a) probes (net-export trace comparison,
  WFP/Defender inspection, alternate channels) apply to both slow browsers.
- No production code changed in this step.

## 14. Mechanism battery — flow / buffer / frame / control axes (2026-12-09)

User-directed battery (§13 follow-up): identify whether the ceiling is per connection, per
process, or shared; sweep sender buffers and message sizes; attribute control-message
behavior; collect transport stats and build configs. Measurement-only: no production code,
protocol semantics, or integrity guarantees touched; isolated temp profiles, persistent
browser/OS settings untouched. Bench extensions: `--directions` (true 1-/2-/6-flow
topologies), `--ctl-mode separate|shared|off` plus `--ctl-pings both|sender|receiver`
(ping-source attribution), `--frame`, `--high-water`, `--allow-timeout` (capture stall
evidence instead of aborting), a build-agnostic `getStats` poller, browser command-line
capture, and `experiments/webrtc/analyze_mechanism.py` (per-config lines + per-tag medians +
drain-shape signature from the 100 ms `bufferedAmount` series). Machine idle, fresh profiles,
slot A foreground, 64 MiB per directed flow, 2 repeats per config unless stated. Evidence:
`experiments/webrtc/.local/cross-m*.json`, duplicated under `experiments/webrtc/evidence/`.

### 14.1 Flow scaling [MEASURED]

| Topology | Edge per-flow (median) | Edge aggregate | Opera per-flow | Opera aggregate |
| --- | --- | --- | --- | --- |
| 1 flow (`A=B`) | 6.2 MiB/s | 6.2 | 16.8 | 16.8 |
| 2 flows (`A=B,C`) | 8.0 | ≈16 | 21.4 | ≈43 |
| 6 flows (mesh) | 2.8 | ≈11 (34 s) | 18.3 | ≈50–71 (5.4–7.6 s) |

Neither a fixed per-connection cap nor a fixed per-process budget: Edge's per-flow rate
*drops* 6.2 → 2.8 as associations are added while the aggregate saturates ≈11–13 MiB/s
(matches the §13 all-Edge room aggregates); Opera scales near-linearly. Control RTT degrades
with mesh contention on both builds (Opera p50 up to 22 ms; Edge 0.6–14 s with 20–32 s tails
in slow-mode meshes).

### 14.2 Sender buffer sweep [MEASURED]

**Evidence correction (§18.2).** In both 16 MiB shape runs the sender buffer reached zero.
The transfer timed out after delivering 16 of 64 MiB. The reason remains open.

Single flow, `--high-water` 0.25 / 1 / 4 / 8 MiB: Edge 4.9–6.4 MiB/s, Opera 17.8–21.7 MiB/s —
flat within noise on both builds, while threshold-event count varies 14 ↔ 340 per 64 MiB.
Threshold-event overhead is ruled out; 4–8 MiB buffers slightly *degrade* Edge (4.9–5.5).

**16 MiB high-water mark = timeout in both builds** (Edge ×3 timeouts + 1 shape
capture; Opera ×1 timeout + 1 shape capture; `--allow-timeout`): the sender enqueues 16 MiB
within the first second; the receiver receives all 16 MiB in ≈4 s (4.2–4.5 MiB/s during the
flush); then zero progress for the remaining ≈370 s. The wire is idle, the ctl channel stays
healthy (RTT p50 0.3–0.4 ms, n≈1516 of 1516 expected), event loop p99 ≈13 ms — yet the
sender loop remains incomplete. The cause of the incomplete send needs a repeat that records
exceptions and low-water events (§18.2). The app's `BUFFER_LIMIT` is 1 MiB.

### 14.3 Frame size sweep [MEASURED — interim claim retracted]

16 / 64 / 128 / 256 KiB (256 KiB = negotiated `sctp.maxMessageSize`), single flow: Opera
16.0–22.4 MiB/s (mild monotonic gain); **Edge slow mode 5.9–7.6 MiB/s at every size
including 256 KiB** (256 KiB ×6 runs: 6.11–6.23; off-ping ×2: 5.89–5.98; 6-flow mesh with
256 KiB: 39.5–43.2 s vs 32.7–35.5 s at 64 KiB — no gain). The interim "256 KiB cliff ×2.7"
reading was an escape-mode artifact (§14.5), not a frame-size effect. Retracted.

### 14.4 Control-message placement [MEASURED]

Ping presence and placement do not move bulk throughput: ctl off / sender-only / receiver-only
(separate channel) / shared (interleaved into the bulk stream) × frame 64/256 KiB — all slow
(5.6–6.4 MiB/s, 26 runs across 10 configs after the early batches). The receiver-ping "poison"
hypothesis is dead; sender pings on a separate channel don't help. In slow single-flow mode the
separate-channel ctl RTT is ≈150 ms p50 regardless of placement — at 1 MiB high-water this
equals one buffer-drain time (≈1 MiB / 6 MiB/s), i.e. control latency there is mostly queueing
behind bulk, not a separate defect (hw 0.25 MiB → ctl p50 ≈51 ms, same rate).

### 14.5 Escape mode [MEASURED — reproducibility counts]

Census over **46 Edge single-flow runs across 14 configurations**: 42 runs in the slow mode
(4.92–7.58 MiB/s), 4 escapes at 14.35 / 15.72 / 17.48 / 19.22 MiB/s. Escapes are fast for the
whole transfer (first half ≈ second half: 12.3–15.9 MiB/s) — the mode is fixed at association
setup, not switched mid-transfer. Escaped runs also show ctl RTT p50 12–18 ms instead of
≈150 ms: the bulk ceiling and the §13.3(3) control-latency anomaly are one bimodal phenomenon.
Mesh counterpart: `m4-e-shared6` escaped twice (completion 9.6/10.5 s, aggregate ≈36–40 MiB/s)
vs ≈11 MiB/s in all slow meshes.

Reproducibility: **every escape occurred in the two early batches** (m3-e-fr262144 ×2,
m4-e-shared ×2); the immediate re-runs of the same configs — shared ×8 total (m4c ×6 + m4b ×2),
fr256+both ×6 total (m4c ×4), 6-flow shared ×4 — produced **zero escapes** (26/26 slow across
three later sessions). The two apparent "interventions" (in-stream pings; 256 KiB frames with
bidirectional pings) that showed ×2.7 at n=2 in the first battery are escape artifacts at this
sample size. No tested configuration induces the fast mode on demand. The clustering of escapes
in one early time window (then ~40 min of continuous slow runs) suggests a host-level state
window rather than per-association chance — unverified.

### 14.6 Transport stats and build configs [MEASURED — negative result]

`getStats()` exposes **no SCTP congestion signals on any build** (no `sctp-transport` rows; no
`congestionWindow`/`smoothedRoundTripTime` fields anywhere; row-type census identical across
Edge/Opera: certificate, candidate-pair, data-channel, local/remote-candidate, peer-connection,
transport). `currentRoundTripTime` = 0 (loopback). The mode switch is therefore invisible to
the stats API — in-run detection would need an active probe (ctl-RTT pattern). Browser command
lines are recorded per run; harness-controlled flags are identical across builds; builds differ
in Chromium revision (Edge 158.0.4370.61 @933a6f1, Opera Neon 141.0.6089.60 / Chromium
158.0.8127.37 @b8c2be8).

### 14.7 Findings vs hypotheses

Measured (high confidence):
1. The Edge slow mode is invariant to every tested transport parameter: flow count (per-flow),
   sender buffer 0.25–8 MiB, frame 16–256 KiB, ping placement on/off/separate/shared.
2. A rare escape mode (≈3× bulk, ≈10× lower ctl RTT) exists, is fixed at setup, appeared only
   in one early time window (4/46 runs, 0/26 afterwards).
3. Control latency and bulk throughput flip together — one phenomenon, not two.
4. The 16 MiB high-water probes time out on both builds with incomplete sends (§18.2).
5. Opera Neon is insensitive to every axis tested (17.8–22.4 MiB/s single flow throughout).
6. Main thread exonerated in every run of every battery (event-loop lag p99 ≈13 ms).

Hypotheses (explicitly NOT established):
- **H1 (mode-at-setup)**: a per-association state in the Google-lineage builds' SCTP/data-
  channel path (congestion-controller or ACK-cadence variant, or a slower queueing path in the
  network service) selected during establishment; escapes are setups that land in the fast
  variant. Consistent with whole-run-fast shape, ctl/bulk co-bimodality, and config
  invariance. Unverified.
- **H2 (host-level differential)**: a Windows-level gate (network filtering/inspection,
  scheduling) treating browser processes/ports differently, active in time windows — would
  explain the temporal clustering of escapes. Untested; this is the target of the §10.3(a)/6
  probes: `chrome://net-export` trace comparison between a slow and an escaped association,
  netsh/WFP capture, Defender network-inspection check, alternate Edge/Chrome channel builds.
- **H3 (sender-queue accounting deadlock)**: the 16 MiB stall is a libwebrtc/dcSCTP-common
  queue-accounting or cwnd-recovery defect (build-independent). Consistent with identical
  behavior on both builds; unverified.

### 14.8 Consequences

- **No app-side transport tuning can fix Edge/Chrome rooms on this host.** Frame size, sender
  buffer, and keepalive/ctl placement are all proven inert (14 configs, 46+ single-flow runs).
  The production choices (`FRAME = 64 KiB`, control on separate channels, `BUFFER_LIMIT`
  1 MiB) are exonerated as causes of the anomaly.
- All-Opera remains the only fast topology; §11 acceptance records stand; mixed-browser rooms
  stay blocked by the browser factor (§13.4).
- The 16 MiB high-water configuration timed out on this bench. Resolve that failure before
  evaluating higher thresholds (§18.2).
- Mechanism search proceeds to plan item 6 (network traces, Windows network-filtering
  diagnostics, alternate builds) with a sharper target: a setup-time, per-association,
  host-influenceable mode with a measurable signature (ctl RTT p50 ≤18 ms vs ≥150 ms at the
  first probes).
- No production code changed in this step.

### 15. Interface matrix, tunnel chronology, packet-level net-log (2026-12-09)

#### 15.1 P1 interface matrix [MEASURED]

Single flow A=B, 16 MiB, 2 repeats per config (`run_iface_matrix.ps1`, evidence
`evidence/iface-*.json`):

- All passive runs (Opera / Edge / mixed) bound the association to **pritunl0**
  (10.10.67.251 → 10.10.67.251): 5.69–8.29 MiB/s.
- Both-peers-forced runs: **only the pritunl0 filter yields associations** — forced
  wifi / radmin / defswitch / wsl all time out. Chromium gathers usable host candidates on
  pritunl0 only; the other IPv4 interfaces are excluded during gathering (reason unknown).
- On the identical binding the builds **do not differ**: forced-pritunl Opera 5.5–6.8 ≈
  Edge 5.8–6.1 ≈ mixed 6.78–6.79 MiB/s.
- Conclusion: which interface ICE binds to sets the speed class; the browser build does not
  matter at a fixed binding. The battery-era "browser factor" is a consequence of changed
  interface sets / binding, not of the binary.

#### 15.2 Tunnel chronology [MEASURED]

`C:\ProgramData\Pritunl\pritunl-client.log` and `%APPDATA%\pritunl\pritunl.log` freeze at
13:40:05–13:40:08: the WireGuard tunnel came up at 13:40:08 and has logged **no event since**
(keepalive every 30 s produces no log lines; no reconnects around 16:08 or 17:0x). The
battery-era runs (15:41–16:49) and all of today's runs share the same tunnel-up state; the
morning screening ran with the tunnel down. Tunnel state therefore cannot explain Opera
15–24 → 5.7–8.3 MiB/s on the same binding.

#### 15.3 Harness flags exonerated [MEASURED]

`nl-opera-mdns` (battery-era flag set: mDNS hiding, no `--real-ips`) produced 4.0–4.8 MiB/s —
the same slow state as the `--real-ips` runs. The only functional difference between today's
harness and the battery-era harness cannot explain the era delta. Evidence:
`evidence/nl-opera-mdns.json`.

#### 15.4 NetLog packet-level picture [MEASURED]

Per-socket UDP events from Chromium net-log dumps (`run_netlog.ps1` → `.local/netlog/*.json`,
analyzed by `analyze_netlog.py`; bulk packets ≥512 B, 100 ms bins):

- **Edge 158.0.4370.61 sender: steady pacing.** 0.48–0.72 MiB per 100 ms bin (≈5–7 MiB/s on
  the wire) for the whole transfer, inter-packet gaps p50 0 / p99 1 ms, one ≈1.0 s stall per
  run. Bulk window 16.66 MiB in 4.57 s = 3.65 MiB/s including the stall.
- **Opera Neon sender (both flag sets): bursts + dead stalls.** Bursts of 2.2–5.05 MiB per
  100 ms bin (≈20–50 MiB/s on the wire) separated by multi-second gaps with zero packets
  (r1: 16.63 MiB delivered in ~6 bursts ≈ 0.9 s of wire time inside a 4.12 s window;
  receiver gap p50 1.1–1.7 ms, p99 ≈ 415–426 ms, max ≈ 437–453 ms).
- **Sender and receiver byte counts match 1:1** in every run (no loss, no reordering); the
  receiver's 100 ms bin profile mirrors the sender's exactly, so the receiver-side ~420 ms
  gaps are the sender's stall phases arriving over the wire.
- Every sender shows exactly one ≈1030–1044 ms stall (all six senders: 1032–1044 ms) —
  timer-like, position varies; consistent with a one-shot dcSCTP T1-init/T1-cookie
  retransmit (1000 ms default), not the
  dominant cost.
- The loopback path demonstrably carries ≥40 MiB/s bursts today. The low averages are
  **sender-gated** (Opera: dead-air stalls; Edge: steady pacing at ≈6.5 MiB/s), not
  wire-limited. In the battery era Opera ran the same bursty profile with gapMax 0.0, i.e.
  stalls eliminated; today stalls dominate. The variable is host state, still unidentified
  (HWiNFO question open, §15.8).

#### 15.5 CfT revision bisection [MEASURED]

64 MiB single-flow A=B at 18:40–18:42 (`run_cft.ps1`; evidence `evidence/cft36.json`,
`evidence/cft107.json`, `evidence/cft-ref-opera.json`, `evidence/cft-ref-edge.json`):

| run | rate r1/r2 | ctl RTT p50 r1/r2 | recv gap p50 r1/r2 |
|---|---|---|---|
| CfT 158.0.8127.36 | 6.84 / 6.67 MiB/s | 142 / 147 ms | 9.1 / 9.4 ms |
| CfT 158.0.8127.107 | 6.36 / 6.44 MiB/s | 160 / 146 ms | 10.3 / 10.0 ms |
| Opera Neon 141 (ref) | **18.55 / 18.38 MiB/s** | **0.5 / 0.4 ms** | 1.4 / 1.0 ms |
| Edge 158 (ref) | 5.84 / 6.36 MiB/s | 165 / 190 ms | 11.3 / 10.3 ms |

- Both Google builds run the slow mode with the standard Google signature (ctl p50 ≈150 ms,
  recv gap p50 ≈10 ms): **no revision regression between .36 and .107** — the battery-era
  browser factor is not a code change on the Google branch 158.0.8127.
- Surprise: stock Opera escaped 2/2 at 18:41 — its first fast runs since the battery era,
  minutes after 8 slow runs (18:29–18:38).

#### 15.6 Binary-location test [MEASURED]

`run_binary_location.ps1` at 18:45–18:47 (evidence `evidence/opera-copy.json`,
`evidence/opera-stock-ctl.json`, `evidence/edge-ctl.json`, `evidence/chrome-as-opera.json`):

- **opera-copy** — installed Opera dir copied to `.local`, launched from there (same bytes,
  different path): 16.49 / 20.48 MiB/s, ctl p50 7.4 / 0.5 ms → **fast**.
- **opera-stock-ctl** (same minutes): 20.33 MiB/s → fast. **edge-ctl**: 6.51 MiB/s → slow.
- **chrome-as-opera** — CfT chrome.exe copied to `opera.exe` in its own dir: 6.19 / 6.61
  MiB/s, ctl p50 ≈150 ms → **slow**.

The fast mode **follows the binary content** (hash/signature): not the install path
(opera-copy fast) and not the image name (chrome-as-opera slow). Either the behavior is
code-intrinsic to Opera's build, or a host verdict keys on binary content (e.g. Defender
reputation by hash). Path- and name-keyed host filtering are ruled out.

#### 15.7 The fast window closes [MEASURED]

- Opera state timeline (identical harness all day): slow 18:29–18:38 (8 runs, 4.0–7.6 MiB/s)
  → **fast 18:41–18:46** (5/5 runs, 16.5–20.5 MiB/s) → slow again 18:48–18:50 (4 runs,
  4.3–6.6 MiB/s). Edge slow in every run today.
- The fast window lasted ~5–7 min (vs ~70 min in the battery era). Defender operational,
  System and Application logs contain **no event at either boundary**; IsolatedUserMode
  trustlet events merely track browser launches. The flip is OS-silent.
- The net-log rerun (18:48–18:50) missed the window and re-confirmed the slow-state packet
  profile of §15.4 exactly. The packet-level profile of the fast mode remains unmeasured
  (analysis of both slow generations: `evidence/netlog-analysis.txt`).

#### 15.8 Where the mechanism search stands [ANALYSIS]

Established today:
1. The interface ICE binds to sets the speed class; at a fixed binding the builds do not
   differ (15.1). Chromium gathers host candidates on pritunl0 only.
2. The slow mode's cost is sender-side: Opera stops writing for 0.4–1 s stretches between
   20–50 MiB/s bursts; Google builds pace steadily at ≈6.5 MiB/s. Zero packet loss, bytes
   1:1, receiver gaps are the sender's stalls (15.4).
3. The fast mode follows binary content — not path, not name — and is not a Google revision
   regression (15.5, 15.6).
4. The mode flips per binary over time with OS-silent boundaries; today's Opera window was
   ~5–7 min (15.7).

Leading hypotheses (explicitly NOT established):
- **H-A (host verdict keyed by binary content)**: a Windows-level per-binary network verdict
  (e.g. Defender cloud reputation by hash) toggles silently. Explains content-following,
  temporal windows, and OS-silent flips. Weakness: §15.4 shows the sender's UDP writes stop
  while nothing is lost in flight — pure in-flight wire filtering is not what we observe.
- **H-B (in-binary SCTP regime with host bias)**: at association setup dcSCTP lands either
  in a healthy-cwnd regime (fast) or a collapsed-cwnd/RTO-backoff regime (slow); the binary
  sets the odds (Opera's build differs from Google's), the host state biases the outcome
  (explains windows). Fits the one-shot ≈1.03–1.07 s stall per sender and the ≈400 ms stall
  quantization (RTO-scale timers); ctl p99 stalls of 1.9–3.2 s fit retransmit retries.

Agreed next steps (user-approved 2026-12-09):
- **Watchdog with net-log on EVERY probe** (user decision: the mode is fixed at association
  setup, so a capture started after a fast probe may lose the state). `run_fast_watchdog.ps1`
  probes Opera every ~90 s (16 MiB single flow, net-log always on), deletes slow artifacts,
  keeps fast ones, and runs two confirmation runs on detection to test whether the fast
  state persists across new associations.
- **P3 extended beyond `netsh wfp show state`** (user decision: static filter lists do not
  reveal dynamic decisions of third-party drivers): `run_p3_wfp.ps1` runs live
  `netsh wfp capture start/stop` around the probe window plus state/filter snapshots and
  Defender NIS status; needs elevation (auto-UAC).
- **ICE RTT vs application RTT separation** (user decision): `getStats()`
  `RTCIceCandidatePairStats.currentRoundTripTime` is recorded per run already
  (`dumps.*.route[]` and `statsSeries`); it is now printed in the summary line as
  `ice crt` next to `ctl rtt` so ICE-path latency and SCTP/application-side latency can be
  told apart. §14.6 measured `currentRoundTripTime = 0` on loopback — if that holds in both
  modes while ctl RTT flips 0.5 ms ↔ 150 ms, the anomaly is confirmed to live above ICE.
- **Search focus: SCTP / Chromium internal state** (user decision). Added
  `stall_acks()` to `analyze_netlog.py`: on the sender's socket, recv events are the peer's
  SACK stream; for each send-side stall >= 200 ms it reports whether ACKs kept arriving.
  "Feedback present but sender refuses to send" pins the stall inside the SCTP sender
  regime (H-B); "zero ACKs" points at the peer/wire instead.

#### 15.9 Fast-mode profile captured; per-association draw, not a window (2026-12-09 evening)

- Watchdog (16 MiB probes every ≈90 s, net-log on every probe): 30 slow probes 19:02–19:45
  (3.9–8.0 MiB/s), then **wd-31 at 19:47:05 = 35.22 MiB/s** — net-log kept; confirmations
  13 s / 27 s later: 7.71 / 4.81 MiB/s (slow).
- The fast state therefore does not persist as a window: each association's setup draws the
  mode independently, and "eras" are periods of elevated draw odds (battery era ≈70 min at
  p≈1; five consecutive fast at 18:41–18:46; 1/31 at 19:02–19:47). This refines §14.5's
  window model.
- First packet-level profile of the fast mode (`evidence/fast-mode-netlog-analysis.txt`):
  the same 20–50 MiB/s burst cadence as slow Opera, but **no dead-air stalls** — only the
  one-shot ≈1 s stall. The slow mode's entire rate loss is explained by recurring ≥200 ms
  write stalls (9 in a 16 MiB run) that the fast draw avoids.
- ACKs arrive during every stall in every run (0 stalls with zero ACKs): the SCTP sender
  holds back despite receiver feedback — the mechanism is inside the sender's SCTP regime
  (H-B), not the wire, not the receiver.
- Cross-binary check 2 min after the fast draw (evidence `evidence/xfast-*.json`): Edge
  4.39 MiB/s but with Opera-style 413 ms receiver gaps and ctl p50 22–31 ms; CfT .107
  6.49 MiB/s with **ctl p50 0.5 ms (was ≈150 ms all day)**; Opera slow again. The host
  state visibly re-rolled around 19:47: the Google ctl ≈150 ms anomaly vanished right
  after the Opera fast draw — ctl signatures are host-state-dependent, not binary-fixed.
- ICE separation (user-requested): `ice crt = 0.0 ms` in every run of every mode while ctl
  p50 flips 0.4 ↔ 150 ms — the ctl anomaly lives above ICE, in the SCTP/application path.
- P3 WFP capture: the harness hung on the capture-start pipeline (fixed in
  `run_p3_wfp.ps1` — Start-Process fire-and-forget); the session is being stopped manually.
  If it stayed alive from 19:07:50, the capture covers the 19:47:05 fast event; analysis
  pending the .cab.

Evidence: `evidence/wd-31-fast.json`, `evidence/wd-31-c1.json`, `evidence/wd-31-c2.json`,
`evidence/xfast-*.json`, `evidence/fast-mode-netlog-analysis.txt`; watchdog log and kept
net-log dumps in `.local/watchdog/` (gitignored).

#### 15.10 P3 executed: WFP capture covered a fast draw — zero drops on probe flows (2026-12-09 evening)

Setup: watchdog round 2 (16 MiB probes every ≈90 s, net-log on every probe) + `run_p3_wfp.ps1`
(fixed: fire-and-forget `netsh wfp capture start`, poll the watchdog log, stop 60 s after
`FAST MODE`). Result: **wd-20 at 20:31:53 = 45.53 MiB/s (new maximum)** with the capture
alive; confirmations 13/25 s later: 6.62 / 6.78 MiB/s (slow again — per-association draw
re-confirmed). Artifacts: `wfpdiag.cab` → `wfpdiag.etl` (5257 events) + `wfpdiag.xml`
(3294 netEvents, initial+final state), analysis in `evidence/wfp-analysis.txt`.

Findings:
1. **Zero WFP CLASSIFY_DROP events on the probe flows** (10.10.67.251 ↔ 10.10.67.251,
   opera.exe) in the fast window AND in the slow baseline (1631 vs 296 drops in the two
   windows, none touching the bench flows). All observed drops are:
   - WireGuard (pritunl0) kill-switch filters — provider {1ad48a97-5909-44d1-9096-aa4e442a9f6e}
     ("Permit unrestricted inbound traffic for WireGuard service"): "Block all
     inbound/outbound (IPv4/IPv6)", "Block DNS outbound" — eating mDNS (5353) and background
     noise, identical in both windows;
   - "Фильтр предотвращения сканирования портов" (port-scan prevention) discarding tunnel
     noise on INBOUND_TRANSPORT_V4_DISCARD.
2. No third-party drop-based verdicts on the probe flows: **H-A in its drop form is dead**.
   Combined with §15.4 (sender's UDP writes stop, nothing lost in flight) and §15.9 (ACKs
   keep flowing during stalls), the mechanism lives inside the sender's SCTP regime (H-B):
   the association's setup draws healthy vs collapsed-cwnd/RTO-backoff, the binary biases
   the odds, and the host state shifts the odds over hours — but not by touching packets.
3. Defender snapshots (`defender-status/preference-*.txt`) taken in the same minute — NIS
   enabled state recorded for the record.

Consequence for the search: packet-level Windows filtering is exonerated for the slow mode.
The remaining discriminator is inside Chromium's dcSCTP path (the only SCTP implementation
since Google removed usrsctp from upstream WebRTC in April 2022) — see §15.11 for the
source-level direction. For production:
all-Opera rooms stay the fast topology; the anomaly is a per-association draw, so retries
(re-establish the association) are a legitimate mitigation strategy.

No production code changed in this step.

#### 15.11 Correction and redirection: dcSCTP source-level investigation (2026-12-09, late evening)

User correction (accepted, all three points):

1. **Wrong implementation named.** Google removed usrsctp from upstream WebRTC on
   2022-04-04; dcSCTP is the only SCTP implementation in Chromium 158. All earlier
   "usrsctp" wording in §14/§15 refers to dcSCTP.

2. **Measured stall timings match dcSCTP constants** (`net/dcsctp/public/dcsctp_options.h`):

   | dcSCTP constant | default | measured |
   |---|---|---|
   | `rto_min` | **400 ms** | receiver gap p99 ≈ 415–426 ms, max ≈ 437–453 ms |
   | `rto_initial` | 500 ms | — |
   | `delayed_ack_max_timeout` | **200 ms** | (stall threshold chosen at 200 ms in §15.9) |
   | `t1_init_timeout` / `t1_cookie_timeout` | **1000 ms** | one-shot stall ≈ 1030–1049 ms in every sender |

   The recurring ≈420 ms dead-air stalls read as **T3-RTX firing at `rto_min`**; the
   per-sender one-shot ≈1.03 s stall reads as **T1-init/T1-cookie retransmit**. The fast
   draw is the regime where these timers never fire (all data acknowledged below `rto_min`).

3. **Congestion window is NOT proven.** SCTP packets ride inside DTLS; UDP-level net-log
   cannot confirm that the small packets arriving during stalls are SACKs, nor what they
   acknowledge. The §15.9 wording "ACKs present but sender refuses to send" is therefore
   downgraded to hypothesis: what is measured is *small packets arriving*, not their SCTP
   semantics. dcSCTP's C++ `GetMetrics()` exposes the needed counters (`cwnd_bytes`,
   `srtt_ms`, `rtx_packets_count`, `unack_data_count`, `peer_rwnd_bytes`), but Chromium does
   not surface them to JavaScript (§14.6: no `sctp-transport` stats rows in any build).

Direction (per user decision): **stop JavaScript parameter sweeps**; move the
investigation into the dcSCTP sources — the timers (`t1_init`/`t1_cookie`, RTO backoff),
the retransmission/ack processing path, and what at association setup could select the
stalling regime. HWiNFO confounder question is CLOSED: Prefetch (`*HWiNFO*`) and Security
log 4688/4689 for today contain no HWiNFO entries — it did not run today.

#### 15.12 dcSCTP source pass 1 + stall-arrival offsets (2026-12-09, night)

Sources fetched to `.local/dcsctp-src/` (webrtc.googlesource.com, main): `dcsctp_options.h`,
`timer.cc`, `dcsctp_socket.cc`, `retransmission_queue.cc`, `outstanding_data.cc`,
`retransmission_timeout.cc`. Copy of the options header: `evidence/dcsctp_options.h.txt`.

Source facts (file:line):
- `retransmission_timeout.cc`: `min_rtt_variance` (220 ms) is divided by
  `kHeuristicVarianceAdjustment = 8.0` → variance floor 27.5 ms; `rto = srtt + 4*rtt_var`
  clamped to `[rto_min, rto_max]`. On loopback (srtt ≈ sub-ms) **RTO is pinned at
  `rto_min` = 400 ms** after the first RTT sample.
- `retransmission_queue.cc:360-366`: on T3-RTX expiry `ssthresh = max(cwnd/2, 4*MTU)`,
  **`cwnd = 1 MTU`**; slow start grows `cwnd += min(bytes_acked, MTU)` per SACK
  (line 127); fast recovery freezes cwnd (line 194); sending is capped by
  `cwnd - unacked` (line 467).
- `dcsctp_socket.cc:196-207`: t1-init / t1-cookie / t2-shutdown at 1000 ms, exponential
  backoff, `max_init_retransmits = 8` → the one-shot ≈1.03 s stall inside the bulk window
  is the handshake retransmit, not part of the transfer.
- `dcsctp_options.h`: `delayed_ack_max_timeout = 200 ms` (min(RTO/2, 200)),
  `immediate_sack_under_cwnd_mtus = 10` (I-bit only below 10 MTU), `max_send_buffer_size`
  2 MB, `max_receiver_window_buffer_size` 5 MB, `cwnd_mtus_initial = 10`.

Measured stall-arrival offsets (`analyze_stall_arrivals.py`, kept dumps, sender socket):
- The bulk-window's first stall (≈1030 ms, offset ≈210 ms) is the T1 handshake retransmit.
- **Recurring sender dead-air is 203–258 ms — the delayed-ack scale, not `rto_min`.**
  (The receiver-side ≈420 ms gaps of §15.9 are consecutive stalls merged by 50–250 ms
  bursts between them.)
- In every stall, the unblocking packet(s) arrive **exactly at the stall's end**
  (arrival offset == stall duration): the sender resumes the moment a SACK-sized packet
  lands. 1–3 packets may also arrive at stall start.

Working model (hypothesis, source-grounded but not yet proven — SACK semantics invisible
through DTLS): the bulk pipeline drains whenever the receiver's SACK cadence falls behind
— the odd unpaired tail chunk is held for `delayed_ack_max_timeout` (200 ms) — and while
cwnd is exhausted the sender sends nothing for that whole window; the delayed SACK then
unblocks a burst. Slow draw = the pipeline repeatedly drains (cwnd/outstanding balance
trailing); fast draw = cwnd stays ahead of outstanding so no delayed-ack wait ever blocks
sends. Which of the two states an association lands in is decided around setup — that is
the remaining unknown, to be answered at the source level (receiver SACK cadence in
`dc_sctp_socket` `OnData`/`MaybeSendSack`, fast-recovery exit conditions in
`outstanding_data.cc`, and Chromium's own option overrides in `media/sctp/`), not by
JavaScript sweeps.

No production code changed in this step.

#### 15.13 dcSCTP experiment battery: mechanism proven at protocol level, regime selector identified (2026-12-09, night)

**Setup.** A standalone simulator was built that runs two *real* dcSCTP sockets of the exact
revision under study — `third_party/webrtc` pin of Chromium 158.0.8127.107,
`fb1c41a93d92d4188f068f437d80ef2c4b50c3a9` — over a discrete-event virtual clock. Socket
options default to the Chromium integration profile (`media/sctp/dcsctp_transport.cc`
`CreateDcSctpOptions`), not library defaults. Every packet send/recv, timer start/stop/fire
and `GetMetrics()` snapshot is logged to JSONL. 58 runs recorded, all ending with byte-exact
integrity (received == expected). Compiler: portable zig c++ 0.14.1 (no system changes).
Harness, shims, sources and raw logs live under `experiments/webrtc/.local/dcsctp-sim/`
(gitignored); a compact summary of every run is duplicated in git at
`experiments/webrtc/evidence/dcsctp-sim-runs-summary.json`.

**Source facts added** (revision `fb1c41a`, file:line):
- `net/dcsctp/rx/data_tracker.cc:305-333` — exact delayed-SACK machine. `Observe(DATA)`:
  `kIdle→kBecomingDelayed`, `kDelayed→kImmediate` (pairing counted per DATA *chunk*;
  RFC 4960 "every second packet"). `ObservePacketEnd`: `kBecomingDelayed→kDelayed` — this
  is where the timer is armed (`UpdateAckState`, lines 335-347). A batch ending on an odd
  unpaired chunk therefore leaves the timer running; expiry forces `kImmediate` (line 325).
- `net/dcsctp/socket/transmission_control_block.cc` — delayed-ack duration is recomputed on
  every RTT sample as `min(RTO/2, delayed_ack_max_timeout)` (`ObserveRTT` → `set_duration`),
  i.e. on loopback (RTO pinned at `rto_min`=400) it is exactly 200 ms for the whole transfer.
  Timer options built from `delayed_ack_max_timeout` (`TimerOptions(..., kExponential,
  max_restarts=0)`); the I-bit is set on outgoing DATA only while `cwnd < 10 MTU`
  (`ShouldSendAck(also_if_delayed=true)` piggyback path), and initial cwnd is exactly
  10 MTU — the association starts precisely at the delayed-SACK boundary.

**Experiment matrix** (16 MiB or 64 MiB, frame 16384 B, `--seed 1`; `delay` = one-way):

| run | condition | result |
|---|---|---|
| e1/dly0-dly10 | loopback, delay ≤ 10 ms | fast: 0 stalls, delayed-ack timer *never fires*; up to 355 MiB/s virtual |
| dly25/dly50 | RTT 50/100 ms | no stalls ≥ 200 ms; timer armed 7.7k times, fired 0 — always cancelled by the next packet |
| e3/dly100 | RTT 200 ms | slow equilibrium: 20 stalls of *exactly* 200 ms; 10 visible delayed-ack *fires*; 3.56 MiB/s |
| w1/w2/w4 | single 250-450 ms freeze (A or B), incl. a real T3-RTX | absorbed — system returns to fast; 1 fire each |
| w5 | 1 % packet loss, RTT 2 ms | fast-recovery works, throughput 6.8 MiB/s, no 200 ms stalls (gap-acks are immediate) |
| w6 | initial cwnd = 4 MTU (I-bit active from start), RTT 200 ms | same 20×200 ms stalls — I-bit does not break the slow equilibrium |
| eB/eC | single receiver freeze 210-500 ms | absorbed (≤ RTO); at ≥ RTO a single T3 fires, still recovers |
| eD | receiver starved 450 ms of every 600 ms (≥ RTO) | **T3-collapse regime**: 23 stalls of ~400 ms (13 T3 fires), 7.6 MiB/s — distinct mode, *not* the measured 203-258 ms pattern |
| eH | receiver "network thread" wakes 20 ms per period P ∈ {130,180,250,330,380} | **slow-draw emulation**: stalls track P (100/150/220/300/350 ms), 46 stalls each, unblocking exactly at stall end, bursts between; 10.5→3.6 MiB/s; delayed-ack fires appear exactly when P > 200; T3 never fires below RTO |
| eI | RTT 200, `delayed_ack_max_timeout` sweep 200/100/50/10/0 | 200→20×200 ms/3.56; 100→3.64; 50→4.32; 10→4.53 (stalls decay away); 0→3.56 (log confirms `dur:0` instant releases; cycle remains RTT-bound) |

**Mechanism (now causally evidenced, not inferred from durations).** The §15.12 hypothesis is
confirmed with the timers themselves visible in the logs: when the SACK cadence reaches the
delayed-ack quantum, the *delayed-ack timer expiry events* are what release the sender
(`t-fire` events at stall ends; in eH-p250: 40 fires ≈ 46 stalls). Two stable equilibria of
the *same* code:
- **fast** — SACK cadence ≈ RTT; cwnd explodes (slow start +1 MTU per SACK); the sender is
  never cwnd-blocked; the delayed-ack timer is always cancelled by the next packet;
- **slow** — SACK cadence pinned by the receiver's dispatch rhythm; cwnd grows only a few
  MTU per cycle; the sender is cwnd-blocked between SACKs; each cycle ends in an odd
  unpaired tail held `delayed_ack_max_timeout` (200 ms) — the measured 203-258 ms stalls are
  200 ms (timer) + 3-58 ms dispatch jitter;
- (third regime, distinct: receiver starvation ≥ RTO → T3-collapse, ~400 ms stalls, matches
  the *receiver-side* ≈420 ms merged gaps of §15.9, not the sender-side 203-258 ms pattern.)

**Answer to the §15.12 open question ("which of the two states an association lands in is
decided around setup").** Nothing in the association setup selects the regime. The Chromium
option profile is fixed (§15.12 sources), the only field trial in the path is
`WebRTC-DataChannelMessageInterleaving` (OFF), and w6 shows even a non-default initial cwnd
does not change the outcome. The regime is chosen *at runtime* by the receiving process's
dispatch cadence against two dcSCTP thresholds — `delayed_ack_max_timeout` (200 ms) and
`rto_min` (400 ms):

| receiver dispatch cadence | regime | measured browser analog |
|---|---|---|
| < 200 ms | fast (per-RTT cadence, cwnd explodes) | Opera↔Opera 36-38 MiB/s (sim fast runs 35-60 MiB/s) |
| ~200-300 ms | slow draw: recurring 200 ms-scale dead-air, sender cwnd-blocked | Edge-involving 1.7-5 MiB/s, stalls 203-258 ms (sim eH-p250/eH-p330: 5.5/4.1 MiB/s) |
| ≥ ~400 ms | T3-collapse: 400 ms stalls | receiver-side ≈420 ms gaps of §15.9 |

Single disturbances do not flip the regime (w1/w2/w4/eB/eC): the fast equilibrium absorbs
freezes, and the slow equilibrium self-sustains because the 1-MTU-per-SACK growth keeps the
sender cwnd-blocked at the cadence the receiver maintains. A regime switch mid-transfer
(§15.7 "the fast window closes") is therefore a change in the receiver's runtime dispatch
behavior, not an association event. This also satisfies the one-model requirement: burst/
stall profile and steady pacing are the same implementation in two equilibria; no browser
code difference is required beyond dispatch cadence.

**Confidence split.** *Proven at protocol level* (this section, simulator): the delayed-ack
timer is the stall clock; slow draws self-sustain on loopback without any loss; the regime
thresholds are the dcSCTP constants; integrity holds in every run. *Hypothesis about the
real browsers* (consistent, not yet verified live): Edge-involving slow draws correspond to
coarse dispatch quanta (~200-300 ms) of the Edge network thread (§3.1 measured dispatch
20-50× slower). **Decisive live probes** (not executed here): (1) WFP capture on a *slow*
draw — §15.10 covered only a fast draw; expectation: SACK-sized packets land exactly at
stall ends (already seen §15.12) and zero in-flight drops; (2) chrome://net-export or ETW
wake timestamps of the Edge network process during a slow draw, expected ~200-300 ms
quanta; (3) a slow draw repeated with Edge process priority pinned — cadence below 200 ms
should flip it to the fast draw.

Reproduction: `powershell -NoProfile -File experiments/webrtc/.local/dcsctp-sim/build.ps1`,
then e.g. `dcsctp_sim.exe --mib 64 --frame 16384 --delay-ms 1 --pump-latency-ms 30
--stall-every b:250:230 --out runs/slow-draw.jsonl`; analyzers `analyze_sim.py`,
`stall_context.py`, `stall_window.py`, `summarize_runs.py` in the same directory. No
production code changed in this step.

#### 15.14 Correction to §15.13's emulation target (2026-12-10)

§15.13's eH receiver-starvation runs model a regime the real slow draws do not
occupy: in the browser ETW trace (§16.2) the receiver acknowledges every DATA
chunk immediately (p50 0.088 ms) and the delayed-ack timer never fires, while
eH's stalls are *released by* delayed-ack fires. The eH/eD families remain
valid as protocol-level regimes of the same code, but they are no longer the
claimed browser analog. See §16.3 for the reconciliation.

## 16. ETW tracing + real-socket dcSCTP stand (2026-12-10)

Per user direction: settle the §15.13 mechanism in the real browser — ETW first,
extend the native stand with real sockets/timers/threads if ETW is insufficient,
resolve the §13.2-vs-§15.13 contradiction, and package a portable benchmark.
Constraints honored: measurement-only (all changes under `experiments/` +
`docs/`), no production code touched, no Chromium build, closed experiments
(§14 parameter battery, window states, WFP-on-fast-draw) not repeated.

### 16.1 Tooling [MEASURED]

- `experiments/webrtc/run_etw.ps1` — self-elevating kernel ETW capture around one
  bench run: `xperf -on PROC_THREAD+LOADER+NETWORK+CSWITCH+DISPATCHER+TIMER`,
  classic NT Kernel Logger (this WPT 10.0.19041 build rejects kernel flags on
  *named* loggers on 26H2, error 0x3ec — all named-session variants fail;
  the classic logger works). `xperf -a dumper` text is parsed by the new
  `analyze_etw.py` (UDP per-packet timeline with sizes/directions, CSwitch with
  wait reasons, ReadyThread attribution incl. InDPC, timer arm/cancel rows,
  per-thread wake-gap and ready→run latency distributions, stall windows,
  ping-pong depth per SACK cycle, decile trend). Validated on a synthetic UDP
  pinger (`-SmokeSeconds`); a 21 s trace = 80-107 MB ETL / 360-460 MB dump,
  parse ≈ 2-3 min.
- Chromium's app-level ETW export is **gone**: `base/trace_event/etw_*` files
  404 at tag 158.0.8127.107 and on main; the `--trace-export-events-to-etw`
  switch string is absent from the Edge 158 / Opera 141 binaries (binary grep
  validated against a control switch present in the same binary). Kernel ETW +
  net-log are therefore the only instrumentation paths — no browser rebuild.
- Kernel UDP row convention (verified): every datagram logs twice — `UdpSend`
  on the sender's socket and `UdpRecv` on the receiver's socket with identical
  sizes; `UdpRecv` rows carry the remote/local port columns **swapped**
  (documented in `analyze_etw.py`).
- The bench traffic rides pritunl0 (10.10.67.235 today; .251 yesterday) and IS
  fully visible to kernel ETW and WFP (0 lost buffers/events in all traces).

### 16.2 Slow-draw ETW capture [MEASURED — the §15.13 decisive probe 2]

`etw-slow-eo`: Edge (sender, slot A) → Opera (receiver, slot B), single flow
A=B, 16 MiB, net-log on, ETW covering launch + handshake + transfer. Bench:
**7.93 MiB/s** = slow class; ctl RTT p50 0.5 ms (the battery-era ≈150 ms ctl
signature did *not* reproduce — host-state dependent, consistent with §15.9's
re-roll); ICE crt 0.0 ms. Kernel flow: Edge PID 29404 (socket :58711) → Opera
PID 17832 (socket :54090), 16.66 MiB DATA in 14 436 packets.

**Answer to directed question 2: periodic 200-300 ms dispatch delays do NOT
exist in the real slow draw.**

| metric (mid-transfer) | value |
|---|---|
| sender network thread wake gap p50 / p99 | 0.106 / 1.05 ms |
| receiver network thread wake gap p50 / p99 | 0.09 / 0.33 ms |
| ready→run latency, both threads p50 / p99 | 5 μs / ≤ 9 μs |
| receiver DATA→next-SACK-send delta p50 / p99 | **0.088 / 0.292 ms** |
| delayed-ack timer arms / cancels / fires | 28 / 28 / **0** |
| sender UDP-write stalls ≥ 200 ms during bulk | **0** |

The only ≥ 200 ms event in the whole trace is a single **2001 ms gap at
association setup** (between bulk packets 7 and 8; contains the receiver's
one 1200 B DTLS-flight send) — the handshake window with T1-cookie backoff
(kMaxTimerBackoffDuration 3000 ms; T1 backoff 1.0 → 2.0 s), i.e. the receiver
was unresponsive at setup for ~2 s. Not a transfer-phase event.

**The slow draw's actual signature is a steady ping-pong at 1-3 packets in
flight:**

- per-SACK-cycle burst depth mid-transfer: **p50 1, max 3-4** (2 075 cycles in
  the 20 % analysis window: 1 214×1 + 861×2-4);
- burst/cycle trend by transfer decile: **flat** (no ratchet, no recovery);
- SACK inter-arrival at the sender p50 0.253 ms ≈ cycle time; SACK/packet ratio
  0.57 (immediate paired acks); SACK sizes p50 50 B; **991 receiver packets in
  the 101-140 B class** (the fast draw has exactly 1 — see §16.7; plausible
  gap-block SACKs from seed-gap recovery churn, unattributed without SACK
  visibility through DTLS);
- packet counts equal payload expectations (any retransmissions are ≤ ~1 % —
  the §15.4 zero-loss finding holds at the byte level);
- rate law check: ~1.5 packets × 1191 B MTU / 0.204 ms cycle ≈ 7-11 MB/s —
  matches the measured 7.93 MiB/s.

Scheduling is exonerated on BOTH ends (sub-ms wakes, μs ready→run, no
200-300 ms quanta anywhere in the trace). The limiter is inside the sender's
SCTP stack — a sender-side regime, which resolves the §13.2-vs-§15.13
contradiction: §13.2's sender attribution was pointing at the right side;
§15.13's receiver-dispatch-quanta hypothesis is **[REFUTED]** for real browsers
(it was also the basis of the eH slow-draw emulation — see §15.14).

### 16.3 Reconciliation of §13.2 (sender) and §15.13 (emulation)

- §13.2 measured "rate follows the sending browser's build" — correct, because
  the regime-defining state (congestion window) lives in the **sender's**
  dcSCTP instance and is drawn once at association setup (§15.9 per-association
  draw). §15.6's binary-content association and §15.7-15.9 host-state windows
  map onto *the odds of the setup-time collapse*, not onto any transfer-phase
  behavior.
- §15.13's eH emulation (coarse receiver dispatch) forced a *different* regime
  of the same code: stalls released by delayed-ack fires. The browser slow draw
  has none of that (immediate I-bit acks, zero timer fires) — the emulation is
  superseded by the collapse+pin mechanism below. The earlier "receiver
  dispatch cadence 200-300 ms" rows in §15.13's table are retracted as browser
  claims; they describe simulator-only regimes.

### 16.4 dcSCTP law: setup-time cwnd collapse, growth gate, and the pin [CONFIRMED at protocol level; browser mapping = HYPOTHESIS]

New source facts (revision fb1c41a, file:line):
- `dcsctp_options.h:36` — `kMaxSafeMTUSize = 1191`: the library-default MTU;
  Chromium does **not** override `mtu` (checked the full `CreateDcSctpOptions`
  override list in `media/sctp/dcsctp_transport.cc`, fetched to
  `.local/dcsctp-src-r158/media_sctp_dcsctp_transport.cc`) — matches the ~1200 B
  wire packets.
- `dcsctp_options.h:200` — `max_burst = 4` (packets per send wakeup, not
  overridden by Chromium) — the fast-regime per-cycle depth (4×1191 B/RTT ≈
  23 MB/s at the measured 0.204 ms cycle ≈ battery-era fast draws 17-45 MiB/s).
- `retransmission_queue.cc:78` — initial `ssthresh_ = rwnd_`.
- `:117-129` — slow-start growth **only when `is_fully_utilized`**
  (`unacked + MTU ≥ cwnd` evaluated when the SACK arrives, i.e. *after* the
  arriving SACK credited its bytes) and not in fast recovery.
- `:141-158` — congestion avoidance: +MTU per cwnd-worth of acked bytes, same
  fully-utilized gate.
- `:167-194` — on a SACK-reported gap: `ssthresh = max(cwnd/2, 4×MTU)`,
  `cwnd = ssthresh`, fast-recovery entry (exit at cumulative ack ≥ entry-point
  TSN). (§15.12's "cwnd = 1 MTU on T3" was usrsctp-style; this revision drops
  to half, floored at 4 MTU.)
- `GetChunksToSend` — per-wakeup budget = min(cwnd − outstanding, peer a_rwnd,
  packet space).
- I-bit (§15.13 source fact): the sender sets immediate-ack on its DATA while
  `cwnd < 10 MTU` — explains the measured 0.088 ms receiver SACKs in the slow
  draw (collapsed cwnd ⇒ I-bit on ⇒ no delayed-ack lingers, pairing resolves
  every cycle).

**The law, now reproduced with the real code in both stands:**

1. A packet gap in the association's early life (or any SACK-reported gap)
   collapses cwnd to max(cwnd/2, 4 MTU).
2. Once collapsed, a **dribbled** sender input (the browser's renderer →
   network-service per-message enqueueing) can never satisfy the growth gate:
   outstanding at SACK-credit time stays below cwnd − MTU, so `is_fully_utilized`
   is false at every SACK, so cwnd never grows — the association is pinned for
   its whole life. Rate = (collapsed-cwnd-limited in-flight) × MTU / internal
   cycle time ≈ 1-2 × 1191 B / 0.2 ms ≈ 6-12 MB/s = the browser slow draw.
3. A deep bulk enqueue (one synchronous loop filling the send buffer) DOES
   satisfy the gate, ratchets cwnd back up, and the flow escapes to the fast
   regime — this is why the fast draw exists and why the virtual-clock sim
   recovered while the browser does not.

Evidence (all under `experiments/webrtc/.local/dcsctp-sim/`, gitignored; law
runs + analyzers `analyze_law.py`):
- virtual-clock sim, `--drop-first N` (new primitive): baseline 326 MiB/s
  (cwnd → 1.75 MB) vs **one** dropped packet → cwnd collapses to 8337 B (7 MTU)
  → rate 46.9 MiB/s at the same RTT — 7× suppression from a single gap;
- real-socket/thread/timer stand (`real.cpp` → `dcsctp_real.exe`): two real
  dcSCTP sockets on two Windows threads over real loopback UDP, real timers,
  bench-mirroring pump (sync fill-to-high-water / async one-message-per-turn),
  calibrated per-node dispatch latency (`--dispatch-us`), cwnd sampled via
  `GetMetrics()` every 2 ms. With zero dispatch latency even a collapsed cwnd
  drains at 77-88 MiB/s (μs cycles) — the collapse alone does not make the
  *rate* slow; the slow rate = collapsed cwnd × internal cycle latency, and
  the browser's ~0.204 ms cycle (ETW-measured) supplies that latency.
- stand binaries are committed for portability:
  `experiments/webrtc/portable/stand/dcsctp_{real,sim}.exe` (sources:
  `.local/dcsctp-sim/{real,sim}.cpp` + `build.ps1`; the `.local` tree is
  gitignored, so `portable/stand/` is the tracked copy).

**Confidence split.** [CONFIRMED at protocol level]: one early gap → cwnd
collapse → deep rate suppression (sim + stand, real code, integrity byte-exact).
[MEASURED in browser]: the slow draw is sender-gated ping-pong with immediate
receiver acks, no timer fires, no dispatch quanta, flat burst trend (§16.2).
[HYPOTHESIS, signature-consistent]: the browser's slow draws are exactly this
collapsed-cwnd pin (browser `cwnd` itself is unobservable — `GetMetrics()` is
not exposed to JS, §14.6). The seed question is open: the ~2 s setup
receiver-unresponsive window exists in BOTH the slow and the fast capture
(§16.7), so it is not the discriminator itself; the working candidate is an
early-life gap event whose *occurrence* differs per association draw — the slow
draw shows 991 mid-size (101-140 B) receiver packets vs 1 in the fast draw,
consistent with (but not proven to be) gap-block SACKs from seed-gap recovery
churn. SACK contents are invisible through DTLS, so seed attribution needs a
different probe (e.g. correlation with net-log socket timing at setup, or a
controlled deficit experiment).

### 16.5 Portable benchmark [PREPARED]

`experiments/webrtc/portable/` — copy the `experiments/webrtc/` folder to any
Windows PC, `run_probe.ps1` runs: (1) net-log-based single-flow browser probes
in both directions (rate, ctl RTT, gap pattern, per-socket packet analysis — no
WPT/admin needed), (2) the prebuilt native stand (clean / drop1 / drop3 at
calibrated dispatch latency), (3) optional kernel ETW when xperf exists.
`portable/README.md` documents prerequisites, evidence layout and the
slow-vs-fast verdict heuristics. No production code; binaries 1.2 MB each.
E2E-verified on the original host (2026-12-10, `--Mib 2` smoke run): both
browser probes + net-log analyses completed, the stand reproduced the
collapse/pin split at the small scale (base 0.78 vs drop1 0.16 / drop3
0.16 MiB/s — fixed setup overhead dominates a 2 MiB transfer, as expected),
xperf detection worked; evidence in `.local/portable-smoke/`.

### 16.6 Status of the directed questions

1. **ETW fast vs slow**: slow captured and analyzed (§16.2). Fast-mode capture:
   `run_etw_watchdog.ps1` probes Opera↔Opera with the kernel trace running on
   EVERY probe and keeps the fast draw's full evidence
   (`.local/etw/wdetw-*`). **Caught on the first probe** — `wdetw-1`,
   analyzed in §16.7.
2. **200-300 ms periodic dispatch delays in real Chromium**: refuted for the
   slow draw — every measured dispatch/wake/response latency is sub-ms; the
   only ≈200 ms-scale mechanism (delayed-ack timer) never fired (§16.2).
3. **§13.2 vs §15.13 contradiction**: resolved — sender-side cwnd regime drawn
   at setup; receiver exonerated by direct measurement (§16.2-16.4).
4. **Native stand extension**: done — real UDP sockets, real Windows threads,
   real system timers, seeded-drop + calibrated dispatch latency, cwnd visible
   (§16.4); results compared against browser measurements above.
5. **Portable benchmark**: prepared (§16.5); sources + build instructions
   committed in round 2 (§16.5/README, `portable/src`).

Directed round 2 (2026-12-10, §16.8-16.9):

1. **Setup-window forensics**: seed-gap hypothesis has no wire support — slow
   and fast setup timelines are byte-identical (§16.8.1).
2. **Association redraw**: refuted as mitigation and as the draw's carrier —
   the regime survives fresh associations; the draw flips at host-window
   scale, including mid-session (§16.8.2, §16.9.1).
3. **Localization ladder**: the state survives reload / new tab / new context
   / a new renderer process; a browser restart redraws it (§16.9.1).
4. **Receiver-window causality**: JS dispatch lag cannot touch the wire; a
   forced receiver network-service stop costs one RTO-class pause and does
   not seed the cycle (§16.9.2-16.9.3) — receiver starvation alone is not
   anatomy B.
5. **T3-RTX/SACK-gap**: kept at candidate strength, never proven from timing
   and sizes (§16.9.4); the stand reproduces the RTO signature directly with
   `--drop-every` (§16.9.6).
6. **Burst boundaries**: sender JS pump drain-blocked with a full buffer
   through every dead air; boundaries are bufferedamountlow refills
   (§16.9.5).

Constraints honored: no production code changed in this step either; all new
code lives under `experiments/` (measurement-only) and `docs/`.

### 16.7 Fast-draw ETW capture [MEASURED — the contrast completed]

`run_etw_watchdog.ps1` (probes Opera↔Opera with the kernel trace running on
every probe, keeps the fast draw's evidence, deletes slow-probe artifacts)
caught a fast draw on its **first probe**: `wdetw-1`, rate **35.72 MiB/s**,
ctl RTT p50 0.4 ms (evidence `.local/etw/wdetw-1/`: etl + 660 MB dump + net-log
kept; the analyzer's `--sender-sub/--receiver-sub` filters resolve the flow).
Kernel flow: Opera PID 22496 (socket :63269) → Opera PID 35400 (socket :55140),
16.61 MiB DATA in 14 393 packets; the bulk compresses into a fraction of the
trace span (the transfer itself is ~0.5 s at this rate). One ≥ 200 ms stall in
the whole trace = the ~2.0 s setup window — present in BOTH regimes, so setup
cold-start is **not** the regime discriminator (§16.4).

Side-by-side, same host, same day, same bench (mid-transfer metrics):

| metric | slow (etw-slow-eo, 7.93 MiB/s) | fast (wdetw-1, 35.72 MiB/s) |
|---|---|---|
| per-SACK-cycle burst depth | p50 1, max 3-4, flat trend | p50 1, **max 33 / 19** in the two bulk deciles |
| SACK cycles analyzed | 2 075 (probe window in bulk) | 8 682 (bulk deciles 2-3: 5 535 + 3 147; bulk ≈ 0.5 s of the span) |
| receiver SACK inter-arrival p50 | 0.253 ms | **0.029 ms** |
| receiver DATA→SACK delta p50 | 0.088 ms | 0.040 ms |
| receiver thread wake gap p50 | 0.09 ms | 0.036 ms |
| delayed-ack fires | 0 | 0 |
| ready→run, both threads | ≤ 9 μs | ≤ 9 μs |
| ~2.0 s setup stall | present | **present too** |
| mid-size (101-140 B) receiver packets | 991 | **1** |

Findings:

1. The fast draw's deep bursts (max 33 and 19 packets in a single SACK cycle
   across the two bulk deciles; average DATA/SACK = 14 393/8 739 = 1.65) show
   the growth gate passing **in vivo**: outstanding ≥ cwnd − MTU at
   SACK-credit time, slow start ratchets cwnd up — the escaped regime of
   §16.4's law, observed in a real browser. Combined with the 8.7× faster
   SACK cadence (0.029 vs 0.253 ms p50) this yields the measured 4.5× rate.
2. The receiver is exonerated in BOTH regimes (sub-ms responses, zero timer
   fires, μs scheduling; in-bulk SACK-arrival p99 0.211 ms) — the §15.13
   dispatch-quanta hypothesis is refuted against the fast reference as well.
   §16.6 item 2's refutation extends to the fast regime.
3. The discriminator between regimes is the early-life gap event (991 vs 1
   mid-size packets — plausible gap-block SACKs, attribution open per §16.4),
   not the setup cold window, not the browser build's scheduler, not the
   receiver.
4. Fast rate law: deep bursts × 1191 B MTU over sub-ms cycles ≈ 25-37 MB/s ✓
   matches the measured 35.72 MiB/s. `max_burst = 4` does not bound a deep
   drain (the socket re-arms within one event batch; §15.13 source facts),
   consistent with >8-packet bursts seen in the stands.

### 16.8 Directed probes: setup-window forensics + association-redraw (2026-12-10)

Two probes to close §16.4's open seed question. Both changed the picture.

#### 16.8.1 Probe 1 — setup-window forensics [MEASURED; seed-gap hypothesis weakened]

`analyze_setup.py` (new; reuses the analyze_etw parser) printed the full
per-packet setup timeline of both captures from the existing dumps
(`*-setup.json` / `setup.out` next to the traces):

- The wire timelines are **indistinguishable** between slow and fast: same
  STUN/DTLS pattern (96/64 B exchanges, 1200 B DTLS flight receiver-first,
  1199 B + 517/518 B, 456/457 B flights), then the same **~2001 ms control
  stall** (2001.2 ms slow vs 2001.5 ms fast) with 58 small packets trickling
  inside (STUN-class, ~35 ms cadence), bulk starting at +2004.9/+2005.5 ms.
- **Zero DATA-class packets inside the stall in both captures** — nothing was
  sent into the receiver-unresponsive window; nothing wire-visible was lost.
- Zero sender packets precede the receiver's first reply in both.
- Slow-bulk DATA send/recv counts are equal (14436 = 14436; fast 14393 =
  14393): no retransmission surplus anywhere ⇒ **no SACK-reported gap ever
  happened in the slow draw**, and no ≥200 ms (let alone 400 ms RTO) gap
  exists between DATA-class sends after the setup stall ⇒ **no T3-RTX fired
  mid-bulk** either.

Verdict: the §16.4 "an early-life wire gap seeds the collapse" story has **no
wire support**. Whatever pins the slow regime is set inside the stacks (kernel
ETW cannot see DTLS-encrypted SCTP contents or in-process states), or there is
no collapse at all: the slow draw's bursts ≤ 4 per cycle are exactly the
`SendBufferedPackets` per-call `max_burst = 4` cap
(transmission_control_block.cc:247), so slow may simply be "≤4 packets per
send event, few send events per cycle", while fast's 19-33-packet bursts imply
5-8+ send events per SACK cycle — an event-cadence difference, not necessarily
a cwnd difference. New source facts: retransmission_queue.cc:360-366 — **T3-RTX
(RTO expiry) sets cwnd = 1×MTU, ssthresh = max(cwnd/2, 4 MTU)** (the T3 path
does drop to 1 MTU in this revision; §16.4's "half, floor 4 MTU" describes
only the SACK-gap path at :174-175); :72 initial cwnd = cwnd_mtus_initial ×
MTU = 11910 B; :78 ssthresh = peer rwnd.

#### 16.8.2 Probe 2 — association-redraw experiment [MEASURED; two hypotheses refuted]

New measurement-only tooling: `bench.html` gained `resetPeer` (offer/answer now
close the previous association → a fresh RTCPeerConnection = fresh ICE+DTLS+SCTP
association) and `bench.probe` (small bulk transfer with sendLoop backpressure
semantics, per-attempt metrics); `run_redraw.py` drives K attempts within one
pair of pages; `run_etw.ps1 -RedrawAttempts` wraps it in a kernel trace.

Per-session series (4 MiB probes, ~40-70 s sessions, same host minutes):

| session | attempts | result |
|---|---|---|
| Edge→Opera | 12 | **flat 9.3-10.4 MiB/s** (σ≈0.35), bpWaits 6/6 — redraw never flips |
| Opera→Edge | 12 | 11.7 → **14.4-14.9** from attempt 3, stable — receiver-Edge cap ~15 |
| Opera→Opera | 10 | attempt 1 = **60.06 MiB/s**, attempts 2-10 pinned **1.2-1.5** |
| Opera→Opera (7 min later) | 8 | **slow from attempt 1** (1.5-2.3) |
| native stand, pritunl, same minutes | 1 | **55.1 MiB/s** (16 MiB / 290 ms) — path clean |

bpWaitMs shows the JS pump is **drain-limited in every regime** (waits ≈ whole
attempt in slow regimes): the limiter is the network-service SCTP drain, not
the renderer.

Findings:

1. **Per-association random draw: REFUTED.** Within a session the regime is
   set at launch (or by the first associations) and redraws never move it:
   Edge pinned at ~10.4 for 12/12 associations, Opera pinned at ~1.5 for 9/10
   (one run) and 8/8 (the next), Opera→Edge at ~14.9 for 10/12. §15.9's
   "per-association draw" was actually cross-session variation re-read as
   association randomness.
2. **Redraw mitigation: REFUTED** — recreating the transport cannot recover a
   slow session; only a process restart draws a new state.
3. **The fast state is real path speed** (60 MiB/s in-browser ≈ the stand's
   55-80 through the same pritunl tunnel; stand re-run same minutes: 55.1).
   Slow states are browser-internal configurations/states, drawn at
   process-launch time from a mix that shifts on a minutes scale (§15.9's
   "windows" localized to launch time, not to association setup).
4. Per-build caps in the same minutes: Edge sender ~10.4 (own limit), Edge
   receiver ~15 (caps an Opera sender that can do 60), Opera receiver ≥ 60.
5. Ports are fresh per attempt (adjacent ephemeral pairs), binding stays
   pritunl0; no port-reuse artifact.

Open after probe 2: what inside the network service differs between a fast
launch and a slow launch — the kernel-ETW trace across a redraw session (fast
attempt 1 + slow attempts 2+ in one trace) is the sharpest available contrast
and is captured next.

#### 16.8.3 ETW across the redraw session — anatomy of the deep-slow state [MEASURED]

`etw-redraw-oo`: kernel trace around an 8-attempt Opera→Opera redraw session
(the fast window had closed; all attempts slow — bench 1.17-2.07 MiB/s).
Per-attempt cluster analysis (`analyze_clusters.py`, splits attempts by fresh
5-tuples — a redraw session uses new ports per association):

| attempt | packets | rate | dead airs ≥100 ms | inside a burst window |
|---|---|---|---|---|
| 1..8 | 3053-3610 each | 1.17-2.07 MiB/s | 6-8 each, **403-423 ms each** | SACK cadence p50 **29 μs**, depth p50 1 max 13-22, receiver DATA→SACK p50 25-46 μs |

The wire anatomy of the deep-slow state is **burst-drain + RTO dead-air**, not
a continuous ping-pong:

1. Each attempt spends ~95 % of its time in 6-8 dead airs of **403-423 ms ≈
   `rto_min` = 400 ms** (options.rto_min), wire fully silent both ways.
2. Inside a burst window the association runs at **fast-regime speed**
   (~24-30 k packets/s; receiver acks in 25-46 μs = same cadence class as the
   35.72 MiB/s capture) — the stacks are *capable* of fast; they just stop.
3. Kernel-level loss: DATA sends 26227 = DATA recv 26227 — lossless; the stop
   is a stack-level freeze, not the tunnel.
4. **Sender-thread forensics (deadair_context.py)**: the sender's socket
   thread parks for the whole window on `WrQueue` (thread-pool waitable) with
   a single switch-in, and is readied by a worker thread 0.2-0.7 ms before the
   bulk resumes — a single **timer-scale park** consistent with a dcSCTP timer
   firing (candidate: T3-RTX; attribution strength corrected in §16.9.4):
   park one RTO, OnRto (`retransmission_queue.cc:360-366`: cwnd = 1×MTU),
   retransmit, resume. Recovery is near-instant because slow-start doubles
   every RTT (~29 μs here): cwnd 1 MTU → 400+ packets within ~1 ms — hence
   burst windows of ~440 packets (≈ the 512 KiB bufferedamountlow batch)
   separated by one RTO each.
5. Rate law: ~440 packets / ~415 ms ≈ **1.2 MiB/s** ✓ matches the bench.
6. Sender-side small packets: 130 B class ×**7349** per session (fast capture:
   exactly 1) — gap-block SACK candidates from the per-RTO fast-recovery
   churn; content invisible through DTLS.

Stand cross-check (`--recv-stall-ms`, receiver message-delivery stall = the
a_rwnd drain model): 4.41 → 1.08 → 0.53 MiB/s at 0/5/20 ms — a lagging
receiver consumption path alone collapses the rate (the advertised-window
gate), though the stand does not enter discrete RTO parks (its stall is
continuous, not a freeze). So both halves of the cycle are understood: a
receiver/window gate stops the drain, and the browser's discrete ~400 ms
thread-pool RTO park turns it into a 1.2 MiB/s duty cycle.

**Reframing (supersedes the single-mechanism story):** "the slow draw" is a
family of session-sticky states with at least two distinct wire anatomies —

- **A. pacing pin** — continuous 1-3-packet ping-pong at ~0.2 ms cycles, no
  dead airs (Edge sender: 7.93 yesterday, 10.4 today; Opera→Edge 14.9
  presumably the same class);
- **B. RTO burst-idle cycles** — fast-speed burst windows separated by ~410 ms
  T3-RTX parks (Opera↔Opera warm sessions today at 1.2-2.1 MiB/s).

Both are session-sticky against association redraw (§16.8.2) — though the
draw itself can flip mid-session at minutes scale without any restart
(§16.9.1: an oo session went 1.5-1.7 → 63.29 MiB/s on attempt 3; redraw-oo
run 1 flipped fast→slow the same way), so the carrier of the state is the
host window, not the process. Both have instant receiver acks (receiver
exonerated from *dispatch* lag in every capture); both lose nothing on the
wire. What remains un-attributed is which side stops first in anatomy B —
the sender's send path freezing vs the receiver's ack/window gate closing.
Discriminators were run in §16.9 (receiver dispatch stall: no wire effect;
receiver network-service freeze: one RTO-class pause, no cycle seeded).

Constraints check: still measurement-only — bench.html, run_redraw.py,
analyze_setup.py, analyze_clusters.py, run_etw.ps1 -RedrawAttempts, the stand's
--recv-stall-ms; no production code touched.

### 16.9 Directed round 2: localization ladder, receiver-gate causality, JS-path exculpation (2026-12-10) [MEASURED]

Follows the user-directed plan after §16.8: (1) localize the state that
survives RTCPeerConnection recreation, (2) correlate the anatomy-B burst
boundaries with the JS send path, (3) test the receiver-window hypothesis
causally, (4) keep T3-RTX/SACK-gap at candidate strength, (5) keep the
portable stand buildable from sources.

#### 16.9.1 Where the slow draw lives (run_localize.py, localize-eo3.json)

Ladder of destruction, 2-3 probes per level, 4 MiB, Edge sender → Opera
receiver; process identity (renderer pids, network-service pid) verified via
psutil at every level:

| level | verified change | rates MiB/s |
|---|---|---|
| L0 fresh launch | — | 10.35-10.42 |
| L1 page.reload() both sides | nothing (same pids) | 9.16-10.46 |
| L2a new tab, sender | sender renderer 44948→45480, NS same | **6.11-6.50** (persistent shift) |
| L2b new tab, receiver | receiver renderer, NS same | 6.05-6.40 |
| L2c same-page cross-origin nav | same renderer (same-origin port) | 6.03-6.41 |
| L3 new context, sender | sender renderers 12588/25660, NS same | 6.16-9.58 |
| L4 kill one sender renderer | Edge tree death under playwright CDP target loss | n/a (blocked) |
| L5 kill network service | NS can restart without the browser (39152→44356, run 1), but with a live page untested in eo3 | n/a |
| L6 restart sender browser | new browser root/renderers/NS | 8.87-10.24 (redrawn) |

- The slow draw **survives every sub-browser boundary playwright can cross**:
  reload, new tab on either side, new context, and a new renderer process —
  with the network service untouched throughout. A browser restart redraws.
- Replacing the sender's renderer **permanently shifted the state 10.4 →
  6.2** (both anatomy-A values, never into fast): sub-states move on process
  events; the draw (fast vs slow family) does not redraw.
- The draw is **not strictly session-sticky**: `wgstall-oo-base` (oo, no
  stall) went 1.50/1.70 → **63.29 MiB/s on attempt 3** of the same page pair,
  and redraw-oo run 1 had flipped fast→slow the same way. Combined with
  §15.9's launch-time localization: the state tracks a minutes-scale host
  window while the session lives inside it; process restart redraws, and the
  window can also flip under a live session.
- Playwright blocks the kill-ladder below L4 (a non-persistent page's CDP
  target dies with its renderer); L6 covers the ladder top. NS restart with a
  live page remains untested.

#### 16.9.2 Receiver JS dispatch stall: null result (bench.html recvStallMs)

`--recv-stall-ms 20 --recv-stall-every 2` (busy-wait the receiver renderer
main thread 20 ms every 2nd bulk frame — consumption cap ~3.2 MiB/s if it
reached the wire): Edge→Opera rates 6.33-6.74 vs baseline 6.01-6.31 —
**unchanged**; the received bytes simply lag in the dispatch queue. Renderer
JS lag does not backpressure the mojo pipe, does not drain a_rwnd, and has
zero wire effect. Page callbacks are exonerated from the window gate entirely
(consistent with §16.8.3's instant-receiver acks).

#### 16.9.3 Receiver network-service freeze: the causal gate test

Socket owner verified first (`port_owner.py`): the nominated pair's UDP port
is owned by the receiver's `network.mojom.NetworkService` utility process;
psutil suspend/resume verified (`stopped` while suspended).
`--ns-freeze-ms 400 --ns-freeze-after-ms 400` suspends the receiver NS once,
400 ms into the transfer (nsfreeze-{eo2,oo2}-400.json; the first
nsfreeze-{eo,oo}-400 runs froze during the connect sleep — superseded):

| pairing | rate | receiver dead airs (JS gaps) |
|---|---|---|
| eo (anatomy A) | 6.6-6.8 → 5.00-5.07 | exactly 2 per attempt: the usual ~130-145 ms + **the forced one 462-472 ms** = freeze 400 + ~65-70 ms drain; **no cascade**, A stays A |
| oo (anatomy B) | 3.06-3.58 (already slow) | forced dead airs **737-762 ms** = freeze 400 + ~340-360 ms extra sender-side recovery (≈ one more rto_min); spontaneous 403-430 ms parks continue unchanged |

A hard receiver gate (acks and window closing together) costs exactly one
RTO-class pause and does **not** seed the repeating cycle. In A the sender
recovers instantly; in B the same freeze costs ~350 ms extra — B carries a
sender-side condition the freeze does not create. Receiver starvation alone
is not sufficient for anatomy B.

#### 16.9.4 The ~410 ms park: what can and cannot be claimed

- The "52/52 tail ACKED" discriminator proves only that a SACK arrived
  0.06-0.1 ms after the tail DATA — not that cumulative TSN closed. SACK
  contents (gap blocks, duplicate TSNs) are invisible through DTLS, so
  whether outstanding was empty at each park is **unknown**.
- dcSCTP has **no zero-window probe timer** (none in net/dcsctp), but
  implements RFC 4960 §6.1 rule B: with outstanding empty, ONE DATA chunk may
  always be sent regardless of rwnd = 0 (`retransmission_queue.cc:472-478`).
  An rwnd = 0 park with empty outstanding therefore cannot be a 400 ms timer
  wait — the socket would ping single chunks at send-opportunity cadence.
- `StartT3RtxTimerIfOutstandingData` arms t3-rtx only with outstanding > 0
  (`retransmission_queue.cc:208-221`); the timer stops on cumulative progress.
- A 403-430 ms park thus requires an armed timer, and the only candidate is
  t3-rtx on non-empty outstanding — i.e., tail SACKs that left gap blocks
  open (the 130 B small-packet class remains the correlate). This stays a
  **candidate, not proven**: TSN-level content is not observable through
  DTLS and getStats exposes no cwnd. The standing rule: T3-RTX/SACK-gap is
  not treated as proven from timing and packet sizes (applies to §16.8.3
  point 4 as written there).

#### 16.9.5 Burst boundaries vs the JS send path (oo-quiet-169b.json)

oo anatomy-B session, 8 MiB probes, sender bufferedAmount sampled at 100 ms
(probeSend now records the series): during every dead air the sender's
bufferedAmount is stuck at ~0.9-1.0 MiB (no run at 0 longer than 100 ms in
any attempt), bpWaitMs 2278-2652 ms ≈ the whole attempt, bpWaits 12 — the JS
pump is blocked on `bufferedamountlow` with a full buffer for the entire
transfer, and burst boundaries are its refill wakeups (highWater 1 MiB,
threshold 0.5 MiB ≈ the ~440-packet bursts). The JS send path is fully
exonerated: it is always ready and waiting; the parks live in the stack.
Receiver gaps in the same attempts: 404-443 ms, 5-6 per attempt.

#### 16.9.6 Status of the directed round-2 items

1. Localization — done (16.9.1): survives reload/tab/context/renderer;
   restart redraws; the state itself flips at host-window scale mid-session.
2. Burst boundaries vs bufferedamountlow/send()/UDP — done at JS granularity
   (16.9.5): boundaries = bufferedamountlow refills, pump drain-blocked
   throughout; chunk-level correlation would need decrypted SCTP (unavailable).
3. a_rwnd vs cwnd vs delivery lag — separated causally (16.9.2/16.9.3): JS
   delivery lag cannot close the window; a forced receiver stop costs one
   RTO-class pause and does not seed B.
4. T3-RTX/SACK-gap — kept at candidate strength (16.9.4); §16.8.3 wording
   corrected.
5. Portable stand with sources — done this round: portable/src/{real.cpp,
   sim.cpp, shim, build.ps1} + README instructions; `--drop-every`
   reproduces the RTO signature directly (t3-rtx ×15, cwnd min 1191 = 1×MTU,
   collapse to 0.092 MiB/s at 1/300 loss).

Next open: catch a fast→slow flip in one ETW trace (host-window dependent;
a window did reopen today — wgstall-oo-base attempt 3); the gap-block-tail
attribution may need a loopback build with SCTP debug logging (outside the
portable bench's scope).

Constraints check: measurement-only — run_localize.py, run_redraw.py
(recv-stall/ns-freeze/gaps/bufferedSeries), bench.html (recvStallMs,
probeSend sampler), .local scripts (port_owner.py, gap_anatomy.py,
burst_correlate.py), the stand's --drop-every; no production code touched.

## 17. Direct SCTP instrumentation: TextPcapPacketObserver, stock-CfT attempt, in-association switching, diagnostic patch (2026-12-10)

User-directed next stage: instrument SCTP directly instead of widening the
JS-experiment matrix. (1) verify `TextPcapPacketObserver` and its
`RTC_LOG_CHECK_LEVEL(LS_VERBOSE)` activation gate in the exact revision and try
stock-CfT logging via `--enable-logging`/`--vmodule` before any Chromium
rebuild; (2) if logs are available, extract DATA TSN / cumulative TSN ACK /
gap ACK blocks / a_rwnd / retransmissions and map them onto every ~410 ms dead
window; (3) test fast/slow switching inside one continuously existing
association with fresh associations as control; (4) identify the event that
precedes the first collapse; (5) if stock logging is unavailable, prepare a
minimal diagnostic Chromium patch for cwnd / outstanding_bytes / a_rwnd /
ssthresh / timers. Standing rule honored: a duration match is not T3-RTX proof.

### 17.1 Source verification at the exact revision [CONFIRMED]

Pin fb1c41a93d92d4188f068f437d80ef2c4b50c3a9 (Chromium 158.0.8127.107,
sources in `.local/dcsctp-src-r158/`, Chromium-side fetches in
`.local/chromium-r158/`):

- `net/dcsctp/public/text_pcap_packet_observer.{h,cc}` — exists. It prints ALL
  sent/received packets at `LS_VERBOSE` via
  `RTC_LOG(LS_VERBOSE) << "\n" << webrtc::Text2Pcap::DumpPacket(...) << " # SCTP_PACKET " << name_`;
  the observer fires at the SCTP layer, ABOVE DTLS, so the dump is plaintext
  SCTP (DATA TSNs, SACK cum TSN / gap blocks / a_rwnd / dup TSNs are decodable).
  Dump format: `O|I HH:MM:SS.mmm 0000 <hex bytes>` (`rtc_base/text2pcap.cc`).
- The socket takes a `PacketObserver`; **Chromium itself creates the observer**:
  `media/sctp/dcsctp_transport.cc:219-223` —
  `if (RTC_LOG_CHECK_LEVEL(LS_VERBOSE)) packet_observer = make_unique<TextPcapPacketObserver>(debug_name_);`
  evaluated once at `Start()`, i.e. at association setup; logging enabled later
  cannot attach to an existing association.
- The gate maps to Chromium's per-file vlog level: in the Chromium build
  (`LOGGING_INSIDE_WEBRTC`, `third_party/webrtc/rtc_base/BUILD.gn:507-542` swaps
  in `third_party/webrtc_overrides/rtc_base/logging.{h,cc}`),
  `RTC_LOG_CHECK_LEVEL(sev)` = `CheckVlogIsOn(sev, __FILE__)` =
  `WebRtcVerbosityLevel(sev) <= logging::GetVlogLevelHelper(__FILE__)`, and
  `WebRtcVerbosityLevel(LS_VERBOSE) == 1`. So the observer activates when the
  calling file's effective vlog level ≥ 1, i.e. `--v=1` or a matching
  `--vmodule` entry (the overrides header explicitly documents `--v/--vmodule`).
  File logging with `--vmodule=*/webrtc/*=1` alone yielded no packet
  records in the §19 control. Use the measured `--v=1` configuration.
- Binary check: CfT 158.0.8127.107 `chrome.dll` contains `SCTP_PACKET` and
  `..\..\third_party\webrtc\net\dcsctp\public\text_pcap_packet_observer.cc`
  (one occurrence each) — the observer path is compiled into stock builds.

### 17.2 Stock-CfT logging attempt [MEASURED — stderr only]

Runs (CfT 158.0.8127.107 ↔ CfT, 8/4 MiB A=B, stderr surfaced via playwright
`DEBUG=pw:browser`, harness gained `--extra-arg`/`--browser-stderr`,
measurement-only): evidence `.local/sctplog/cft-vmod1.console.txt` (duplicated
to `evidence/sctplog-cft-vmod1.console.txt`) and
`evidence/sctplog-cft-v1-analysis.txt`.

- `--enable-logging=stderr --vmodule=*/webrtc/*=1` (the suggested flags):
  zero `SCTP_PACKET` records; only WARNING-level output appears.
- Control `--enable-logging=stderr --v=1`: **36 602 stderr lines / 4.4 MB of
  VLOG output — the VLOG machinery works in the official build — but every
  line is from the two browser root processes; zero lines from renderer or
  utility processes, zero `SCTP_PACKET`.**
- **Correction (§19).** The earlier source review missed
  [the Windows implementation of PassLoggingSwitches](https://chromium.googlesource.com/chromium/src/+/158.0.8127.107/content/browser/child_process_launcher_helper_win.cc#71).
  Official builds omit redirection of standard handles to children. The
  launcher passes verbosity flags and, for file logging, a duplicated file
  handle. It checks that neither logging destination switch has already been
  set. Copying these switches in the renderer/utility switch lists as in the
  original patch would conflict with these checks.
- Checked and also ruled out: the new `RTCDiagnosticLogging` API
  (`RTCPeerConnection.startDiagnosticLogging()`, blink 2026 → mojo
  `RTCLoggingDispatcher` → chrome `WebRtcLoggingController` → renderer
  `WebRtcLoggingAgent` → `blink::InitWebRtcLogging` → webrtc-override delegate).
  The delegate receives only `severity_ <= LS_INFO` messages
  (`~DiagnosticLogMessage`); packet dumps are `LS_VERBOSE` and excluded by
  design. dcSCTP production files have no INFO/WARNING logs for timers or
  congestion state (only the debug-only `RTC_DLOG` t3-rtx line), so this route
  cannot see the regime either.

**Result after §19.** Stock file logs expose packets. Direct timer and
congestion-state attribution still needs instrumentation.

### 17.3 In-association regime switching [MEASURED]

**Evidence correction (§18.1).** The fast Opera phase snapshots predate the scheduled
receiver freezes. Rates measure enqueue time, gaps are cumulative, and c11/c12 share one
association. The mid-transfer freeze and independent-redraw claims below remain open.

Tooling (measurement-only): `run_inassoc.py` — ONE offer/answer/complete, then
K phases probing the SAME association: base ×2, idle 10 s → probe, receiver NS
freeze 400 ms and 700 ms mid-transfer (the ≥ rto_min variant forces a real
RTO-class recovery in the sender), receiver JS stall 20 ms/frame, dribbled sender input
(`bench.probe(..., {dribble: true})`, one 64 KiB frame per 10 ms — the §16.4
growth-gate's "dribbled input" pattern), burst-after-dribble, idle again, then
fresh associations as redraw control. `bench.html` gained `setRecvStall()` and
the probe dribble mode. Evidence: `evidence/inassoc-{oo1,oo2,eo1}.json`
(+ `.local/inassoc-*.console.txt`).

Opera↔Opera (2/2 runs, anatomy-B draws):

| phase | oo1 | oo2 |
|---|---|---|
| p01 base (fresh association) | 1.76 MiB/s, 5 dead airs 409.7–452.6 ms | 1.33 MiB/s, 7 dead airs 406.3–451.5 ms |
| p02 base | 10.47 (transitional) | **49.81 — fast** |
| p03 idle 10 s → probe | **56.90 — fast** | 59.26 |
| p04/p05 NS freeze 400/700 ms mid-transfer | 47.85 / 59.08 | 48.66 / 57.72 |
| p06 receiver JS stall 20 ms/frame | 61.92 | 53.05 |
| p07 dribble input 2 MiB | 4.04 (input-limited) | 3.99 |
| p08 burst after dribble | 58.31 | 59.70 |
| p09/p10 post, idle again | 42.60 / 49.44 | 50.51 / 59.88 |
| c11 NEW association (control) | 2.14 — slow, 0 new airs ≥200 ms | 1.81 — slow, 0 new airs ≥200 ms |
| c12 second probe on c11 association | 10.64 (one 403.1 ms air) | 42.69 — fast |

Findings:

1. **[CONFIRMED — the fast/slow switch happens inside one association.]**
   The slow→fast flip occurred on the SAME RTCPeerConnection in 2/2 runs:
   oo2 escaped between p01 and p02 (p02's first 300 ms already ran at 49.8 —
   the escape completed between probes, with no traffic in between); oo1 was
   transitional in p02 and fast from p03 onward. This refines §15.9/§16.8.2:
   the regime is not only drawn per launch/window — an association that started
   collapsed can escape in place, and today that took 1–2 probes (4–8 MiB of
   deep-bulk traffic), versus yesterday's redraw-oo pin (9–10 attempts × 4 MiB
   without escape). The odds of escaping are therefore window-dependent, but
   the escape itself is an in-association event.
2. **[MEASURED — later bulk probes continued to enqueue quickly.]** The fast
   Opera associations reported later bulk enqueue rates of 42–62 MiB/s after
   idle, the scheduled freezes, receiver JS stall, and the dribble phase.
   The fast phase measurements preceded the actual freeze. The accumulated
   gaps can include time between probes, so this series leaves fast-mode
   stability under a verified in-flight freeze open (§18.1).
3. **[MEASURED — fresh associations re-draw the collapsed start.]** The
   redraw control drew the slow state again in both runs (first300
   1.59–1.87 MiB/s; first300 of every first probe was 1.16–1.87) — the
   collapsed starting state exists from the first bytes of a new association,
   with no wire-visible loss (§16.8.1 stands) and no mid-transfer seed event:
   the discriminating event is inside the stacks at setup, still invisible
   without the §17.4 patch.
4. **Anatomy A (Edge→Opera) is in-association invariant** (1 run): every
   phase 3.2–8.5 MiB/s, first300 5.7–7.8; no flip to fast from idle, forced
   T3-class freezes, receiver stall, dribble+burst; redraws stayed pinned
   (6.47/7.25). No dead airs except the forced ones (414.4/705.4 ms) and the
   idles — the A-vs-B wire-anatomy split (§16.8.3) reproduced live.
5. **The ~410 ms dead windows appeared live again** (406.3–452.6 ms, 5–7 per
   4 MiB probe in the collapsed phase, with per-phase `bufferedAmount` series
   recorded). Attribution status unchanged per the standing rule (§16.9.4):
   timing ≈ `rto_min` is not proof. What today's data adds: the ≥rto_min
   forced freeze produces exactly one RTO-class recovery pause (causal, wire
   visible) — while the spontaneous parks still lack direct TSN/timer
   attribution. §17.4's timer lines are the instrument that will settle it.

### 17.4 Minimal diagnostic Chromium patch [updated in §19]

The [current patch](../experiments/webrtc/patches/dcsctp-diag-logging.patch)
replaces the draft reviewed in §18.3. Apply only this version. All nine
paths are inside WebRTC. The original renderer/utility switch edits have
been removed. See §19 for the capture contract and scope of validation.

### 17.5 Status of the directed questions after this round

1. **Stock logging**: stderr failed (§17.2). File logging worked (§19.1).
2. **TSN/SACK/a_rwnd/rtx extraction**: the §18.3 parser defects are corrected.
   §19 documents the independent fixtures and end-to-end checks.
3. **Fast/slow inside one association**: sustained increases in enqueue rate
   observed in two Opera sessions (§17.3). Phase-local receiver measurements
   and a verified in-flight freeze are still required (§18.1).
4. **First-collapse event**: unchanged formally — no wire-visible loss, no
   mid-transfer seed (§16.8.1); the collapse exists from the first bytes of a
   fresh association (§17.3(3)); attribution of the parks needs the §17.4
   build. The standing rule stands: 406–453 ms ≈ `rto_min` timing is a
   candidate signature, not proof.
5. **Diagnostic patch**: prepared, self-consistent with the pin sources,
   awaiting the build decision.

Constraints honored: measurement-only — `run_inassoc.py`,
`analyze_sctp_log.py`, `bench.html` (setRecvStall, dribble probe),
`run_dc_matrix.py` (--extra-arg/--browser-stderr), the patch text under
`experiments/webrtc/patches/`; no production code touched. Evidence:
`evidence/inassoc-{oo1,oo2,eo1}.json`, `evidence/sctplog-cft-vmod1.console.txt`,
`evidence/sctplog-cft-v1-analysis.txt`; raw consoles and net-log stay under
gitignored `.local/`.

## 18. Follow-up audit of the measurement tools (2026-12-12)

**Current diagnosis.** The 2 GiB mixed-room E2E run measured 1.587× with an approximately
190 s gap between the end of HTTP and the last client starting export. The E1 repeat
measured 1.686×. Two local all-Opera E2E runs measured 2.637× and 2.720× with a 0.2 s
group P2P tail and verified saved copies. The isolated DataChannel benchmark reproduced
slowness without the application scheduler, OPFS, or SignalR. Later it also reproduced
slowness on Opera↔Opera. Keep the two wire patterns from §16.8.3 separate in analysis:
sustained shallow bursts and fast bursts separated by roughly 410 ms of silence.
Their causes remain open. The 410 ms timing is consistent with `rto_min`. Direct timer
and TSN evidence is still needed to attribute the spontaneous pauses to T3-RTX.
[Mixed-room acceptance](ACCEPTANCE.md#итоговый-замер-на-файле-от-2-гиб) · [Local E2E results](#111-results) ·
[Wire patterns](#1683-etw-across-the-redraw-session--anatomy-of-the-deep-slow-state-measured)

### 18.1 Phase timing and the redraw control

`run_inassoc.py` schedules the receiver process suspension 400 ms after starting each
freeze probe. In both fast Opera↔Opera sessions the harness had already read the
receiver byte counter before the scheduled suspension:

| Evidence | Phase | Last sender `send()` | Receiver counter read by |
| --- | --- | ---: | ---: |
| `inassoc-oo1.json` | p04 | 83.6 ms | 86.3 ms |
| `inassoc-oo1.json` | p05 | 67.7 ms | 70.5 ms |
| `inassoc-oo2.json` | p04 | 82.2 ms | 84.6 ms |
| `inassoc-oo2.json` | p05 | 69.3 ms | 72.2 ms |

The sender's `attemptMs` ends at the final enqueue. The receiver can still be
processing data. For example, the first 4 MiB probe in `oo1` recorded 2,555,904 B
received when sampled. Receiver gaps and buffered samples accumulate across phases,
and gaps can span idle intervals or the end of an earlier probe. The probe's
`first300Rate` can also be the whole-probe enqueue rate when enqueueing ends before
300 ms. An increase in enqueue rate on the same connection remains observable.
Whether the fast mode survives a verified mid-transfer freeze, whether exactly one
recovery pause follows a freeze, and when the slow-to-fast transition completes on
the wire all need a repeat. Also, `c11_redraw` and `c12_redraw2` use the same second
association. Count `c12` as its second probe.
[Probe code](../experiments/webrtc/bench.html#L312) ·
[Phase runner](../experiments/webrtc/run_inassoc.py#L57) ·
[Opera evidence 1](../experiments/webrtc/evidence/inassoc-oo1.json) ·
[Opera evidence 2](../experiments/webrtc/evidence/inassoc-oo2.json)

### 18.2 The 16 MiB timeout

Both shape runs ended with 16,777,216 of 67,108,864 expected payload bytes delivered
and `send.done=false`. The sender's sampled `bufferedAmount` fell to zero and
remained zero for about 375 s. The claim that it never crossed the low-water
threshold is contradicted by the samples. One candidate is a synchronous
`send()` error. `bench.start()` catches the rejection and logs it to the page
without exposing a failed state to the Python completion loop. Check the actual
exception, last successful frame, and low-water event sequence on repeat. This
timeout used a 16 MiB high-water mark. The production mark is 1 MiB.
[Edge shape run](../experiments/webrtc/evidence/cross-m2-e-hw16777216-shape.json) ·
[Opera shape run](../experiments/webrtc/evidence/cross-m2-o-hw16777216-shape.json) ·
[Error path](../experiments/webrtc/bench.html#L384)

### 18.3 SCTP parser validation before a Chromium build

**Original findings, resolved in §19.** The following describes the pre-fix version.

- **SACK layout.** The parser reads two 32-bit values per gap block. RFC 9260 and
  the pinned dcSCTP source use two 16-bit offsets. Feeding the RFC example
  (`cum_tsn=12`, `a_rwnd=4660`, gaps `(2,3)` and `(5,5)`) yielded one block
  `(131075,327685)`. The self-test encodes the same incorrect format as the parser.
  Use the RFC packet as a fixture and add coverage for duplicate TSNs. Verify I-DATA
  against the pinned source as well. Its chunk type is 64, while the parser uses 2.
  [Parser](../experiments/webrtc/analyze_sctp_log.py) ·
  [RFC 9260 §3.3.4](https://www.rfc-editor.org/rfc/rfc9260#section-3.3.4) ·
  [RFC 8260 §5.1](https://www.rfc-editor.org/rfc/rfc8260#section-5.1)
- **Timer attribution.** An offline fixture with two outbound DATA packets 415 ms
  apart and a `t3-rtx` log line between them produced a timer census of one and
  `events_inside: 0`. The timer and congestion-change records lack timestamps,
  and metrics output uses `t_ms: null`. Use a comparable time base and association
  identity across DATA, incoming SACK, timer, and window events. Check a fixture
  with two associations so a timer in one cannot be credited to a pause in the other.
  A timestamped timer hit should be traceable to the subsequent retransmitted TSN
  before using it as evidence for the proposed mechanism.
  [Log parser and summary](../experiments/webrtc/analyze_sctp_log.py)

### 18.4 Next experiments in order

1. **Repeat the single-association probe with complete delivery accounting.**
   Give each phase its own ID, byte counters, and frame-gap samples. Require the
   receiver to confirm its last frame before starting the next phase. Report
   sender enqueue time, receiver delivery time, and time to acknowledgement
   separately. Trigger suspension after confirmed receiver progress during a
   sufficiently long transfer. Record the actual suspension and resumption
   times and confirm that payload remains outstanding during suspension. Use a
   paired run with the same phase order and idle times and no suspension.
   Record the association identity for every claimed independent redraw.
2. **Compare one-PC and split-host results.** Run the same browser builds and
   payload on the original PC and then across two physical PCs on a direct LAN.
   Swap sender/receiver hosts and browser assignments, interleave test conditions
   across the same time windows, and preserve the selected ICE pair and receiver
   goodput per direction. Record how often each wire pattern occurs. Use
   `transport.selectedCandidatePairId` to identify the route instead of picking
   the first candidate pair. The portable harness was verified on the original
   host. The exploratory split-host evidence is now in §20.
   [Portable bench](../experiments/webrtc/portable/README.md) ·
   [Open separate-PC acceptance](ACCEPTANCE.md)
3. **Use the diagnostic build if direct attribution is still needed.** Validate
   the parser and clocks first. For a fast and a slow association, capture from
   setup through the first spontaneous pause and join DATA TSNs, incoming SACKs,
   window and outstanding bytes, timer fires, and retransmissions. Check that the
   instrumented build reproduces the same receiver throughput and pause pattern
   before interpreting the trace.
4. **Verify the product separately.** After a proposed fix, rerun the mixed-browser
   2 GiB scenario through the normal application entry points with the agreed
   acceptance pacing. Report solo time, time until the last saved copy, their ratio,
   and independent SHA-256 for each copy. The all-Opera local result establishes a
   fast reference. The mixed-browser speed target and separate-PC checks remain open.

This documentation update draws on code review, saved browser and application
E2E evidence, and offline parser checks. The browser and E2E repeats above are open.

## 19. Pre-build scope and acceptance (2026-12-12)

User decision: §18.3 only. Keep the two-PC comparison open. No Chromium build,
§18.1/§18.2 repeats, product changes or change to the §16.9.4 attribution rule.
The local browser smoke tests below check the parser input and the need for the
original patch’s logging changes.

- Check the parser against independent wire bytes for the RFC 9260 §3.3.4 example,
  duplicates, DATA, both forms of I-DATA, INIT ACK, padding and malformed lengths.
- Use one socket clock and explicit association identity for packets, timer
  expirations, T3 window changes and samples. Separate incoming SACKs from sent
  SACKs. Show the DATA on both sides of each gap, the intervening events and
  the exact repeated TSN if present. Test overlapping 415 ms gaps on two sockets,
  including equal timestamps and a negative control without a retransmission.
- Check the patch against the pinned sources. Exercise the trace producer and
  parser CLI together using the native loopback stand with real UDP and timers.
  Leave full Chromium compilation, capture from that build and attribution of
  spontaneous browser stalls to future browser runs.

### 19.1 Stock Windows capture [verified]

[Evidence summary](../experiments/webrtc/evidence/sctp-prebuild.json) ·
[Parser](../experiments/webrtc/analyze_sctp_log.py) ·
[Independent tests](../experiments/webrtc/test_analyze_sctp_log.py)

The original §17.2 stderr result did not test the Windows file handle path.
With two fresh headless Chrome for Testing 158.0.8127.107 profiles, 1 MiB A→B,
64 KiB frames and control pings off, both file-logging trials delivered all
16 frames. Renderer command lines included `--enable-logging=handle`, a log
handle and the requested verbosity switch in both trials.

| Flags passed to each browser | SCTP records A / B | Result |
| --- | ---: | --- |
| `--enable-logging --vmodule=*/webrtc/*=1` | 0 / 0 | WebRTC info messages only, cause of missing packet messages unresolved |
| `--enable-logging --v=1` | 1671 / 1671 | Parsed both files and matched raw SCTP bytes, including multiplicity, for 1112 packets A→B and 559 B→A |

A sent 1117 binary DATA chunks totaling 1,048,576 bytes plus two DCEP
OPEN chunks totaling 32 bytes. A saw 554 incoming SACKs and sent two.
The one ≥200 ms gap on A was 1994 ms between channel setup and the start
of bulk transfer, consistent with the harness's two-second setup wait.
This illustrates why gap duration on its own cannot identify a timeout.
No timer or window records are expected from stock CfT.

Reproduce from `experiments/webrtc` with `$cft` pointing to the tested
`chrome.exe`. Use a new tag for each run. Keep each profile log separate.

```powershell
$tag = "sctp-" + [guid]::NewGuid().ToString("N")
python run_dc_matrix.py --browser-a $cft --browser-b $cft --headless `
  --mib 1 --directions A=B --ctl-mode off --extra-arg=--enable-logging `
  --extra-arg=--v=1 --tag $tag --evidence ".local/$tag.json"
foreach ($slot in "A","B") {
  python analyze_sctp_log.py ".local/$tag/run-1/profile-$slot/chrome_debug.log" `
    --out ".local/$tag-$slot.json"
}
```

Use only isolated benchmark traffic. Raw logs include plaintext SCTP payloads
and browser command lines. Keep them under ignored `.local/`. The saved summary
contains counts, selected decoded metadata, line references and SHA-256 of
the source logs. Logging overhead makes these runs unsuitable for throughput comparisons.

### 19.2 Trace format and parser [verified offline]

- `python analyze_sctp_log.py --selftest` passed 12 tests. Literal bytes implement
  the [RFC 9260 example](https://www.rfc-editor.org/rfc/rfc9260.html#section-3.3.4)
  and its duplicate-TSN variant. The parser reads two 16-bit offsets per gap
  and a 32-bit value per duplicate. [I-DATA](https://www.rfc-editor.org/rfc/rfc8260.html#section-2.1)
  uses type 64 and a 20-byte header with MID and PPID or FSN selected by
  the B bit. Type 2 is INIT ACK. Invalid lengths and truncated packets fail
  parsing. Both layouts agree with the pin's `sack_chunk.cc` and `idata_chunk.cc`.
- Stock `Text2Pcap::DumpPacket` computes hours by dividing milliseconds within
  one day by milliseconds per day, so the printed hour is always zero.
  Stock packet times are labelled `legacy`, partitioned by renderer PID when
  available, and never used to assign unscoped timers. A clock regression
  (including an apparent wrap) stops analysis.
- The [patch](../experiments/webrtc/patches/dcsctp-diag-logging.patch)
  keeps the text2pcap dump and appends the original socket `t_ms`, a per-socket
  packet counter and wire length. All `SCTP_DIAG` rows use the same
  `callbacks_.Now()` time base. The T3 change uses `now` passed by the TCB.
  A Windows PID and per-process socket serial qualify the transport name.
  Each subsequent TCB creation starts a new generation with fresh TSN history.
  Captures must start at setup. A counter discontinuity, mixed clocks, or
  reported failed send invalidates the capture.
- Timer records follow the running/generation check, before the expiration
  callback. `base_ms` is the configured base interval, not elapsed time.
  Window samples use the existing metrics and retransmission queue inside
  the socket on send and accepted SACK paths (10 ms throttle), plus a forced
  sample on TCB creation and timer fire. The sampler avoids re-entering the
  socket from an external send callback. The wire's advertised `a_rwnd`
  and the sender's current usable `rwnd` have separate fields.
- Gaps are between successive outbound DATA-bearing packets (default ≥200 ms).
  `windows` includes the preceding sample and incoming SACK, both boundary
  packets, and events between their log lines. Capture order breaks equal-ms
  ties. `t3_followups` shows the last incoming SACK, fire, actual change if
  logged and immediate next DATA, even for shorter gaps. A repeated TSN points
  back to its previous send. The parser does not infer a cause from this sequence.
  In the two-socket 415 ms fixture only the correct socket had a fire inside
  the gap. A timer followed by fresh DATA had no repeated TSN on that packet.

### 19.3 Native end-to-end check [verified, Chromium build pending]

`git apply --check` and application passed on the §17.1 pin (9 files, +84/−15).
Apply from Chromium `src` or use `git apply -p3` from `src/third_party/webrtc`.
The original Windows switch-list edits are absent. The native test compiled
the patched dcSCTP sources and packet observer with Zig 0.14.1 and the
[stand](../experiments/webrtc/portable/src/real.cpp) shims. In a scratch copy
of the stand, pass `std::make_unique<TextPcapPacketObserver>(name_)` to
`Create`, include `net/dcsctp/public/text_pcap_packet_observer.h`, set
`webrtc::LoggingLevel() = webrtc::LS_VERBOSE` before launching threads and
include `text_pcap_packet_observer.cc` and `rtc_base/text2pcap.cc` in the
real target. Parse the executable's stderr and compare with its own JSONL.
No prebuilt stand binaries were changed.

Both sockets used real UDP loopback and system timers. Common arguments
were `--mib 1 --pump-sync --dispatch-us 0 --seconds 30`. Each run delivered
1,048,576 bytes, also the sum of unique TSN payloads at A. The parser's
timer side, name and millisecond matched the stand's independent `t-fire`
records in every run.

| Additional args | Incoming SACKs at A | Gap blocks | Repeated TSNs | T3 fires | DATA gaps ≥200 ms |
| --- | ---: | ---: | ---: | ---: | --- |
| none | 346 | 0 | 0 | 0 | none |
| `--drop-first 1` | 494 | 12 | 1 | 0 | none |
| `--drop-every 300` | 714 | 353 | 3 | 0 | none |
| `--drop-first 11` | 477 | 0 | 11 | 1 | 498 ms |
| `--drop-every 1104` | 553 | 0 | 1 | 1 | 405 ms |

In the last run packet 1104 carried the final DATA (TSN 1791096962 at
179 ms). The last incoming SACK at 184 ms acknowledged through 1791096961
with no gaps. At 584 ms the stand fired T3 (584790 µs), the patch showed
876 outstanding bytes and cwnd 414453 → 1191, then the same TSN appeared
again. The observed 405 ms gap contains a 400 ms interval after the SACK.
This demonstrates the join under forced loss. Packet indices can vary.
The browser's spontaneous ~410 ms gaps still have no direct timer attribution.

Earlier exploratory native runs were excluded from this table. The stand's
async pump can enqueue beyond the requested length, and its dispatch queue
adds `dispatch_us * 1000` to a microsecond timestamp. The controls above
bound the byte count and avoid that conversion. The stand itself is unchanged.

**Remaining build check.** The native target does not compile
`media/sctp/dcsctp_transport.cc` or the Chromium logging overrides. After a
Chromium build, confirm that both profile logs contain packet counters,
matching socket IDs, TCB and sample records. Recheck the throughput and gap
pattern before interpreting any instrumented browser trace (§18.4).

## 20. Six-flow comparison across two physical PCs (2026-12-12)

**[MEASURED]** The slow WebRTC mode also reproduced across two physical PCs
on one private LAN. This series tests the isolated DataChannel workload.
It does not measure SwarmDownload file completion time.

The first PC ran Edge 159.0.4402.55 (A) and Chrome 158.0.8127.108 (B)
throughout. Its local Chrome 158.0.8127.108 (C) supplied the third participant
in the one-PC controls. The second PC supplied the third participant (R) in
the split runs and reported Edge 159 in its user agent. The exact remote
build was unavailable over LAN HTTP. The user authorized the browser
already installed on PC 2, so the exploratory run allowed a different
browser. Placement and browser build were varied together.

Runs 1, 4 and 5 used one PC. Runs 2, 3 and 6 used two PCs. Each fresh
mesh used three reliable ordered DataChannels, six concurrent directed
flows, 8 MiB per flow, frames up to 64 KiB, and 1 MiB / 512 KiB high- and
low-water marks. All 36 deliveries passed receiver-side byte comparison
(288 MiB total). The harness checked nominated UDP pairs and reciprocal
ports before and after transfer against the LAN candidates exchanged
during signaling. All 12 cross-host directions passed. The two A/B
directions in each run stayed on the first PC.

| Condition | Directions involving the third participant | Receiver goodput min / median / max (MiB/s) | Longest inter-frame gap | Gaps ≥400 ms | Time for all six flows (s) |
| --- | ---: | ---: | ---: | ---: | --- |
| One PC, A/B ↔ C | 12 | 1.101 / 1.625 / 2.458 | 4.148 s | 22 | 6.659, 7.335, 8.140 |
| Two PCs, A/B ↔ R | 12 | 0.722 / 1.061 / 1.574 | 5.470 s | 37 | 11.211, 10.537, 8.646 |

Slow delivery with multi-second pauses is possible over direct LAN
between two physical PCs. A multi-browser setup on a single PC is
therefore unnecessary for this reproduction. The speed difference
between these conditions cannot be attributed to placement alone.
The same-build split-host comparison and Chromium timer attribution
remain open. Receiver frame gaps do not identify a specific SCTP timer.

[Per-flow evidence](../experiments/webrtc/evidence/lan-two-pc-2026-12-12.json).
The raw run was saved under
`experiments/webrtc/.local/lan-lm1xhdh5/results.json` in the main checkout.
