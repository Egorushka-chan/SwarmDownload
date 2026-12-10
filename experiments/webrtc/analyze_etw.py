# ETW trace analyzer for the DataChannel investigation (PERFORMANCE_AUDIT.md §15.13+).
# Input: `xperf -a dumper` text produced by run_etw.ps1 (kernel flags
# PROC_THREAD+LOADER+NETWORK+CSWITCH+DISPATCHER+TIMER).
#
# Questions answered per trace:
#   1. Where do the sender's UDP write stalls live: sender thread parked (Waiting,
#      no wakeups) vs awake-but-not-sending vs CPU-queued?
#   2. What releases each stall: a small (SACK-sized) packet arriving at the sender,
#      and which thread readied the sender's network thread (ReadyThread attribution)?
#   3. Receiver response latency: DATA recv -> SACK-class send delta distribution
#      (~200 ms spikes = dcSCTP delayed-ack timer on schedule; broad 200-300 ms with
#      thread-idle gaps = coarse dispatch; ~400 ms = T3-RTX).
#   4. Periodicity: histograms of receiver SACK inter-arrivals, receiver/sender
#      network-thread wake gaps, stall spacing, and timer arm/cancel events.
#
# Rows parsed (field layouts from the dumper legend, indented rows):
#   CSwitch,   TS, NewName (NPid), NTid, NPri, NQnt, TmSinceLast, WaitTime,
#              OldName (OPid), OTid, OPri, OQnt, OldState, WaitReason, ...
#   ReadyThread, TS, RdyingName (RPid), RTid, TargetName (TPid), TTid, Adjust, ...
#   UdpSend|UdpRecv, TS, Name (Pid), Size, RAddr, RPort, LAddr, LPort
#   T-Start|T-End, TS, Name (Pid), Tid, ... (timer arm/cancel)
# ReadyThread context: (RPid=-1, InDPC=1) = readied from DPC/interrupt.
#
# Measurement-only; no production code touched.

import argparse
import bisect
import gzip
import json
import os
import re
import sys
from array import array
from collections import Counter, defaultdict

ROW_PIDS = re.compile(r'^\s*(CSwitch|ReadyThread|UdpSend|UdpRecv|T-Start|T-End),\s*(\d+),\s*')
PROC_SPLIT = re.compile(r'\(\s*(-?\d+)\)\s*$')


def parse_proc(field):
    # 'wireguard.exe (10116)' or '"Unknown" ( -1)' -> (name, pid)
    m = PROC_SPLIT.search(field.strip())
    if not m:
        return field.strip(), -1
    pid = int(m.group(1))
    name = field.strip()[: m.start()].strip()
    return name, pid


def clean_ip(s):
    return s.strip().lstrip('0') or '0'


class Trace:
    def __init__(self):
        self.pids = {}                      # pid -> name
        self.udp_ts = array('Q'); self.udp_dir = array('B'); self.udp_pid = array('l')
        self.udp_size = array('L'); self.udp_lport = array('L'); self.udp_rport = array('L')
        self.udp_raddr = []
        self.cs_ts = array('Q'); self.cs_ntid = array('L'); self.cs_otid = array('L')
        self.cs_npid = array('l'); self.cs_opid = array('l')
        self.cs_npri = array('B'); self.cs_state = []; self.cs_reason = []
        self.cs_cpu = array('B')
        self.rt_ts = array('Q'); self.rt_rpid = array('l'); self.rt_rtid = array('l')
        self.rt_tpid = array('l'); self.rt_ttid = array('L'); self.rt_dpc = array('B')
        self.tm_ts = array('Q'); self.tm_pid = array('l'); self.tm_tid = array('L')
        self.tm_kind = array('B')           # 0 = T-Start (arm), 1 = T-End (cancel)

    @property
    def rows(self):
        return (len(self.udp_ts) + len(self.cs_ts) + len(self.rt_ts) + len(self.tm_ts))


def parse_dump(path, include_substrings, log=print):
    """Stream the dumper text; keep rows whose process name matches a substring."""
    inc = tuple(s.lower() for s in include_substrings)
    t = Trace()
    name_cache = {}
    n_lines = 0
    opener = gzip.open if path.endswith('.gz') else open
    with opener(path, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            n_lines += 1
            m = ROW_PIDS.match(line)
            if not m:
                continue
            kind = m.group(1)
            ts = int(m.group(2))          # timestamp consumed by the regex
            head = line[m.end():]
            parts = head.split(', ')
            if len(parts) < 4:
                continue
            if kind == 'CSwitch':
                # parts: NewName(NPid), NTid, NPri, NQnt, TmSinceLast, WaitTime,
                #        OldName(OPid), OTid, OPri, OQnt, OldState, WaitReason,
                #        Swapable, InSwitchTime, CPU, ...
                if len(parts) < 15:
                    continue
                nname, npid = parse_proc(parts[0])
                if not any(s in nname.lower() for s in inc):
                    oname, opid = parse_proc(parts[6])
                    if any(s in oname.lower() for s in inc):
                        t.pids.setdefault(opid, oname)
                    continue
                t.pids.setdefault(npid, nname)
                oname, opid = parse_proc(parts[6])
                t.pids.setdefault(opid, oname)
                t.cs_ts.append(ts)
                t.cs_npid.append(npid)
                t.cs_ntid.append(int(parts[1]))
                t.cs_npri.append(int(parts[2]) & 0xFF)
                t.cs_opid.append(opid)
                t.cs_otid.append(int(parts[7]))
                t.cs_state.append(parts[10])
                t.cs_reason.append(parts[11])
                t.cs_cpu.append(int(parts[14]) & 0xFF)
            elif kind == 'ReadyThread':
                # parts: RdyingName(RPid), RTid, TargetName(TPid), TTid, Adjust, ..., CPU, InDPC
                if len(parts) < 5:
                    continue
                rname, rpid = parse_proc(parts[0])
                tname, tpid = parse_proc(parts[2])
                hit = any(s in rname.lower() for s in inc) or any(s in tname.lower() for s in inc)
                if not hit:
                    continue
                t.pids.setdefault(rpid, rname)
                t.pids.setdefault(tpid, tname)
                t.rt_ts.append(ts)
                t.rt_rpid.append(rpid)
                t.rt_rtid.append(int(parts[1]))
                t.rt_tpid.append(tpid)
                t.rt_ttid.append(int(parts[3]))
                # last column = InDPC
                t.rt_dpc.append(1 if parts[-1].strip() not in ('', '0', 'False') else 0)
            elif kind in ('UdpSend', 'UdpRecv'):
                if len(parts) < 6:
                    continue
                name, pid = parse_proc(parts[0])
                if not any(s in name.lower() for s in inc):
                    continue
                t.pids.setdefault(pid, name)
                t.udp_ts.append(ts)
                t.udp_dir.append(1 if kind == 'UdpSend' else 0)
                t.udp_pid.append(pid)
                t.udp_size.append(int(parts[1]))
                t.udp_raddr.append(clean_ip(parts[2]))
                t.udp_rport.append(int(parts[3]))
                t.udp_lport.append(int(parts[5]))
            elif kind in ('T-Start', 'T-End'):
                name, pid = parse_proc(parts[0])
                if not any(s in name.lower() for s in inc):
                    continue
                t.pids.setdefault(pid, name)
                t.tm_ts.append(ts)
                t.tm_pid.append(pid)
                t.tm_tid.append(int(parts[1]))
                t.tm_kind.append(0 if kind == 'T-Start' else 1)
            if n_lines % 1000000 == 0:
                log(f'  ... {n_lines // 1000000}M lines, {t.rows} rows kept')
    log(f'parsed {n_lines} lines -> {t.rows} rows '
        f'(udp={len(t.udp_ts)}, cswitch={len(t.cs_ts)}, readythread={len(t.rt_ts)}, timer={len(t.tm_ts)})')
    return t


# --------------------------------------------------------------------------
def percentile(sorted_vals, p):
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(round(p * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def gaps(vals, limit=None):
    out = []
    for a, b in zip(vals, vals[1:]):
        g = b - a
        if limit is None or g <= limit:
            out.append(g)
    return sorted(out)


def hist(vals, bins):
    """bins: list of (lo, hi, label); returns {label: count} with an 'other' bucket."""
    h = defaultdict(int)
    for v in vals:
        for lo, hi, label in bins:
            if lo <= v < hi:
                h[label] += 1
                break
        else:
            h['other'] += 1
    return dict(h)


STALL_BINS = [(200, 210, '200-210'), (210, 230, '210-230'), (230, 260, '230-260'),
              (260, 300, '260-300'), (300, 400, '300-400'), (400, 500, '400-500'),
              (500, 1000, '500-1000'), (1000, 10**9, '>1000')]
RESP_BINS = [(0, 5, '0-5 (immediate)'), (5, 50, '5-50'), (50, 150, '50-150'),
             (150, 195, '150-195'), (195, 205, '195-205 (delayed-ack timer)'),
             (205, 300, '205-300'), (300, 395, '300-395'),
             (395, 405, '395-405 (T3-RTX)'), (405, 600, '405-600'), (600, 10**9, '>600')]
WAKE_BINS = [(0, 5, '0-5'), (5, 20, '5-20'), (20, 50, '20-50'), (50, 100, '50-100'),
             (100, 150, '100-150'), (150, 195, '150-195'), (195, 205, '195-205'),
             (205, 250, '205-250'), (250, 300, '250-300'), (300, 400, '300-400'),
             (400, 600, '400-600'), (600, 10**9, '>600')]


def analyze(t, args, log=print):
    res = {'tag': args.tag, 'pids': {str(p): n for p, n in t.pids.items()}}

    # ---- pick the browser pids ------------------------------------------
    pids_by_name = defaultdict(list)
    for p, n in t.pids.items():
        pids_by_name[n.lower()].append(p)
    sender_sub, recv_sub = args.sender_sub.lower(), args.receiver_sub.lower()
    sender_pids = [p for p, n in t.pids.items() if sender_sub in n.lower()]
    recv_pids = [p for p, n in t.pids.items() if recv_sub in n.lower()]
    if not sender_pids or not recv_pids:
        log(f'FATAL: pids not found: sender({sender_sub})={sender_pids} receiver({recv_sub})={recv_pids}')
        return res
    res['senderPids'] = sender_pids
    res['receiverPids'] = recv_pids

    # ---- find the flow: largest DATA volume pair between browser processes ----
    # Row convention (verified against the bench): UdpSend rows carry
    # local socket port in the "Local" column; UdpRecv rows have the two port
    # columns SWAPPED (the printed "Remote" is the receiving socket). Sizes are
    # identical on both sides of each datagram (send + recv rows).
    udp_events = []
    for i in range(len(t.udp_ts)):
        pid = t.udp_pid[i]
        if pid not in sender_pids and pid not in recv_pids:
            continue
        d = t.udp_dir[i]
        lp, rp = t.udp_lport[i], t.udp_rport[i]
        if d == 0:                      # UdpRecv: printed local/remote are swapped
            lp, rp = rp, lp
        udp_events.append((t.udp_ts[i], d, pid, t.udp_size[i], lp, rp))

    pair_bytes = defaultdict(int)
    for ts, d, pid, sz, lp, rp in udp_events:
        if d == 1 and sz >= args.data_min:
            pair_bytes[tuple(sorted((lp, rp)))] += sz
    if not pair_bytes:
        log('FATAL: no UDP DATA volume between the selected pids')
        return res
    best_pair = max(pair_bytes, key=pair_bytes.get)
    a_port, b_port = best_pair
    # roles: pid that sends the DATA on this pair, pid that receives it
    send_bytes = defaultdict(int); recv_bytes = defaultdict(int)
    for ts, d, pid, sz, lp, rp in udp_events:
        if tuple(sorted((lp, rp))) != best_pair:
            continue
        if d == 1 and sz >= args.data_min:
            send_bytes[pid] += sz
        elif d == 0 and sz >= args.data_min:
            recv_bytes[pid] += sz
    sender_pid = max(send_bytes, key=send_bytes.get)
    recv_pid = max(recv_bytes, key=recv_bytes.get)
    if sender_pid == recv_pid:
        log('FATAL: sender and receiver resolved to the same pid')
        return res
    sender_socket = a_port if any(e[2] == sender_pid and e[4] == a_port for e in udp_events) else b_port
    receiver_socket = b_port if sender_socket == a_port else a_port
    res['flow'] = {'ports': list(best_pair), 'bytes': pair_bytes[best_pair],
                   'senderPid': sender_pid, 'receiverPid': recv_pid,
                   'senderSocket': sender_socket, 'receiverSocket': receiver_socket,
                   'senderName': t.pids.get(sender_pid), 'receiverName': t.pids.get(recv_pid)}
    log(f"flow {sender_pid}({t.pids.get(sender_pid)}) sock {sender_socket} -> "
        f"{recv_pid}({t.pids.get(recv_pid)}) sock {receiver_socket}, "
        f"{pair_bytes[best_pair] / 1048576:.2f} MiB DATA")

    # ---- per-direction event lists ---------------------------------------
    data_send_ts, data_send_size = [], []
    recv_at_receiver, sack_out_ts = [], []
    small_in_at_sender = []
    for ts, d, pid, sz, lp, rp in udp_events:
        if d == 1 and pid == sender_pid and lp == sender_socket and rp == receiver_socket:
            if sz >= args.data_min:
                data_send_ts.append(ts); data_send_size.append(sz)
        elif d == 1 and pid == recv_pid and lp == receiver_socket and rp == sender_socket:
            if sz < args.data_min:
                sack_out_ts.append(ts)
        elif d == 0 and pid == recv_pid and lp == receiver_socket and rp == sender_socket:
            if sz >= args.data_min:
                recv_at_receiver.append((ts, sz))
        elif d == 0 and pid == sender_pid and lp == sender_socket and rp == receiver_socket:
            if sz < args.data_min:
                small_in_at_sender.append(ts)
    res['counts'] = {'dataSends': len(data_send_ts), 'dataRecvs': len(recv_at_receiver),
                     'sackOut': len(sack_out_ts), 'smallAtSender': len(small_in_at_sender)}
    log(f"DATA sends n={len(data_send_ts)}, DATA recvs n={len(recv_at_receiver)}, "
        f"SACK-class out n={len(sack_out_ts)}")

    if len(data_send_ts) < 50:
        log('WARNING: very few DATA packets; results may be noise')

    # ---- in-flight dynamics: ping-pong vs deep pipeline --------------------
    # Mid-transfer window: how many DATA packets does the sender emit per
    # receiver SACK cycle? Ping-pong (cwnd pinned at ~1-2 MTU) = mostly 1-4;
    # exploding cwnd (fast regime) = hundreds growing over time.
    if len(data_send_ts) > 100 and len(small_in_at_sender) > 50:
        t0, t1 = data_send_ts[0], data_send_ts[-1]
        mid0 = t0 + (t1 - t0) * 0.4
        mid1 = t0 + (t1 - t0) * 0.6
        seq = ([(ts, 'D') for ts in data_send_ts if mid0 <= ts <= mid1] +
               [(ts, 'S') for ts in small_in_at_sender if mid0 <= ts <= mid1])
        seq.sort()
        cycle_sizes, cycle_ms = [], []
        d_since = 0
        s_last = None
        for ts, kind in seq:
            if kind == 'D':
                d_since += 1
            else:
                if s_last is not None:
                    cycle_sizes.append(d_since)
                    cycle_ms.append((ts - s_last) / 1000.0)
                d_since = 0
                s_last = ts
        burst_hist = Counter()
        for n in cycle_sizes:
            burst_hist['1' if n == 1 else ('2-4' if n <= 4 else ('5-16' if n <= 16 else ('17-64' if n <= 64 else '>64')))] += 1
        res['pingpong'] = {
            'windowMs': (mid1 - mid0) / 1000.0,
            'cycles': len(cycle_sizes),
            'dataPerCycleP50': percentile(sorted(cycle_sizes), .5),
            'dataPerCycleP99': percentile(sorted(cycle_sizes), .99),
            'dataPerCycleMax': max(cycle_sizes) if cycle_sizes else None,
            'cycleMsP50': percentile(sorted(cycle_ms), .5),
            'burstHist': dict(burst_hist),
            'first20Cycles': cycle_sizes[:20]}
        log(f"ping-pong probe: cycles n={len(cycle_sizes)}, DATA/cycle p50="
            f"{res['pingpong']['dataPerCycleP50']} max={res['pingpong']['dataPerCycleMax']}, "
            f"cycle p50={res['pingpong']['cycleMsP50']} ms, bursts={dict(burst_hist)}")

    # ---- sender stalls ----------------------------------------------------
    first_send = data_send_ts[0] if data_send_ts else 0
    last_send = data_send_ts[-1] if data_send_ts else 0
    bulk = (first_send, last_send)
    res['bulkWindowUs'] = {'start': first_send, 'end': last_send,
                           'durationMs': (last_send - first_send) / 1000.0,
                           'dataMiB': sum(data_send_size) / 1048576.0}
    stalls = []
    for a, b in zip(data_send_ts, data_send_ts[1:]):
        if b - a >= args.stall_ms * 1000:
            stalls.append((a, b))
    res['stalls'] = [{'startUs': a, 'endUs': b, 'ms': (b - a) / 1000.0} for a, b in stalls]
    res['stallHist'] = hist([s[2] for s in
                             [(a, b, (b - a) / 1000.0) for a, b in stalls]], STALL_BINS)
    log(f"stalls >= {args.stall_ms} ms: n={len(stalls)}, "
        f"hist={res['stallHist']}")

    # ---- receiver response latency: DATA recv -> next SACK-class send ------
    resp = []
    si = 0
    sack_out_ts_sorted = sack_out_ts
    for ts, sz in recv_at_receiver:
        while si < len(sack_out_ts_sorted) and sack_out_ts_sorted[si] < ts:
            si += 1
        if si < len(sack_out_ts_sorted):
            d = sack_out_ts_sorted[si] - ts
            if d < 1000000:
                resp.append(d / 1000.0)
    resp_sorted = sorted(resp)
    res['receiverResp'] = {
        'n': len(resp_sorted),
        'p50': percentile(resp_sorted, .50), 'p90': percentile(resp_sorted, .90),
        'p99': percentile(resp_sorted, .99),
        'hist': hist(resp, RESP_BINS)}
    log(f"receiver DATA->nextSmallSend delta ms: p50={res['receiverResp']['p50']} "
        f"p90={res['receiverResp']['p90']} p99={res['receiverResp']['p99']}")

    # ---- unblocking attribution per stall ----------------------------------
    ua = []
    for a, b in stalls:
        # small packets arriving at the sender during the window
        in_stall_small = [x for x in small_in_at_sender if a <= x <= b]
        # SACK-class sends by the receiver during the window
        in_stall_sack = [x for x in sack_out_ts if a <= x <= b]
        ua.append({'startUs': a, 'endUs': b, 'ms': (b - a) / 1000.0,
                   'smallPktsAtSender': len(in_stall_small),
                   'receiverSmallSends': len(in_stall_sack),
                   'lastSmallAtSenderBeforeEndUs': in_stall_small[-1] if in_stall_small else None,
                   'lastReceiverSmallSendUs': in_stall_sack[-1] if in_stall_sack else None,
                   'unblockLeadUs': (b - in_stall_small[-1]) if in_stall_small else None})
    res['stallDetail'] = ua

    # ---- thread identification: busiest tids per pid during bulk -----------
    cs_bulk_idx = [i for i in range(len(t.cs_ts)) if bulk[0] - 2_000_000 <= t.cs_ts[i] <= bulk[1] + 2_000_000]
    tid_counts = defaultdict(Counter)
    for i in cs_bulk_idx:
        npid, ntid = t.cs_npid[i], t.cs_ntid[i]
        if npid in sender_pids or npid in recv_pids:
            tid_counts[npid][ntid] += 1
    threads = {}
    for pid, cnt in tid_counts.items():
        top = cnt.most_common(5)
        threads[pid] = [{'tid': k, 'switches': v} for k, v in top]
    res['busyThreads'] = threads
    if threads:
        log('busy threads during bulk: ' + json.dumps(
            {t.pids[p]: v for p, v in threads.items()}))

    def find_socket_thread(pid, event_ts_list, span_us=3000):
        """TID of pid switching in within +-span of the pid's UDP events most often."""
        cnt = Counter()
        cts = t.cs_ts
        for ts in event_ts_list[:2000]:
            lo = bisect.bisect_left(cts, ts - span_us)
            hi = bisect.bisect_right(cts, ts + span_us)
            for i in range(lo, hi):
                if t.cs_npid[i] == pid:
                    cnt[t.cs_ntid[i]] += 1
        return cnt.most_common(1)[0][0] if cnt else None

    sender_tid = find_socket_thread(sender_pid, data_send_ts)
    recv_tid = find_socket_thread(recv_pid, [ts for ts, _ in recv_at_receiver])
    res['socketThreads'] = {'senderTid': sender_tid, 'receiverTid': recv_tid}
    log(f"socket threads: sender TID={sender_tid}, receiver TID={recv_tid}")

    # ---- sender thread context inside each stall ---------------------------
    stall_ctx = []
    if sender_tid is not None:
        cts = t.cs_ts
        for a, b in stalls:
            lo = bisect.bisect_left(cts, a)
            hi = bisect.bisect_right(cts, b)
            ins = 0
            reasons = Counter()
            rts = []
            for i in range(lo, hi):
                if t.cs_ntid[i] == sender_tid and t.cs_npid[i] == sender_pid:
                    ins += 1
                    rts.append((t.cs_ts[i], t.cs_reason[i]))
                if t.cs_otid[i] == sender_tid and t.cs_opid[i] == sender_pid:
                    reasons[t.cs_reason[i]] += 1
            # readythread targeting the sender tid during the stall
            rlo = bisect.bisect_left(t.rt_ts, a); rhi = bisect.bisect_right(t.rt_ts, b)
            readies = []
            for i in range(rlo, rhi):
                if t.rt_ttid[i] == sender_tid and t.rt_tpid[i] == sender_pid:
                    readies.append({'ts': t.rt_ts[i], 'fromPid': t.rt_rpid[i],
                                    'fromTid': t.rt_rtid[i], 'dpc': t.rt_dpc[i],
                                    'pidName': t.pids.get(t.rt_rpid[i], '?')})
            stall_ctx.append({'startUs': a, 'endUs': b, 'ms': (b - a) / 1000.0,
                              'switchIns': ins, 'readies': len(readies),
                              'readiesDetail': readies[:6],
                              'outReasons': dict(reasons),
                              'lastReadyBeforeEnd': readies[-1] if readies else None})
        res['senderThreadStallContext'] = stall_ctx
        log('sender-thread stall contexts: ' + json.dumps(stall_ctx)[:600])

    # ---- wake-gap cadence for the socket threads ---------------------------
    def wake_gaps(pid, tid):
        cts = t.cs_ts
        lo = bisect.bisect_left(cts, max(0, bulk[0] - 1_000_000))
        hi = bisect.bisect_right(cts, bulk[1] + 1_000_000)
        wakes = [cts[i] for i in range(lo, hi)
                 if t.cs_ntid[i] == tid and t.cs_npid[i] == pid]
        return wakes

    if recv_tid is not None:
        wakes = wake_gaps(recv_pid, recv_tid)
        wg = gaps(wakes, limit=2_000_000)
        wg_ms = [g / 1000.0 for g in wg]
        res['receiverWake'] = {'n': len(wakes), 'gapHistMs': hist(wg_ms, WAKE_BINS),
                               'wakeGapP50ms': percentile(wg_ms, .5), 'wakeGapP99ms': percentile(wg_ms, .99)}
        log(f"receiver socket-thread wakes n={len(wakes)}, gap p50={res['receiverWake']['wakeGapP50ms']} ms "
            f"p99={res['receiverWake']['wakeGapP99ms']} ms, hist={res['receiverWake']['gapHistMs']}")
    if sender_tid is not None:
        wakes = wake_gaps(sender_pid, sender_tid)
        wg = gaps(wakes, limit=2_000_000)
        wg_ms = [g / 1000.0 for g in wg]
        res['senderWake'] = {'n': len(wakes), 'gapHistMs': hist(wg_ms, WAKE_BINS),
                             'wakeGapP50ms': percentile(wg_ms, .5), 'wakeGapP99ms': percentile(wg_ms, .99)}
        log(f"sender socket-thread wakes n={len(wakes)}, gap p50={res['senderWake']['wakeGapP50ms']} ms "
            f"p99={res['senderWake']['wakeGapP99ms']} ms")

    # ---- Ready -> Running latency for the socket threads -------------------
    def ready_run(pid, tid):
        lat = []
        cts = t.cs_ts
        for i in range(len(t.rt_ts)):
            if t.rt_ttid[i] != tid or t.rt_tpid[i] != pid:
                continue
            ts = t.rt_ts[i]
            if not (bulk[0] - 1_000_000 <= ts <= bulk[1] + 1_000_000):
                continue
            j = bisect.bisect_left(cts, ts)
            while j < len(cts) and cts[j] <= ts:
                j += 1
            # next CSwitch-in of this tid after the ready
            while j < len(cts):
                if t.cs_ntid[j] == tid and t.cs_npid[j] == pid:
                    lat.append((cts[j] - ts) / 1000.0)
                    break
                if cts[j] - ts > 100000:
                    break
                j += 1
        return sorted(lat)

    for role, pid, tid in (('receiver', recv_pid, recv_tid), ('sender', sender_pid, sender_tid)):
        if tid is None:
            continue
        lat = ready_run(pid, tid)
        res[f'{role}ReadyRun'] = {'n': len(lat), 'p50ms': percentile(lat, .5),
                                  'p99ms': percentile(lat, .99),
                                  'hist': hist([x for x in lat], WAKE_BINS)}
        log(f"{role} ready->run ms: p50={res[f'{role}ReadyRun']['p50ms']} p99={res[f'{role}ReadyRun']['p99ms']}")

    # ---- receiver SACK cadence + timer arms/cancels ------------------------
    bulk_sacks = [x for x in sack_out_ts if bulk[0] <= x <= bulk[1]]
    sg = gaps(bulk_sacks, limit=2_000_000)
    sg_ms = [g / 1000.0 for g in sg]
    res['receiverSackCadence'] = {'n': len(bulk_sacks),
                                  'p50ms': percentile(sg_ms, .5), 'p99ms': percentile(sg_ms, .99),
                                  'hist': hist(sg_ms, WAKE_BINS)}
    log(f"receiver SACK inter-arrival during bulk: p50={res['receiverSackCadence']['p50ms']} ms "
        f"p99={res['receiverSackCadence']['p99ms']} ms hist={res['receiverSackCadence']['hist']}")

    # ---- SACK size histogram (gap lists inflate SACK packets) --------------
    # sender socket receives the peer's SACKs; sizes hint at gap-block counts.
    sack_sizes = []
    for ts, d, pid, sz, lp, rp in udp_events:
        if d == 0 and pid == sender_pid and lp == sender_socket and rp == receiver_socket and sz < args.data_min:
            sack_sizes.append(sz)
    if sack_sizes:
        ssh = Counter()
        for s in sack_sizes:
            ssh['<=100' if s <= 100 else ('101-140' if s <= 140 else ('141-200' if s <= 200 else '201-400'))] += 1
        res['sackSizesAtSender'] = {'n': len(sack_sizes), 'hist': dict(ssh),
                                    'p50': percentile(sorted(sack_sizes), .5)}
        log(f"SACK sizes at sender: p50={res['sackSizesAtSender']['p50']} B, {dict(ssh)}")

    # ---- per-cycle burst trend across deciles of the bulk -------------------
    # Does the in-flight depth ratchet up (healthy slow start) or stay pinned?
    if len(data_send_ts) > 100 and len(small_in_at_sender) > 50:
        seq_all = ([(ts, 'D') for ts in data_send_ts] + [(ts, 'S') for ts in small_in_at_sender])
        seq_all.sort()
        span = seq_all[-1][0] - seq_all[0][0]
        dec = defaultdict(list)
        d_since = 0
        s_last = None
        for ts, kind in seq_all:
            bucket = min(9, int((ts - seq_all[0][0]) * 10 / max(1, span)))
            if kind == 'D':
                d_since += 1
            else:
                if s_last is not None:
                    dec[bucket].append(d_since)
                d_since = 0
                s_last = ts
        trend = {}
        for b in sorted(dec):
            vals = sorted(dec[b])
            trend[b] = {'p50': percentile(vals, .5), 'max': max(vals), 'n': len(vals)}
        res['burstTrendDeciles'] = trend
        log('burst/cycle trend by bulk decile: ' + json.dumps(trend))

    for role, pids in (('sender', [sender_pid]), ('receiver', [recv_pid])):
        arms, cancels = [], []
        for i in range(len(t.tm_ts)):
            if t.tm_pid[i] in pids:
                (arms if t.tm_kind[i] == 0 else cancels).append(t.tm_ts[i])
        arm_g = gaps(arms, limit=2_000_000)
        arm_ms = [g / 1000.0 for g in arm_g]
        res[f'{role}Timer'] = {'arms': len(arms), 'cancels': len(cancels),
                               'armGapP50ms': percentile(arm_ms, .5),
                               'armGapHist': hist(arm_ms, WAKE_BINS)}
        log(f"{role} timer arms={len(arms)} cancels={len(cancels)} "
            f"arm-gap p50={res[f'{role}Timer']['armGapP50ms']} ms")

    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump')
    ap.add_argument('--tag', default='etw')
    ap.add_argument('--out', default=None)
    ap.add_argument('--sender-sub', default='msedge')
    ap.add_argument('--receiver-sub', default='opera')
    ap.add_argument('--stall-ms', type=float, default=200.0)
    ap.add_argument('--data-min', type=int, default=400)
    ap.add_argument('--include', default='msedge,opera,chrome,python')
    ap.add_argument('--save-cache', action='store_true')
    args = ap.parse_args()
    out_dir = args.out or os.path.dirname(os.path.abspath(args.dump))

    def log(msg):
        print(msg, flush=True)

    t = parse_dump(args.dump, args.include.split(','), log=log)
    res = analyze(t, args, log=log)
    out_json = os.path.join(out_dir, f'{args.tag}-analysis.json')
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(res, f, indent=1)
    log(f'wrote {out_json}')


if __name__ == '__main__':
    main()
