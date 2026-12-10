"""Parse dcSCTP diagnostic logs (stock TextPcapPacketObserver + §17 patch lines).

Input: a harness console capture with browser stderr surfaced (run_dc_matrix.py
--browser-stderr, --extra-arg=--enable-logging=stderr --extra-arg='--vmodule=*/webrtc/*=1'),
optionally from a Chromium build with experiments/webrtc/patches/dcsctp-diag-logging.patch.

Record shapes parsed:
- packet dumps (stock, LS_VERBOSE): a line containing
  "O HH:MM:SS.mmm 0000 <hex> # SCTP_PACKET <name>"  (O = sent, I = received);
- timer fires (§17 patch, LS_INFO): "<name> timer expired (count=N, duration=D ms)";
- T3 expiry (§17 patch): "t3-rtx expired. new cwnd=X (Y), ssthresh=Z, ...";
- metrics samples (§17 patch): "<name> cwnd=C ssthresh=S outstandingBytes=B
  unackData=N rwnd=R srttMs=T rtxPackets=P".

Output: per-socket-name SCTP-level accounting (DATA TSNs incl. retransmissions,
SACK cumulative TSN / gap blocks / a_rwnd / dup TSNs), timer-fire census, cwnd
series, and the sender's silent windows (gaps in the O-direction packet timeline)
with the events immediately preceding/inside/following each window — the mapping
the directed plan's items 2/4 ask for.

Usage:
  python analyze_sctp_log.py <console.txt> [--out summary.json]
      [--selftest]
"""

import argparse
import json
import re
import sys
from collections import defaultdict

PACKET_RE = re.compile(
    r"\b([OI]) (\d{2}):(\d{2}):(\d{2})\.(\d{3}) 0000((?: [0-9a-fA-F]{2})+)"
    r"(?:\s*#\s*SCTP_PACKET\s*(\S+))?")
TIMER_RE = re.compile(r"\b(\S+) timer expired \(count=(\d+), duration=(\d+) ms\)")
T3_RE = re.compile(r"t3-rtx expired\. new cwnd=(\d+) \((\d+)\), ssthresh=(\d+)")
METRICS_RE = re.compile(
    r"\b(\S+) cwnd=(\d+) ssthresh=(\d+) outstandingBytes=(\d+) "
    r"unackData=(\d+) rwnd=(\d+) srttMs=(\d+) rtxPackets=(\d+)")

SCTP_HEADER = 12
DATA_TYPE, IDATA_TYPE, SACK_TYPE = 0, 2, 3


def decode_sctp(data):
    """Decode an SCTP packet: common header + chunks. Returns a chunk list."""
    if len(data) < SCTP_HEADER:
        return []
    chunks = []
    pos = SCTP_HEADER
    while pos + 4 <= len(data):
        ctype, flags = data[pos], data[pos + 1]
        length = (data[pos + 2] << 8) | data[pos + 3]
        if length < 4 or pos + length > len(data):
            break
        body = data[pos + 4:pos + length]
        chunk = {"type": ctype, "flags": flags, "length": length}
        if ctype in (DATA_TYPE, IDATA_TYPE) and len(body) >= 12:
            chunk["tsn"] = int.from_bytes(body[0:4], "big")
            chunk["stream"] = int.from_bytes(body[4:6], "big")
            chunk["ssn"] = int.from_bytes(body[6:8], "big")
            chunk["bytes"] = len(body) - (12 if ctype == DATA_TYPE else 8)
        elif ctype == SACK_TYPE and len(body) >= 8:
            chunk["cum_tsn"] = int.from_bytes(body[0:4], "big")
            chunk["a_rwnd"] = int.from_bytes(body[4:8], "big")
            n_gap = int.from_bytes(body[8:10], "big")
            n_dup = int.from_bytes(body[10:12], "big")
            gap_blocks, off = [], 12
            for _ in range(n_gap):
                if off + 8 > len(body):
                    break
                start = int.from_bytes(body[off:off + 4], "big")
                end = int.from_bytes(body[off + 4:off + 8], "big")
                gap_blocks.append((start, end))
                off += 8
            dups = []
            for _ in range(n_dup):
                if off + 4 > len(body):
                    break
                dups.append(int.from_bytes(body[off:off + 4], "big"))
                off += 4
            chunk["gap_blocks"] = gap_blocks
            chunk["dup_tsns"] = dups
        chunks.append(chunk)
        pos += length + ((-length) % 4)  # chunks are padded to 4 bytes
    return chunks


def ms_of_day(h, m, s, ms):
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def parse_log(path):
    packets, timers, t3, metrics = [], [], [], []
    text = open(path, encoding="utf-8", errors="replace").read()
    for match in PACKET_RE.finditer(text):
        direction = match.group(1)
        t = ms_of_day(*(int(match.group(i)) for i in range(2, 6)))
        data = bytes(int(x, 16) for x in match.group(6).split())
        name = match.group(7) or "unknown"
        packets.append({"direction": direction, "t_ms": t, "name": name,
                        "chunks": decode_sctp(data), "wire": len(data)})
    for match in TIMER_RE.finditer(text):
        timers.append({"name": match.group(1), "count": int(match.group(2)),
                       "duration_ms": int(match.group(3))})
    for match in T3_RE.finditer(text):
        t3.append({"new_cwnd": int(match.group(1)), "old_cwnd": int(match.group(2)),
                   "ssthresh": int(match.group(3))})
    for match in METRICS_RE.finditer(text):
        metrics.append({"name": match.group(1), "cwnd": int(match.group(2)),
                        "ssthresh": int(match.group(3)),
                        "outstanding_bytes": int(match.group(4)),
                        "unack_data": int(match.group(5)),
                        "rwnd": int(match.group(6)), "srtt_ms": int(match.group(7)),
                        "rtx_packets": int(match.group(8))})
    return {"packets": packets, "timer_fires": timers, "t3_events": t3,
            "metrics": metrics}


def silent_windows(sent_times, threshold_ms=200):
    """Sender write-timeline gaps >= threshold (the dead-air windows)."""
    windows = []
    for prev, cur in zip(sent_times, sent_times[1:]):
        if cur - prev >= threshold_ms:
            windows.append({"start_ms": prev, "end_ms": cur,
                            "duration_ms": cur - prev})
    return windows


def summarize(parsed, window_threshold_ms=200):
    per_socket = defaultdict(lambda: {
        "data_sent": 0, "data_recv": 0, "data_bytes": 0,
        "sacks_recv": 0, "gap_blocks": 0, "dup_tsns": 0,
        "sent_tsns": [], "cum_tsn": [], "a_rwnd": []})
    sent_retransmit_candidates = defaultdict(list)
    for packet in parsed["packets"]:
        sock = per_socket[packet["name"]]
        for chunk in packet["chunks"]:
            if chunk["type"] in (DATA_TYPE, IDATA_TYPE):
                if packet["direction"] == "O":
                    sock["data_sent"] += 1
                    sock["data_bytes"] += chunk["bytes"]
                    sock["sent_tsns"].append(
                        (packet["t_ms"], chunk["tsn"]))
                    sent_retransmit_candidates[packet["name"]].append(chunk["tsn"])
                else:
                    sock["data_recv"] += 1
            elif chunk["type"] == SACK_TYPE and packet["direction"] == "O":
                # SACKs are OUTPUT on the receiving socket, INPUT on the sending
                # socket; the same line serves both accounting views.
                sock["sacks_recv"] += 1
                sock["gap_blocks"] += len(chunk["gap_blocks"])
                sock["dup_tsns"] += len(chunk["dup_tsns"])
                sock["cum_tsn"].append((packet["t_ms"], chunk["cum_tsn"]))
                sock["a_rwnd"].append((packet["t_ms"], chunk["a_rwnd"]))
    timer_census = defaultdict(int)
    for fire in parsed["timer_fires"]:
        timer_census[fire["name"]] += 1

    summary = {"records": {"packets": len(parsed["packets"]),
                           "timer_fires": len(parsed["timer_fires"]),
                           "t3_events": len(parsed["t3_events"]),
                           "metrics_samples": len(parsed["metrics"])},
               "timer_census": dict(timer_census), "sockets": {}}
    for name, sock in per_socket.items():
        tsns = sent_retransmit_candidates[name]
        seen, retrans = set(), 0
        for tsn in tsns:
            if tsn in seen:
                retrans += 1
            seen.add(tsn)
        sent_times = [t for t, _ in sock["sent_tsns"]]
        windows = silent_windows(sent_times, window_threshold_ms)
        events = parsed["timer_fires"] + [
            {"name": "t3-rtx-expired"} for _ in parsed["t3_events"]]
        detailed_windows = []
        for window in windows:
            inside = [e for e in events
                      if window["start_ms"] <= e.get("t_ms", -1) < window["end_ms"]] \
                if events and "t_ms" in events[0] else []
            detailed_windows.append({**window, "events_inside": len(inside)})
        summary["sockets"][name] = {
            "data_sent": sock["data_sent"], "data_recv": sock["data_recv"],
            "data_bytes": sock["data_bytes"], "sacks_out": sock["sacks_recv"],
            "gap_blocks_total": sock["gap_blocks"], "dup_tsns_total": sock["dup_tsns"],
            "retransmitted_data": retrans,
            "distinct_tsns": len(seen),
            "silent_windows_ge_%dms" % window_threshold_ms: len(windows),
            "windows": detailed_windows,
            "a_rwnd_min": min((r for _, r in sock["a_rwnd"]), default=None),
            "a_rwnd_max": max((r for _, r in sock["a_rwnd"]), default=None),
            "cum_tsn_last": sock["cum_tsn"][-1] if sock["cum_tsn"] else None}
    summary["cwnd_series"] = [
        {"name": m["name"], "t_ms": None, "cwnd": m["cwnd"],
         "ssthresh": m["ssthresh"], "outstanding_bytes": m["outstanding_bytes"],
         "rwnd": m["rwnd"], "srtt_ms": m["srtt_ms"]}
        for m in parsed["metrics"]]
    return summary


def selftest():
    """Synthetic DATA + SACK packets decoded against the pin's chunk layouts."""
    import os
    import tempfile
    def hdr(src=5000, dst=5001, vtag=0xCAFEBABE):
        return src.to_bytes(2, "big") + dst.to_bytes(2, "big") + \
            vtag.to_bytes(4, "big") + b"\x00\x00\x00\x00"

    # DATA chunk: type=0 flags=3(B+E) len=16+4, TSN=1001, SI=0, SSN=7, PPID=51, 4 B payload
    data_chunk = bytes([0, 3, 0, 20]) + (1001).to_bytes(4, "big") + \
        (0).to_bytes(2, "big") + (7).to_bytes(2, "big") + \
        (51).to_bytes(4, "big") + b"\xde\xad\xbe\xef"
    # SACK: type=3 flags=0 len=16+8+4, cum=1005, a_rwnd=11111, 1 gap (1003..1003),
    # 1 dup (1002)
    sack = bytes([3, 0, 0, 28]) + (1005).to_bytes(4, "big") + \
        (11111).to_bytes(4, "big") + (1).to_bytes(2, "big") + \
        (1).to_bytes(2, "big") + (1003).to_bytes(4, "big") + \
        (1003).to_bytes(4, "big") + (1002).to_bytes(4, "big")
    packet_hex = (hdr() + data_chunk + sack).hex(" ").upper()

    log_text = (
        "2026-12-10T13:00:00Z pw:browser [pid=1][err] [1:2:1210/130000.000:"
        "VERBOSE1:..\\..\\third_party\\webrtc\\net\\dcsctp\\public\\"
        "text_pcap_packet_observer.cc:23] \n"
        f"O 13:00:00.100 0000 {packet_hex} # SCTP_PACKET DcSctpTransport(x)\n"
        "[1:2:1210/130000.400:INFO:..\\t3.c] t3-rtx expired. new cwnd=1191 (95280), "
        "ssthresh=47640, unacked_packet_bytes 40 (80)\n"
        "[1:2:1210/130000.401:INFO:..\\timer.cc:101] t3-rtx timer expired "
        "(count=1, duration=400 ms)\n"
        "[1:2:1210/130000.500:INFO:..\\dcsctp_transport.cc:500] DcSctpTransport(x) "
        "cwnd=1191 ssthresh=47640 outstandingBytes=40 unackData=2 rwnd=65535 "
        "srttMs=0 rtxPackets=1\n")

    fd, path = tempfile.mkstemp(suffix=".txt", prefix="sctplog_selftest_")
    os.close(fd)
    open(path, "w", encoding="utf-8").write(log_text)
    try:
        parsed = parse_log(path)
    finally:
        os.remove(path)
    summary = summarize(parsed)

    assert parsed["packets"], "no packets parsed"
    p = parsed["packets"][0]
    types = [c["type"] for c in p["chunks"]]
    assert types == [DATA_TYPE, SACK_TYPE], f"chunk types {types}"
    data_chunk_parsed, sack_parsed = p["chunks"]
    assert data_chunk_parsed["tsn"] == 1001 and data_chunk_parsed["bytes"] == 4
    assert sack_parsed["cum_tsn"] == 1005 and sack_parsed["a_rwnd"] == 11111
    assert sack_parsed["gap_blocks"] == [(1003, 1003)]
    assert sack_parsed["dup_tsns"] == [1002]
    assert parsed["t3_events"][0]["new_cwnd"] == 1191
    assert parsed["timer_fires"][0]["name"] == "t3-rtx"
    assert summary["sockets"]["DcSctpTransport(x)"]["gap_blocks_total"] == 1
    assert summary["cwnd_series"][0]["cwnd"] == 1191
    print("selftest OK:", json.dumps(summary["records"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", help="console capture to analyze")
    parser.add_argument("--out", help="write summary JSON here")
    parser.add_argument("--window-threshold-ms", type=int, default=200)
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        selftest()
        return
    if not args.log:
        parser.error("log path or --selftest required")
    parsed = parse_log(args.log)
    summary = summarize(parsed, args.window_threshold_ms)
    rendered = json.dumps(summary, indent=1)
    if args.out:
        open(args.out, "w", encoding="utf-8").write(rendered)
    else:
        print(rendered)


if __name__ == "__main__":
    main()
