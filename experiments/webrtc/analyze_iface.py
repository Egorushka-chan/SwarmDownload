"""Analyze the interface-binding matrix (iface-*.json) into per-binding rate tables.

Per run, per flow: the sender's browser build, the selected pair binding (local/remote IP
from the nominated candidate pair), the forced interface (from evidence.config.iface, or
"passive"), and the send rate. Aggregates:

- per (binding, sender build) medians for passive runs - tests whether the binding ICE
  selects predicts the rate,
- per (forced interface, topology) medians for forced runs - measures the per-interface
  rate directly for each build,
- the interfaces each peer offered (gatheredLocal) versus the pair it selected.

Measurement-only; see docs/PERFORMANCE_AUDIT.md plan item 6 / P1.
"""

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

MIB = 1024**2

IFACE_NAMES = {
    "192.168.3.": "wifi",
    "26.156.91.": "radmin",
    "172.23.96.": "defswitch",
    "172.21.64.": "wsl",
    "10.10.67.": "pritunl",
}


def build_of(product):
    if "Edg/" in product:
        return "Edge"
    if "8127.108" in product or "8127.107" in product:
        return "Chrome"
    if "OPR/" in product:
        return "Opera"
    return product


def selected_pair(conn):
    route = conn.get("route") or []
    for pair in route:
        if pair.get("localIp") or pair.get("remoteIp"):
            return pair
    return route[0] if route else {}


def binding_label(pair):
    local = pair.get("localIp") or "?"
    remote = pair.get("remoteIp") or "?"
    for prefix, name in IFACE_NAMES.items():
        local = local.replace(prefix, f"{name}(")
        remote = remote.replace(prefix, f"{name}(")
    return f"{local} -> {remote}"


def iface_of_ip(ip):
    if not ip:
        return "?"
    for prefix, name in IFACE_NAMES.items():
        if str(ip).startswith(prefix):
            return name
    return "other"


def flow_rows(evidence):
    config = evidence["config"]
    iface_map = config.get("iface") or {}
    forced = any(prefix for prefix in iface_map.values())
    rows = []
    for index, run in enumerate(evidence["runs"], start=1):
        for name, dump in run["dumps"].items():
            for peer, conn in dump["conns"].items():
                send = conn["send"]
                if send["bytes"] == 0:
                    continue
                pair = selected_pair(conn)
                rows.append({
                    "tag": evidence["tag"], "run": index,
                    "build": build_of(run["versions"][name]["product"]),
                    "forced": (iface_map.get(name) or "passive"),
                    "forcedName": IFACE_NAMES.get(iface_map.get(name) or "", "passive"),
                    "localIface": iface_of_ip(pair.get("localIp")),
                    "remoteIface": iface_of_ip(pair.get("remoteIp")),
                    "binding": binding_label(pair),
                    "rate": send["rateMibPerSecond"] or 0,
                    "ctlP50": (conn.get("ctl") or {}).get("rttP50"),
                    "gathered": sorted({iface_of_ip(c.get("address"))
                                        for c in (conn.get("gatheredLocal") or [])
                                        if c.get("address")}),
                    "timedOut": bool(run.get("timedOut")),
                })
    return rows, forced


def fmt(values):
    if not values:
        return "n=0"
    return (f"n={len(values)} median {statistics.median(values):6.2f} "
            f"min {min(values):6.2f} max {max(values):6.2f} MiB/s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", nargs="+", type=Path)
    args = parser.parse_args()
    passive_rows, forced_rows = [], []
    for path in args.evidence:
        evidence = json.loads(path.read_text(encoding="utf-8-sig"))
        rows, forced = flow_rows(evidence)
        (forced_rows if forced else passive_rows).extend(rows)
        for row in rows:
            timeout = " TIMEOUT" if row["timedOut"] else ""
            print(f"{row['tag']} r{row['run']}: {row['build']:5s} forced={row['forcedName']:8s}"
                  f" binding {row['binding']:42s} rate {row['rate']:6.2f} MiB/s"
                  f" ctl p50 {row['ctlP50'] or 0:7.1f} ms{timeout}")

    if passive_rows:
        print("\n== PASSIVE: rate grouped by selected binding (local iface) and sender build ==")
        groups = defaultdict(list)
        for row in passive_rows:
            groups[(row["localIface"], row["build"])].append(row["rate"])
        for (iface, build), rates in sorted(groups.items()):
            print(f"  {iface:10s} sender={build:5s}: {fmt(rates)}")
        offered = defaultdict(set)
        for row in passive_rows:
            offered[row["build"]].update(row["gathered"])
        for build, ifaces in sorted(offered.items()):
            print(f"  {build}: interfaces offered to ICE: {sorted(ifaces)}")

    if forced_rows:
        print("\n== FORCED: rate grouped by forced interface, topology, sender build ==")
        groups = defaultdict(list)
        for row in forced_rows:
            effective = row["localIface"] if row["localIface"] != "other" else row["forcedName"]
            groups[(row["forcedName"], row["build"], f"{row['build']}->{row['localIface']}")].append(row["rate"])
        for (iface, build, direction), rates in sorted(groups.items()):
            print(f"  forced {iface:10s} {build:5s}: {fmt(rates)}")


if __name__ == "__main__":
    main()
