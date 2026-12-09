"""Summarize run_dc_matrix.py cross-browser evidence into comparison tables.

Reads one or more evidence JSONs and prints, per run: overall completion time,
then one row per directed flow grouped by browser pair — send rate, backpressure
wait, drain rate, receive rate, frame-gap percentiles, control-message RTT.
Aggregates medians per unordered browser pair across all given files.
Measurement-only.
"""

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

MIB = 1024**2


def browser_of(versions, slot):
    product = versions[slot].get("product") or ""
    executable = versions[slot].get("executable") or ""
    if "chrome" in executable.lower():
        return "Chrome"
    if "msedge" in executable.lower() or "edge" in executable.lower():
        return "Edge"
    if "opera" in executable.lower():
        return "Opera"
    return product or executable or slot


def pair_key(a, b):
    return tuple(sorted((a, b)))


def fmt(value, digits=1):
    return f"{value:.{digits}f}" if isinstance(value, (int, float)) else "n/a"


def summarize_run(evidence, run):
    versions = run["versions"]
    rows = []
    completion = 0.
    for name, dump in run["dumps"].items():
        for peer, conn in dump["conns"].items():
            send, recv, ctl = conn["send"], conn["recv"], conn.get("ctl")
            completion = max(completion, send["durationMs"] / 1000)
            sender_browser = browser_of(versions, name)
            receiver_browser = browser_of(versions, peer)
            # Receiver-side view of the same directed flow: peer's recv from us.
            recv_stats = run["dumps"][peer]["conns"][name]["recv"]
            rows.append({
                "flow": f"{name}->{peer}",
                "pair": pair_key(sender_browser, receiver_browser),
                "sender": sender_browser,
                "receiver": receiver_browser,
                "sendRate": send["rateMibPerSecond"],
                "bpWaits": send["bpWaits"],
                "bpWaitMs": send["bpWaitMs"],
                "drainRate": send["bpDrainRateMibPerSecond"],
                "recvRate": recv_stats["rateMibPerSecond"],
                "gapP50": recv_stats["gapP50"],
                "gapP99": recv_stats["gapP99"],
                "gapMax": recv_stats["gapMax"],
                "ctlP50": ctl["rttP50"] if ctl else None,
                "ctlP99": ctl["rttP99"] if ctl else None,
                "ctlMax": ctl["rttMax"] if ctl else None,
                "ctlN": ctl["pongsGot"] if ctl else 0,
                "durationMs": send["durationMs"],
            })
    label = f"{evidence['tag']} run {evidence['runs'].index(run) + 1}"
    print(f"== {label}: completion={completion:.1f}s states={evidence['config']['states']} "
          f"slots={{{', '.join(f'{s}:{browser_of(versions, s)}' for s in ('A', 'B', 'C'))}}}")
    for row in rows:
        print(f"  {row['flow']} ({row['sender']:>5}->{row['receiver']:<5}): "
              f"send {fmt(row['sendRate'], 2):>6} MiB/s | drain {fmt(row['drainRate'], 2):>6} MiB/s "
              f"bpWait {fmt(row['bpWaitMs'] / 1000, 1):>5}s/{row['bpWaits']} | "
              f"recv {fmt(row['recvRate'], 2):>6} MiB/s | "
              f"gaps p50 {fmt(row['gapP50'], 1):>6} p99 {fmt(row['gapP99'], 1):>7} max {fmt(row['gapMax'], 1):>8} ms | "
              f"ctl rtt p50 {fmt(row['ctlP50'], 1):>6} p99 {fmt(row['ctlP99'], 1):>7} max {fmt(row['ctlMax'], 1):>8} ms "
              f"(n={row['ctlN']})")
    return rows


def aggregate(rows):
    by_pair = defaultdict(list)
    for row in rows:
        by_pair[row["pair"]].append(row)
    print("== medians per unordered browser pair (all runs)")
    for pair in sorted(by_pair):
        group = by_pair[pair]
        field = lambda key: statistics.median([row[key] for row in group if row[key] is not None] or [0])
        print(f"  {pair[0]:>5} <-> {pair[1]:<5} n={len(group)}: "
              f"send {field('sendRate'):6.2f} MiB/s | drain {field('drainRate'):6.2f} MiB/s | "
              f"recv {field('recvRate'):6.2f} MiB/s | gap p50 {field('gapP50'):6.1f} p99 {field('gapP99'):7.1f} ms | "
              f"ctl rtt p50 {field('ctlP50'):6.1f} p99 {field('ctlP99'):7.1f} max {field('ctlMax'):8.1f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", nargs="+", type=Path)
    args = parser.parse_args()
    all_rows = []
    for path in args.evidence:
        evidence = json.loads(path.read_text(encoding="utf-8-sig"))
        for run in evidence["runs"]:
            all_rows.extend(summarize_run(evidence, run))
    aggregate(all_rows)


if __name__ == "__main__":
    main()
