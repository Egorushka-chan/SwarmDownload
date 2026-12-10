"""Analyze Chromium net-log dumps (run_dc_matrix.py --net-log) at the UDP packet level.

Per socket: event count, total bytes, span, average rate, and the inter-event gap
distribution for UDP_SEND_TO / UDP_RECV_FROM events. Answers, without any application
hypothesis, WHERE a slow DataChannel actually stalls:

- sender writes paced/gapped  -> the sender's network service (or WireGuard path) paces,
- receiver reads gapped       -> the receiver's delivery path,
- both smooth, low rate       -> the wire is idle but nobody paces (queue-accounting stall),
- STUN/DTLS handshake pattern -> association setup phase.

Usage: python analyze_netlog.py <netlog-slot.json> [<more.json> ...]
"""

import argparse
import json
import statistics
from pathlib import Path

MIB = 1024**2
SEND_TYPES = {"UDP_SEND_TO", "SOCKET_BYTES_SENT", "UDP_BYTES_SENT"}
RECV_TYPES = {"UDP_RECV_FROM", "SOCKET_BYTES_RECEIVED", "UDP_BYTES_RECEIVED"}
ALL_TYPES = SEND_TYPES | RECV_TYPES


def event_bytes(event):
    params = event.get("params") or {}
    return float(params.get("byte_count") or params.get("bytes") or 0)


def event_address(event):
    return (event.get("params") or {}).get("address")


def load_events(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(data, dict):
        events = data.get("events") or []
        constants = data.get("constants") or {}
        type_names = (constants.get("logEventTypes") or {})
    else:  # bare list
        events, type_names = data, {}
    # constants.logEventTypes maps NAME -> id; invert it for numeric event types.
    id_to_name = {}
    for name, numeric in type_names.items():
        try:
            id_to_name[int(numeric)] = name
        except (TypeError, ValueError):
            pass
    for event in events:
        raw = event.get("type")
        if isinstance(raw, int):
            event["typeName"] = id_to_name.get(raw, str(raw))
        else:
            event["typeName"] = raw
    return events


def percentile(sorted_values, p):
    if not sorted_values:
        return None
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * p / 100))]


def sockets(events):
    by_source = {}
    for event in events:
        source = event.get("source") or {}
        # UDP sockets carry source type "SOCKET" with UDP_* event types; keep any source
        # that emits UDP_* events.
        if str(event.get("typeName", "")).startswith("UDP"):
            by_source.setdefault(source.get("id"), []).append(event)
    sockets = []
    for sid, rows in by_source.items():
        rows.sort(key=lambda row: float(row["time"]))
        params = next((row.get("params") or {} for row in rows if row.get("params")), {})
        addr = next((event_address(row) for row in rows if event_address(row)), None)
        bound = next((row["params"].get("bind_address") for row in rows
                      if row.get("params") and row["params"].get("bind_address")), None)
        sends = [(float(row["time"]), event_bytes(row))
                 for row in rows if row["typeName"] in SEND_TYPES]
        recvs = [(float(row["time"]), event_bytes(row))
                 for row in rows if row["typeName"] in RECV_TYPES]
        sockets.append({"id": sid, "remote": addr, "bound": bound,
                        "sends": sends, "recvs": recvs,
                        "spanMs": (float(rows[-1]["time"]) - float(rows[0]["time"]))
                        if len(rows) > 1 else 0})
    return sockets


def transfer_window(series):
    """Restrict the analysis to [first bulk packet, last bulk packet].

    STUN/SACK control packets are small (<100 B); bulk SCTP-over-DTLS packets are ~1 KiB.
    Returns (window bytes, window span, per-gap list) for events inside the window.
    """
    bulk = [(t, b) for t, b in series if b >= 512]
    if len(bulk) < 2:
        return None
    t0, t1 = bulk[0][0], bulk[-1][0]
    inside = [(t, b) for t, b in series if t0 <= t <= t1]
    gaps = [inside[i][0] - inside[i - 1][0] for i in range(1, len(inside))]
    gaps.sort()
    window_bytes = sum(b for _, b in bulk)
    return {"t0": t0, "t1": t1, "windowMs": t1 - t0, "windowBytes": window_bytes,
            "windowRate": window_bytes / max(1.0, t1 - t0) * 1000 / MIB,
            "packets": len(bulk),
            "gapP50": percentile(gaps, 50), "gapP90": percentile(gaps, 90),
            "gapP99": percentile(gaps, 99), "gapMax": gaps[-1] if gaps else 0}


def binned(series, bin_ms=100.0):
    """Per-bin byte sums across the transfer window (stall profile)."""
    bulk = [(t, b) for t, b in series if b >= 512]
    if len(bulk) < 2:
        return None
    t0, t1 = bulk[0][0], bulk[-1][0]
    bins = {}
    for t, b in bulk:
        bins[int((t - t0) / bin_ms)] = bins.get(int((t - t0) / bin_ms), 0) + b
    return [round(bins[k] / MIB, 2) for k in sorted(bins)]


def gaps(series):
    """Inter-event gap distribution in ms and the implied per-event rate."""
    if len(series) < 2:
        return None
    gaps = [series[i][0] - series[i - 1][0] for i in range(1, len(series))]
    gaps.sort()
    total_bytes = sum(value for _, value in series)
    span = max(1.0, series[-1][0] - series[0][0])
    return {"n": len(series), "bytes": total_bytes,
            "rate": total_bytes / span * 1000 / MIB,
            "gapP50": percentile(gaps, 50), "gapP90": percentile(gaps, 90),
            "gapP99": percentile(gaps, 99), "gapMax": gaps[-1]}


def stall_acks(window, sends, recvs, stall_ms=200.0):
    """Send-side stalls inside the bulk window and ACK arrival during each stall.

    On the sender's socket the recv events are the peer's SACK stream. For every
    inter-send gap >= stall_ms, count the ACK packets (and their bytes) that arrived
    while the sender was not writing. Separates 'no feedback' stalls (zero ACKs: the
    peer or the wire paused) from 'feedback present but sender refuses to send'
    stalls (ACKs keep flowing: the SCTP sender's own regime holds it back).
    """
    if not window:
        return None
    t0, t1 = window["t0"], window["t1"]
    send_times = [t for t, _ in sends if t0 <= t <= t1]
    ack_times = [(t, b) for t, b in recvs if t0 <= t <= t1]
    stalls = []
    for i in range(1, len(send_times)):
        start, end = send_times[i - 1], send_times[i]
        if end - start >= stall_ms:
            during = [t for t, _ in ack_times if start <= t <= end]
            stalls.append({"ms": end - start, "acks": len(during)})
    if not stalls:
        return None
    ack_counts = sorted(s["acks"] for s in stalls)
    return {"count": len(stalls), "maxMs": max(s["ms"] for s in stalls),
            "acksDuring": sum(ack_counts), "acksP50": percentile(ack_counts, 50),
            "acksMax": ack_counts[-1], "zeroAcks": sum(1 for c in ack_counts if c == 0)}


def fmt(stats, label):
    if not stats:
        return f"    {label}: no events"
    return (f"    {label}: n={stats['n']:6d} bytes={stats['bytes'] / MIB:8.2f} MiB "
            f"rate={stats['rate']:7.2f} MiB/s | gaps p50 {stats['gapP50'] or 0:6.2f} "
            f"p90 {stats['gapP90'] or 0:6.2f} p99 {stats['gapP99'] or 0:7.2f} "
            f"max {stats['gapMax'] or 0:8.2f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlog", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.netlog:
        print(f"== {path.name}")
        events = load_events(path)
        rows = sockets(events)
        big = sorted(rows, key=lambda s: max(sum(v for _, v in s["sends"]),
                                             sum(v for _, v in s["recvs"])), reverse=True)[:6]
        for row in big:
            print(f"  socket {row['id']}: bound={row['bound']} remote={row['remote']} "
                  f"span={row['spanMs']:.0f} ms")
            for label, series in (("send", row["sends"]), ("recv", row["recvs"])):
                window = transfer_window(series)
                print(fmt(gaps(series), label))
                if window:
                    print(f"      bulk window: {window['windowBytes'] / MIB:8.2f} MiB in "
                          f"{window['windowMs'] / 1000:6.2f} s = {window['windowRate']:7.2f} MiB/s "
                          f"({window['packets']} packets, gaps p50 {window['gapP50'] or 0:.2f} "
                          f"p90 {window['gapP90'] or 0:.2f} p99 {window['gapP99'] or 0:.2f} "
                          f"max {window['gapMax'] or 0:.1f} ms)")
                    bins = binned(series)
                    if bins and len(bins) <= 40:
                        print(f"      100ms bins MiB: {bins}")
                if window and label == "send":
                    sa = stall_acks(window, row["sends"], row["recvs"])
                    if sa:
                        print(f"      send stalls >=200 ms: {sa['count']} (max {sa['maxMs']:.0f} ms) "
                              f"— ACKs during stalls: {sa['acksDuring']} total, "
                              f"p50 {sa['acksP50'] or 0:.0f} / max {sa['acksMax']} per stall, "
                              f"{sa['zeroAcks']} stall(s) with zero ACKs")


if __name__ == "__main__":
    main()
