# Per-attempt cluster analysis of an ETW trace spanning a redraw session
# (PERFORMANCE_AUDIT.md §16.8). The redraw driver runs K associations in one
# trace; on the wire they appear as K bulk clusters separated by ~2 s setup
# stalls. This script splits DATA-class sender sends into clusters and prints
# per-cluster: packet count, duration, rate, burst depth (DATA per SACK cycle),
# SACK cadence, receiver response latency — the per-attempt wire signature of
# fast vs slow states from a single trace.
#
# Usage: python analyze_clusters.py <dump.txt> --tag t --sender-sub opera
# Measurement-only.

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_etw import parse_dump, percentile, gaps, hist  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump')
    ap.add_argument('--tag', default='clusters')
    ap.add_argument('--sender-sub', default='opera')
    ap.add_argument('--receiver-sub', default='opera')
    ap.add_argument('--data-min', type=int, default=400)
    ap.add_argument('--split-ms', type=float, default=800.0,
                    help='gap between DATA-class sends that splits attempts')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    log = lambda m: print(m, flush=True)

    t = parse_dump(args.dump, ['msedge', 'opera', 'chrome'], log=log)
    spids = set(p for p, n in t.pids.items() if args.sender_sub.lower() in n.lower())
    rpids = set(p for p, n in t.pids.items() if args.receiver_sub.lower() in n.lower())
    events = []
    for i in range(len(t.udp_ts)):
        pid = t.udp_pid[i]
        if pid not in spids and pid not in rpids:
            continue
        d = t.udp_dir[i]
        lp, rp = t.udp_lport[i], t.udp_rport[i]
        if d == 0:
            lp, rp = rp, lp
        events.append((t.udp_ts[i], d, pid, t.udp_size[i], lp, rp))

    # A redraw session uses a FRESH 5-tuple per attempt, so the flow cannot be
    # keyed on one port pair. Assign each packet to (sender pid -> receiver pid)
    # by port ownership: a port belongs to a pid if that pid was ever seen
    # sending or receiving on it. Sender = the pid emitting DATA-class packets.
    ports_of = defaultdict(set)
    for ts, d, pid, sz, lp, rp in events:
        ports_of[pid].add(lp)
    pair_bytes = defaultdict(int)
    for ts, d, pid, sz, lp, rp in events:
        if d == 1 and sz >= args.data_min:
            for rpid in rpids - {pid}:
                if rp in ports_of[rpid]:
                    pair_bytes[(pid, rpid)] += sz
    if not pair_bytes:
        log('FATAL: no DATA volume found')
        return
    (spid, rpid), _ = max(pair_bytes.items(), key=lambda kv: kv[1])
    sport = ports_of[spid]
    rport = ports_of[rpid]

    data_ts, data_sz, data_tuple = [], [], []
    small_at_sender = []
    recv_at_recv = []
    sack_out = []
    for ts, d, pid, sz, lp, rp in events:
        if pid == spid and d == 1 and sz >= args.data_min and rp in rport:
            data_ts.append(ts); data_sz.append(sz); data_tuple.append((lp, rp))
        elif pid == spid and d == 0 and sz < args.data_min and lp in sport:
            small_at_sender.append(ts)
        elif pid == rpid and d == 0 and sz >= args.data_min and rp in sport:
            recv_at_recv.append(ts)
        elif pid == rpid and d == 1 and sz < args.data_min and rp in sport:
            sack_out.append(ts)
    log(f'flow {spid} -> {rpid}; DATA sends {len(data_ts)}, '
        f'SACK-class at sender {len(small_at_sender)}, '
        f'tuples used: {len(set(data_tuple))}')

    # split into attempt clusters
    clusters, start = [], 0
    for i in range(1, len(data_ts)):
        if data_ts[i] - data_ts[i - 1] >= args.split_ms * 1000:
            clusters.append((start, i)); start = i
    clusters.append((start, len(data_ts)))
    log(f'{len(clusters)} attempt clusters (split at >= {args.split_ms} ms gaps)')

    out = []
    for ci, (lo, hi) in enumerate(clusters, 1):
        ts_c = data_ts[lo:hi]
        t0, t1 = ts_c[0], ts_c[-1]
        dur_ms = (t1 - t0) / 1000.0
        mib = sum(data_sz[lo:hi]) / 1048576.0
        rate = mib / (dur_ms / 1000.0) if dur_ms > 0 else 0
        sacks = [x for x in small_at_sender if t0 <= x <= t1]
        # burst depth: DATA emitted between consecutive SACK arrivals
        seq = sorted([(x, 'S') for x in sacks] + [(x, 'D') for x in ts_c])
        depths, d_since = [], 0
        for _, kind in seq:
            if kind == 'D':
                d_since += 1
            else:
                depths.append(d_since); d_since = 0
        recvs = [x for x in recv_at_recv if t0 <= x <= t1]
        resp = []
        si = 0
        for x in recvs:
            while si < len(sack_out) and sack_out[si] < x:
                si += 1
            if si < len(sack_out) and sack_out[si] - x < 1_000_000:
                resp.append((sack_out[si] - x) / 1000.0)
        sg = sorted(gaps(sacks, limit=2_000_000))
        row = {
            'cluster': ci, 'packets': hi - lo, 'mib': round(mib, 2),
            'durationMs': round(dur_ms, 1), 'rateMibPerSecond': round(rate, 2),
            'sacks': len(sacks),
            'depthP50': percentile(sorted(depths), .5), 'depthMax': max(depths) if depths else None,
            'sackGapP50Ms': percentile(sg, .5),
            'recvRespP50Ms': percentile(sorted(resp), .5),
        }
        out.append(row)
        log(f"attempt {ci}: {row['packets']} pkts {row['mib']} MiB in {dur_ms:.1f} ms = "
            f"{rate:.2f} MiB/s | sacks {len(sacks)} depth p50 {row['depthP50']} max "
            f"{row['depthMax']} | sackGap p50 {row['sackGapP50Ms']} ms | "
            f"recvResp p50 {row['recvRespP50Ms']} ms")
    dest = args.out or os.path.join(os.path.dirname(os.path.abspath(args.dump)),
                                    f'{args.tag}-clusters.json')
    with open(dest, 'w', encoding='utf-8') as f:
        json.dump(out, f, indent=1)
    log(f'wrote {dest}')


if __name__ == '__main__':
    main()
