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

Single flow, `--high-water` 0.25 / 1 / 4 / 8 MiB: Edge 4.9–6.4 MiB/s, Opera 17.8–21.7 MiB/s —
flat within noise on both builds, while threshold-event count varies 14 ↔ 340 per 64 MiB.
Threshold-event overhead is ruled out; 4–8 MiB buffers slightly *degrade* Edge (4.9–5.5).

**16 MiB sender buffer = permanent deadlock, both builds** (Edge ×3 timeouts + 1 shape
capture; Opera ×1 timeout + 1 shape capture; `--allow-timeout`): the sender enqueues 16 MiB
within the first second; the receiver receives all 16 MiB in ≈4 s (4.2–4.5 MiB/s during the
flush); then zero progress for the remaining ≈370 s. The wire is idle, the ctl channel stays
healthy (RTT p50 0.3–0.4 ms, n≈1516 of 1516 expected), event loop p99 ≈13 ms — yet the
sender-side `bufferedAmount` never reaches the low-water mark, so the `bufferedamountlow`
wait never resolves. Sender-side queue/accounting stall, not link congestion. The app's
`BUFFER_LIMIT` (1 MiB) sits far below the cliff; treat ≥16 MiB per-association buffering as
prohibited.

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
4. 16 MiB sender buffering deadlocks both builds identically (sender-side queue stall on an
   idle wire).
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
- **H3 (sender-queue accounting deadlock)**: the 16 MiB stall is a libwebrtc/usrsctp-common
  queue-accounting or cwnd-recovery defect (build-independent). Consistent with identical
  behavior on both builds; unverified.

### 14.8 Consequences

- **No app-side transport tuning can fix Edge/Chrome rooms on this host.** Frame size, sender
  buffer, and keepalive/ctl placement are all proven inert (14 configs, 46+ single-flow runs).
  The production choices (`FRAME = 64 KiB`, control on separate channels, `BUFFER_LIMIT`
  1 MiB) are exonerated as causes of the anomaly.
- All-Opera remains the only fast topology; §11 acceptance records stand; mixed-browser rooms
  stay blocked by the browser factor (§13.4).
- New hard constraint for any future buffering strategy: never exceed ≈8 MiB buffered per
  association; 16 MiB deadlocks permanently (§14.2).
- Mechanism search proceeds to plan item 6 (network traces, Windows network-filtering
  diagnostics, alternate builds) with a sharper target: a setup-time, per-association,
  host-influenceable mode with a measurable signature (ctl RTT p50 ≤18 ms vs ≥150 ms at the
  first probes).
- No production code changed in this step.