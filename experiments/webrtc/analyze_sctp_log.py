"""Read a single dcSCTP capture from setup (PERFORMANCE_AUDIT §19).

python analyze_sctp_log.py profile-A/chrome_debug.log --out summary.json
python analyze_sctp_log.py --selftest

Only the patched observer's t_ms belongs to the socket clock. A stock text2pcap
dump still supports packet accounting, without joining unscoped log messages.
No payload bytes are copied into the report.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import struct
import unittest

DATA_TYPE, IDATA_TYPE, SACK_TYPE = 0, 64, 3
PACKET_RE = re.compile(
    r"\b([OI]) (\d{2}):(\d{2}):(\d{2})\.(\d{3}) 0000 ([0-9a-fA-F ]+)"
    r"#\s*SCTP_PACKET\s+([^\s\x1b]+)")
SUFFIX_RE = re.compile(r" t_ms=(\d+) n=(\d+) wire=(\d+)\b")
OBSERVER_RE = re.compile(r"\[(\d+):\d+:[^\]]*text_pcap_packet_observer\.cc:\d+\]")
DIAG_RE = re.compile(r"\bSCTP_DIAG (\S+): t_ms=(\d+) (\w+)\b")
# Keep field names and order in sync with patches/dcsctp-diag-logging.patch.
FIELDS = {
    "association": ("localTag", "peerTag"),
    "timer": ("name", "count", "baseMs"),
    "t3": ("oldCwnd", "newCwnd", "ssthresh", "oldOutstanding", "outstandingBytes"),
    "metrics": ("cwnd", "ssthresh", "outstandingBytes", "unackData", "rwnd", "srttMs", "rtxPackets"),
}


def decode_sctp(data):
    """Decode wire bytes, rejecting incomplete packets instead of counting partial chunks."""
    pos = 12  # common header
    if len(data) < pos + 4:
        raise ValueError("short SCTP packet")
    chunks = []
    while pos < len(data):
        if len(data) - pos < 4:
            raise ValueError("short chunk header")
        kind, flags, length = struct.unpack_from("!BBH", data, pos)
        end = pos + length
        padded_end = (end + 3) & ~3
        if length < 4 or padded_end > len(data):
            raise ValueError("invalid chunk length or missing padding")
        chunk = {"type": kind, "flags": flags, "length": length}
        if kind in (DATA_TYPE, IDATA_TYPE):
            header = 16 if kind == DATA_TYPE else 20
            if length < header:
                raise ValueError("short DATA or I-DATA header")
            tsn, stream, ssn = struct.unpack_from("!IHH", data, pos + 4)
            chunk.update(tsn=tsn, stream=stream, bytes=length - header)
            if kind == DATA_TYPE:
                chunk["ssn"] = ssn
                chunk["ppid"], = struct.unpack_from("!I", data, pos + 12)
            else:  # RFC 8260 §2.1, the B flag selects PPID instead of FSN
                chunk["mid"], value = struct.unpack_from("!II", data, pos + 12)
                chunk["ppid" if flags & 2 else "fsn"] = value
        elif kind == SACK_TYPE:
            if length < 16:
                raise ValueError("short SACK header")
            cum, rwnd, gaps, dups = struct.unpack_from("!IIHH", data, pos + 4)
            if length != 16 + 4 * (gaps + dups):
                raise ValueError("SACK length disagrees with gap/duplicate counts")
            offset = pos + 16
            split = offset + gaps * 4
            chunk.update(cum_tsn=cum, a_rwnd=rwnd,
                         gap_blocks=list(struct.iter_unpack("!HH", data[offset:split])),
                         dup_tsns=[tsn for tsn, in struct.iter_unpack("!I", data[split:end])])
        chunks.append(chunk)
        pos = padded_end
    return chunks


def read_packet(line, numbers, renderer_pid):
    match = PACKET_RE.search(line)
    if not match or line.count("SCTP_PACKET") != 1:
        raise ValueError("malformed SCTP_PACKET")
    direction, hh, mm, ss, ms, payload, name = match.groups()
    data = bytes.fromhex(payload)
    suffix = SUFFIX_RE.match(line, match.end())
    if suffix:
        t, n, wire = map(int, suffix.groups())
        if len(data) != wire or n != numbers[name] + 1:
            raise ValueError(f"{name}: packet length mismatch or discontinuous packet number {n}")
        numbers[name] = n
        clock = "socket"
    else:
        if "t_ms=" in line[match.end():]:
            raise ValueError("incomplete SCTP_PACKET clock/counter suffix")
        if renderer_pid:
            name = f"{name}@{renderer_pid}"
        # Never compare this hour-wrapping time to the browser or patch clock.
        t = ((int(hh) * 60 + int(mm)) * 60 + int(ss)) * 1000 + int(ms)
        clock = "legacy"
    return name, clock, {"kind": "packet", "direction": direction, "t_ms": t,
                         "wire": len(data), "clock": clock, "chunks": decode_sctp(data)}


def read_diag(line):
    match = DIAG_RE.search(line)
    if not match:
        raise ValueError("malformed SCTP_DIAG")
    name, t, kind = match.groups()
    if kind == "send_failed":
        # The stock observer dumps failed attempts too. They cannot prove retransmission.
        raise ValueError(f"{name}: failed packet send, capture unsuitable for attribution")
    if kind not in FIELDS:
        raise ValueError(f"unknown diagnostic event {kind}")
    event = {"kind": kind, "t_ms": int(t)}
    tail = line[match.end():]
    for key in FIELDS[kind]:
        pattern = r"([\w-]+)" if key == "name" else r"(-?\d+)"
        field = re.match(f" {key}=" + pattern + r"\b", tail)
        if not field:
            raise ValueError(f"missing or invalid {kind}.{key}")
        snake = re.sub(r"[A-Z]", lambda m: "_" + m[0].lower(), key)
        event[snake] = field[1] if key == "name" else int(field[1])
        tail = tail[field.end():]
    return name, "socket", event


def parse_log(path):
    """Partition in capture order. Line numbers break ties at millisecond resolution."""
    records = defaultdict(list)
    clocks, last_time = {}, {}
    numbers, generations = Counter(), Counter()
    renderer_pid = None
    with Path(path).open(encoding="utf-8-sig", errors="replace") as source:
        for index, line in enumerate(source, 1):
            # Stock Chrome writes the PID on the log header above the dump.
            if not line.strip():
                continue
            if "text_pcap_packet_observer.cc:" in line:
                header = OBSERVER_RE.search(line)
                renderer_pid = header[1] if header else None
                if "SCTP_PACKET" not in line:
                    continue
            try:
                if "SCTP_PACKET" in line:
                    name, clock, event = read_packet(line, numbers, renderer_pid)
                elif "SCTP_DIAG" in line:
                    name, clock, event = read_diag(line)
                else:
                    continue
                if clocks.setdefault(name, clock) != clock:
                    raise ValueError(f"{name}: mixed time bases")
                if event["t_ms"] < last_time.get(name, 0):
                    raise ValueError(f"{name}: clock regression or legacy clock wrap")
                last_time[name] = event["t_ms"]
                if event["kind"] == "association":
                    generations[name] += 1
                # Setup packets and T1 fires belong to the initial generation.
                socket = name if generations[name] <= 1 else f"{name}#{generations[name]}"
                records[socket].append(dict(event, line=index))
            except ValueError as exc:
                raise ValueError(f"line {index}: {exc}") from exc
            finally:
                renderer_pid = None
    if not numbers and not any(clock == "legacy" for clock in clocks.values()):
        raise ValueError("no SCTP packets found, check the observer and child logging")
    return records


def data_and_sacks(records):
    """Expand bundled chunks while retaining one boundary per outbound DATA packet."""
    seen = {}
    counts = Counter()
    timeline, incoming, outgoing, repeats = [], [], [], []
    for record in records:
        if record["kind"] != "packet":
            timeline.append(record)
            continue
        stamp = {"t_ms": record["t_ms"], "line": record["line"]}
        sent = record["direction"] == "O"
        data, repeated = [], []
        for chunk in record["chunks"]:
            if chunk["type"] == SACK_TYPE:
                sack = {**stamp, "kind": "sack", **chunk}
                if sent:
                    outgoing.append(sack)
                else:
                    incoming.append(sack)
                    timeline.append(sack)
            elif chunk["type"] in (DATA_TYPE, IDATA_TYPE):
                if not sent:
                    counts["data_recv"] += 1
                    continue
                counts["data_sent"] += 1
                counts["data_bytes"] += chunk["bytes"]
                tsn = chunk["tsn"]
                if tsn in seen:
                    repeated.append({"tsn": tsn, "previous": seen[tsn]})
                    repeats.append({**stamp, **repeated[-1]})
                seen[tsn] = stamp
                data.append(chunk)
        if data:
            timeline.append({**stamp, "kind": "data", "chunks": data, "repeated": repeated})
    stats = {key: counts[key] for key in ("data_sent", "data_recv", "data_bytes")}
    stats.update(sent_data=[e for e in timeline if e["kind"] == "data"],
                 sacks_in=len(incoming), sacks_out=len(outgoing),
                 incoming_sacks=incoming, outgoing_sacks=outgoing,
                 gap_blocks_total=sum(len(s["gap_blocks"]) for s in incoming),
                 dup_tsns_total=sum(len(s["dup_tsns"]) for s in incoming),
                 a_rwnd_min=min((s["a_rwnd"] for s in incoming), default=None),
                 a_rwnd_max=max((s["a_rwnd"] for s in incoming), default=None),
                 cum_tsn_last=([incoming[-1]["t_ms"], incoming[-1]["cum_tsn"]] if incoming else None),
                 distinct_tsns=len(seen), retransmitted_data=len(repeats), retransmissions=repeats)
    return timeline, stats


def trace_gaps(timeline, threshold):
    """Keep the last known SACK and metrics before the gap, plus events in capture order."""
    previous = last_sack = last_sample = None
    windows, between = [], []
    for event in timeline:
        if event["kind"] != "data":
            between.append(event)
            continue
        if previous is not None:
            duration = event["t_ms"] - previous["t_ms"]
            if duration >= threshold:
                windows.append({
                    "start_ms": previous["t_ms"], "end_ms": event["t_ms"],
                    "duration_ms": duration, "before": previous, "after": event,
                    "prior_sack": last_sack, "prior_metrics": last_sample,
                    "events_inside": len(between), "events": between,
                })
        for item in between:
            if item["kind"] == "sack":
                last_sack = item
            elif item["kind"] == "metrics":
                last_sample = item
        previous, between = event, []
    return windows


def t3_followups(timeline):
    """Show temporal evidence even for T3s outside long gaps. Never infer a cause."""
    links = []
    pending = last_sack = None
    for event in timeline:
        if event["kind"] == "sack":
            last_sack = event
        elif event["kind"] == "timer" and event["name"] == "t3-rtx":
            pending = {"last_sack": last_sack, "fire": event, "change": None, "next_data": None}
            links.append(pending)
        elif pending and event["kind"] == "t3":
            pending["change"] = event
        elif pending and event["kind"] == "data":
            pending["next_data"] = event
            pending = None
    return links


def summarize(parsed, window_threshold_ms=200):
    counts, census = Counter(), Counter()
    result = {"sockets": {}, "cwnd_series": [], "timer_census": census}
    for socket, records in parsed.items():
        counts.update(e["kind"] for e in records)
        timeline, stats = data_and_sacks(records)
        windows = trace_gaps(timeline, window_threshold_ms)
        timers = [e for e in timeline if e["kind"] == "timer"]
        census.update(e["name"] for e in timers)
        result["cwnd_series"].extend(dict(e, name=socket) for e in timeline if e["kind"] == "metrics")
        stats.update(clock=next((e["clock"] for e in records if e["kind"] == "packet"), None),
                     association=next((e for e in timeline if e["kind"] == "association"), None),
                     timer_fires=timers, t3_events=[e for e in timeline if e["kind"] == "t3"],
                     t3_followups=t3_followups(timeline), windows=windows)
        stats[f"silent_windows_ge_{window_threshold_ms}ms"] = len(windows)
        result["sockets"][socket] = stats
    result["records"] = {"packets": counts["packet"], "timer_fires": counts["timer"],
                         "t3_events": counts["t3"], "metrics_samples": counts["metrics"]}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", nargs="?", help="console capture to analyze")
    parser.add_argument("--out", type=Path, help="write summary JSON here")
    parser.add_argument("--window-threshold-ms", type=int, default=200)
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        tests = unittest.defaultTestLoader.discover(str(Path(__file__).parent), "test_analyze_sctp_log.py")
        if not tests.countTestCases() or not unittest.TextTestRunner().run(tests).wasSuccessful():
            raise SystemExit(1)
        return
    if not args.log or args.window_threshold_ms <= 0:
        parser.error("log path and positive threshold required")
    try:
        summary = summarize(parse_log(args.log), args.window_threshold_ms)
    except ValueError as error:
        parser.error(str(error))
    if args.out:
        args.out.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    else:
        print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
