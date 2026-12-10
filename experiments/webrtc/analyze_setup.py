# Setup-window timeline analyzer (PERFORMANCE_AUDIT.md §16.8, directed probe 1).
# Input: the same `xperf -a dumper` text as analyze_etw.py. Reuses its parser and
# answers ONE question: what happened on the flow during association setup —
# specifically, did DATA-class packets leave the sender BEFORE the receiver's
# first response (i.e. into a not-yet-ready peer = the collapse seed candidate),
# and where does the big (~2 s) setup stall sit relative to the first DATA and
# the receiver's first reply.
#
# Caution: on one multiplexed UDP socket STUN / DTLS / SCTP are indistinguishable
# from kernel rows alone; DTLS handshake flights are also DATA-class in size.
# The printed timeline (sizes + directions + timing pattern) is the evidence;
# bulk DATA is unambiguous (thousands of same-size packets), DTLS flights are a
# short alternating burst at setup.
#
# Measurement-only; no production code touched.

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_etw import parse_dump  # noqa: E402


def flow_packets(t, args, log):
    """Same flow-finding as analyze_etw.analyze: largest DATA pair between the
    two browser families, sender = the pid that emits DATA on the pair."""
    from collections import defaultdict
    sender_pids = [p for p, n in t.pids.items() if args.sender_sub.lower() in n.lower()]
    recv_pids = [p for p, n in t.pids.items() if args.receiver_sub.lower() in n.lower()]
    if not sender_pids or not recv_pids:
        log(f'FATAL: pids not found: sender({args.sender_sub})={sender_pids} '
            f'receiver({args.receiver_sub})={recv_pids}')
        return None
    events = []
    for i in range(len(t.udp_ts)):
        pid = t.udp_pid[i]
        if pid not in sender_pids and pid not in recv_pids:
            continue
        d = t.udp_dir[i]
        lp, rp = t.udp_lport[i], t.udp_rport[i]
        if d == 0:                      # UdpRecv rows carry the ports swapped
            lp, rp = rp, lp
        events.append((t.udp_ts[i], d, pid, t.udp_size[i], lp, rp))
    pair_bytes = defaultdict(int)
    for ts, d, pid, sz, lp, rp in events:
        if d == 1 and sz >= args.data_min:
            pair_bytes[tuple(sorted((lp, rp)))] += sz
    if not pair_bytes:
        log('FATAL: no UDP DATA volume between the selected pids')
        return None
    best = max(pair_bytes, key=pair_bytes.get)
    a, b = best
    send_b, recv_b = defaultdict(int), defaultdict(int)
    for ts, d, pid, sz, lp, rp in events:
        if tuple(sorted((lp, rp))) != best:
            continue
        if d == 1 and sz >= args.data_min:
            send_b[pid] += sz
        elif d == 0 and sz >= args.data_min:
            recv_b[pid] += sz
    spid = max(send_b, key=send_b.get)
    rpid = max(recv_b, key=recv_b.get)
    ssock = a if any(e[2] == spid and e[4] == a for e in events) else b
    rsock = b if ssock == a else a
    flow = [e for e in events if tuple(sorted((e[4], e[5]))) == best and
            ((e[2] == spid and e[4] == ssock) or (e[2] == rpid and e[4] == rsock))]
    flow.sort()
    log(f'flow {spid} sock {ssock} -> {rpid} sock {rsock}, '
        f'{pair_bytes[best] / 1048576:.2f} MiB DATA-class, {len(flow)} packets total')
    return {'senderPid': spid, 'receiverPid': rpid, 'senderSock': ssock,
            'receiverSock': rsock, 'packets': flow}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump')
    ap.add_argument('--tag', default='setup')
    ap.add_argument('--sender-sub', default='msedge')
    ap.add_argument('--receiver-sub', default='opera')
    ap.add_argument('--data-min', type=int, default=400)
    ap.add_argument('--first', type=int, default=48, help='packets to print from flow start')
    ap.add_argument('--stall-ms', type=float, default=500.0,
                    help='the big setup-stall threshold between DATA-class sender sends')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    log = lambda m: print(m, flush=True)

    t = parse_dump(args.dump, ['msedge', 'opera', 'chrome'], log=log)
    f = flow_packets(t, args, log)
    if f is None:
        return
    flow = f['packets']
    t0 = flow[0][0]
    spid, rpid = f['senderPid'], f['receiverPid']

    # classify by direction relative to sender
    rows = []
    for ts, d, pid, sz, lp, rp in flow:
        rows.append({'dtMs': round((ts - t0) / 1000.0, 3),
                     'dir': 'S>' if pid == spid else '<R',  # S> = sender emits, <R = sender receives
                     'size': sz})

    # first receiver response, first receiver DATA-class response
    first_r = next((r for r in rows if r['dir'] == '<R'), None)
    first_r_big = next((r for r in rows if r['dir'] == '<R' and r['size'] >= args.data_min), None)
    first_s_big = next((r for r in rows if r['dir'] == 'S>' and r['size'] >= args.data_min), None)

    # DATA-class sender sends and the big gaps between them (setup stall)
    big_ts = [r['dtMs'] for r in rows if r['dir'] == 'S>' and r['size'] >= args.data_min]
    stall = None
    for a, b in zip(big_ts, big_ts[1:]):
        if b - a >= args.stall_ms:
            stall = (a, b)
            break
    in_stall = [r for r in rows if stall and stall[0] <= r['dtMs'] <= stall[1]]

    res = {
        'tag': args.tag,
        'flow': {k: f[k] for k in ('senderPid', 'receiverPid', 'senderSock', 'receiverSock')},
        'firstPacket': rows[0],
        'firstSenderDataClass': first_s_big,
        'firstReceiverAny': first_r,
        'firstReceiverDataClass': first_r_big,
        'senderPacketsBeforeReceiverFirst': sum(
            1 for r in rows[:next((i for i, r in enumerate(rows) if r['dir'] == '<R'), len(rows))]),
        'senderDataClassBeforeReceiverFirst': sum(
            1 for r in rows[:next((i for i, r in enumerate(rows) if r['dir'] == '<R'), len(rows))]
            if r['dir'] == 'S>' and r['size'] >= args.data_min),
        'setupStall': ({'fromMs': stall[0], 'toMs': stall[1], 'ms': round(stall[1] - stall[0], 1),
                        'packetsInside': in_stall} if stall else None),
        'firstPacketSizeHist': dict(Counter(r['size'] for r in rows[:args.first])),
        'firstPackets': rows[:args.first],
    }
    log(f"first packet at +{rows[0]['dtMs']} ms ({rows[0]['size']} B, {rows[0]['dir']}); "
        f"first sender DATA-class at +{first_s_big['dtMs'] if first_s_big else '-'} ms; "
        f"first receiver any at +{first_r['dtMs'] if first_r else '-'} ms "
        f"({first_r['size'] if first_r else '-'} B); "
        f"first receiver DATA-class at +{first_r_big['dtMs'] if first_r_big else '-'} ms")
    log(f"sender packets emitted before receiver's first reply: "
        f"{res['senderPacketsBeforeReceiverFirst']} "
        f"(DATA-class: {res['senderDataClassBeforeReceiverFirst']})")
    if stall:
        log(f"setup stall {stall[0]:.1f}..{stall[1]:.1f} ms ({stall[1] - stall[0]:.1f} ms); "
            f"packets inside: {len(in_stall)}")
        for r in in_stall[:24]:
            log(f"  +{r['dtMs']:10.3f} ms  {r['dir']} {r['size']:5d} B")
    log(f"first {args.first} packets (dt ms, dir, size):")
    for r in rows[:args.first]:
        log(f"  +{r['dtMs']:10.3f} ms  {r['dir']} {r['size']:5d} B")

    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.dump)),
                                   f'{args.tag}-setup.json')
    with open(out, 'w', encoding='utf-8') as fh:
        json.dump(res, fh, indent=1)
    log(f'wrote {out}')


if __name__ == '__main__':
    main()
