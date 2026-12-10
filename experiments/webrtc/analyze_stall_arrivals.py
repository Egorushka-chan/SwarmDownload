"""For each sender-side stall >=200 ms, list when the small (SACK-sized) packets arrive.

If SACK-sized packets arrive ~200 ms after stall start (peer's delayed-ack timer) and the
sender still waits until ~400 ms, the freeze is on the SENDER side (accounting/fast-
recovery). If nothing arrives until ~400 ms, the RECEIVER never SACKed in time.
Timestamps are ms offsets from the first bulk packet of the socket's transfer window.
"""
import json
import sys
from pathlib import Path

SEND_TYPES = {"UDP_BYTES_SENT", "UDP_SEND_TO"}
RECV_TYPES = {"UDP_BYTES_RECEIVED", "UDP_RECV_FROM"}


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    id_to_name = {int(v): k for k, v in data["constants"]["logEventTypes"].items()}
    evs = data["events"]
    out = []
    for e in evs:
        t = e.get("type")
        name = id_to_name.get(t, str(t)) if isinstance(t, int) else str(t)
        out.append((name, e))
    return out


def analyze(path, stall_ms=200.0):
    events = load(path)
    by_source = {}
    for name, e in events:
        if name.startswith("UDP"):
            by_source.setdefault(e["source"]["id"], []).append((name, e))
    # bulk socket = the one with most sent bytes
    best, best_bytes = None, -1
    for sid, rows in by_source.items():
        sbytes = sum(float((r.get("params") or {}).get("byte_count") or 0)
                     for n, r in rows if n in SEND_TYPES)
        if sbytes > best_bytes:
            best, best_bytes = sid, sbytes
    rows = sorted(by_source[best], key=lambda x: float(x[1]["time"]))
    sends = [(float(r["time"]), float((r.get("params") or {}).get("byte_count") or 0))
             for n, r in rows if n in SEND_TYPES]
    recvs = [(float(r["time"]), float((r.get("params") or {}).get("byte_count") or 0))
             for n, r in rows if n in RECV_TYPES]
    bulk = [t for t, b in sends if b >= 512]
    t0, t1 = bulk[0], bulk[-1]
    print(f"== {Path(path).name} socket {best}: {best_bytes/1048576:.2f} MiB sent, "
          f"window {(t1-t0)/1000:.2f} s")
    stalls = []
    for i in range(1, len(sends)):
        a, b = sends[i - 1][0], sends[i][0]
        if t0 <= a <= t1 and b - a >= stall_ms:
            stalls.append((a, b))
    print(f"stalls >= {stall_ms:.0f} ms: {len(stalls)}")
    for a, b in stalls:
        off_a, off_b = (a - t0), (b - t0)
        during = [(round((t - t0), 1), int(bt)) for t, bt in recvs if a <= t <= b]
        deltas = [round(t - off_a, 1) for t, _ in during]
        print(f"  stall at {off_a:8.1f}..{off_b:8.1f} ms ({off_b-off_a:6.1f} ms): "
              f"{len(during)} pkts during, arrival offsets from stall start: {deltas}")


for p in sys.argv[1:]:
    analyze(p)
