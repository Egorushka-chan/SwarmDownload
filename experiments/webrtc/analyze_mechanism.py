"""Analyze the mechanism battery (cross-m*.json) into per-config comparison lines.

Per run: completion, per-flow rates (median + range), backpressure behavior, control RTT.
Per tag (2 runs): medians. Also derives a drain-shape signature from the 100 ms
bufferedAmount series: median per-sample drain while draining, and the share of samples
with no drain (stall share). Measurement-only.
"""

import argparse
import json
import statistics
from pathlib import Path

MIB = 1024**2


def median(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return statistics.median(values) if values else None


def analyze_run(evidence, run):
    versions = run["versions"]
    flows = []
    completion = 0.
    for name, dump in run["dumps"].items():
        for peer, conn in dump["conns"].items():
            send = conn["send"]
            if send["bytes"] == 0:
                continue  # direction-restricted: not a flow
            completion = max(completion, send["durationMs"] / 1000)
            series = send.get("bufferedSeries") or []
            drains = [series[i - 1][1] - series[i][1] for i in range(1, len(series))]
            drains = [value for value in drains if value > 0]
            stalled = sum(1 for value in drains if value < 1024)
            flows.append({
                "flow": f"{name}->{peer}",
                "rate": send["rateMibPerSecond"],
                "drainRate": send["bpDrainRateMibPerSecond"],
                "bpWaits": send["bpWaits"],
                "bpMaxMs": send["bpMaxMs"],
                "ctlP50": (conn.get("ctl") or {}).get("rttP50"),
                "ctlP99": (conn.get("ctl") or {}).get("rttP99"),
                "ctlSent": (conn.get("ctl") or {}).get("pingsSent"),
                "ctlGot": (conn.get("ctl") or {}).get("pongsGot"),
                "sampledDrainMib": statistics.median(drains) / MIB * 10 if drains else None,
                "stallShare": stalled / len(drains) if drains else None,
            })
    config = evidence["config"]
    label = f"{evidence['tag']} r{evidence['runs'].index(run) + 1}"
    hw = config["highWaterBytes"] / MIB
    marker = " TIMED OUT" if run.get("timedOut") else ""
    pings = config.get("ctlPings") or "both"
    print(f"== {label} hw={hw:g}MiB frame={config['frameBytes'] // 1024}KiB ctl={config.get('ctlMode')}/{pings}"
          f" dir={config.get('directions') or 'all'} completion={completion:.1f}s{marker}")
    for flow in flows:
        print(f"  {flow['flow']}: rate {flow['rate'] or 0:6.2f} MiB/s | drain {flow['drainRate'] or 0:6.2f} MiB/s"
              f" | bpWaits {flow['bpWaits']:4d} bpMax {flow['bpMaxMs'] / 1000:7.2f}s"
              f" | ctl rtt p50 {flow['ctlP50'] or 0:8.1f} p99 {flow['ctlP99'] or 0:8.1f} ms"
              f" sent/got {flow['ctlSent']}/{flow['ctlGot']}"
              f" | per-sample drain {flow['sampledDrainMib'] or 0:5.2f} MiB/100ms stallShare {flow['stallShare'] or 0:.2f}")
    return flows


def aggregate(flows_by_tag):
    print("== per-tag medians (runs pooled)")
    for tag, rows in sorted(flows_by_tag.items()):
        print(f"  {tag}: rate {median(rows, 'rate'):6.2f} MiB/s | drain {median(rows, 'drainRate'):6.2f}"
              f" | bpWaits {median(rows, 'bpWaits'):6.0f} | ctl rtt p50 {median(rows, 'ctlP50'):8.1f} ms"
              f" | per-sample drain {median(rows, 'sampledDrainMib'):5.2f} MiB/100ms | stallShare {median(rows, 'stallShare'):.2f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", nargs="+", type=Path)
    args = parser.parse_args()
    flows_by_tag = {}
    for path in args.evidence:
        evidence = json.loads(path.read_text(encoding="utf-8-sig"))
        for run in evidence["runs"]:
            flows = analyze_run(evidence, run)
            flows_by_tag.setdefault(evidence["tag"], []).extend(flows)
    aggregate(flows_by_tag)


if __name__ == "__main__":
    main()
