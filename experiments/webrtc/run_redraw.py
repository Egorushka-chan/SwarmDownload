"""Redraw experiment (PERFORMANCE_AUDIT.md §16.8, directed probe 2).

Question: is the slow draw a per-ASSOCIATION state? If yes, tearing down the
RTCPeerConnection (the ICE+DTLS+SCTP association) and creating a fresh one
WITHIN the same two pages (same browser processes) must redraw the regime —
and that is simultaneously the production mitigation candidate (measure the
first probe, recreate the transport when pinned, repeat).

Design: one pair of pages; attempts 1..K. Per attempt:
  1. bench.offer/answer/complete  (bench.html closes the previous association
     on both sides -> a fresh RTCPeerConnection = fresh SCTP association)
  2. sender runs bench.probe(peer, bytes): a small bulk transfer with the same
     sendLoop backpressure semantics; returns rate, first-300 ms rate, waits.
  3. receiver side bytes are read via bench.progress().
The attempt sequence starts cold (fresh browser launch) and continues warm,
mirroring what a production loader could do.

Measurement-only; no production code touched.

Usage:
  python run_redraw.py --browser-a <sender.exe> --browser-b <receiver.exe> ^
    --attempts 12 --probe-mib 4 --tag redraw-eo ^
    --evidence experiments/webrtc/.local/redraw-eo.json
"""

import argparse
import json
import time
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import psutil
from playwright.sync_api import sync_playwright

from run_dc_matrix import (HERE, LOCAL, MIB, MDNS_FEATURE, apply_states,
                           browser_processes, llm_processes, system_snapshot)


def find_receiver_ns_pid(exe_b, profile_b):
    """Network service utility pid of the receiver browser (§16.9 freeze test).

    Chromium children carry the root's --user-data-dir, so matching the
    persistent context's profile directory picks the right tree even when both
    slots run the same executable.
    """
    marker = f"--user-data-dir={profile_b}"
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            args = proc.info["cmdline"] or []
            if exe_b.name.lower() not in (proc.info["name"] or "").lower():
                continue
            joined = " ".join(args)
            if marker in joined and "--utility-sub-type=network.mojom.NetworkService" in joined:
                return proc.info["pid"]
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return None


def run_attempt(pages, sender, receiver, probe_bytes, freeze=None):
    """One fresh association + probe. Returns per-attempt metrics.

    freeze: optional (ns_pid, after_ms, duration_ms) - suspends the receiver's
    network service once mid-TRANSFER (§16.9 causal gate test); after_ms counts
    from the probe start, not from the association setup.
    """

    def start_freeze():
        ns_pid, after_ms, duration_ms = freeze

        def freeze_job():
            time.sleep(after_ms / 1000.0)
            try:
                process = psutil.Process(ns_pid)
                process.suspend()
                time.sleep(duration_ms / 1000.0)
                process.resume()
            except (psutil.Error, OSError):
                pass

        thread = Thread(target=freeze_job, daemon=True)
        thread.start()
        return thread

    freeze_thread = None
    try:
        sdp = pages[sender].evaluate(f"bench.offer({json.dumps(receiver)})")
        answer = pages[receiver].evaluate(f"bench.answer({json.dumps(sender)}, {json.dumps(sdp)})")
        pages[sender].evaluate(f"bench.complete({json.dumps(receiver)}, {json.dumps(answer)})")
        time.sleep(2.0)  # let ICE connect and channels open (matches run_dc_matrix)
        if freeze is not None:
            freeze_thread = start_freeze()
        t0 = time.time()
        result = pages[sender].evaluate("bytes => bench.probe(" + json.dumps(receiver) + ", bytes)",
                                        probe_bytes)
        # bench.progress() conns are keyed by PEER label: on the receiver page the
        # connection to the sender is labeled with the sender's slot name.
        recv = pages[receiver].evaluate("bench.progress()")["conns"][sender]
        result["wallMs"] = round((time.time() - t0) * 1000, 1)
        result["recvBytes"] = recv["recv"]
    finally:
        if freeze_thread is not None:
            freeze_thread.join()
    # Per-attempt association identity + any exposed SCTP counters: nominated
    # candidate pair (ports show whether attempts reuse or allocate fresh
    # 5-tuples) and the build-agnostic SCTP stats snapshot (congestionWindow is
    # exposed by none of the current builds, recorded anyway).
    recv_dump = pages[receiver].evaluate("bench.dump()")
    result["receiverRoute"] = recv_dump["conns"][sender].get("route")
    result["receiverSctpMax"] = recv_dump["conns"][sender].get("sctpMaxMessageSize")
    result["receiverGapsMs"] = recv_dump["conns"][sender].get("recv", {}).get("gaps")
    # Sender-side bufferedAmount trace: correlates the 512 KiB batch refill
    # (bufferedamountlow) with receiver-side burst windows / dead airs (§16.9).
    sender_dump = pages[sender].evaluate("bench.dump()")
    result["senderBufferedSeries"] = sender_dump["conns"][receiver].get("send", {}).get("bufferedSeries")
    # On the sender page conns are keyed by the PEER label (= receiver name).
    result["senderSctpStats"] = pages[sender].evaluate("bench.sctpStats()")[receiver]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser-a", type=Path, required=True, help="sender slot A")
    parser.add_argument("--browser-b", type=Path, required=True, help="receiver slot B")
    parser.add_argument("--attempts", type=int, default=12)
    parser.add_argument("--probe-mib", type=float, default=4.0,
                        help="probe transfer size per attempt (per directed connection)")
    parser.add_argument("--frame", type=int, default=64 * 1024)
    parser.add_argument("--high-water", type=int, default=MIB)
    parser.add_argument("--states", default="A=foreground,B=background")
    parser.add_argument("--recv-stall-ms", type=int, default=0,
                        help="receiver-side delivery lag: busy-wait the receiver renderer this long per frame (§16.9 window-gate test)")
    parser.add_argument("--recv-stall-every", type=int, default=1,
                        help="apply the receiver stall to every Nth frame (1 = every frame)")
    parser.add_argument("--ns-freeze-ms", type=int, default=0,
                        help="causal gate test: suspend the receiver's network service process this long once per attempt (§16.9)")
    parser.add_argument("--ns-freeze-after-ms", type=int, default=800,
                        help="delay from probe start to the network-service freeze")
    parser.add_argument("--real-ips", action="store_true")
    parser.add_argument("--tag", default="redraw")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()

    for name, exe in (("A", args.browser_a), ("B", args.browser_b)):
        if not exe.exists():
            raise SystemExit(f"browser executable for slot {name} not found: {exe}")

    probe_bytes = int(args.probe_mib * MIB)
    flags = ["--no-first-run", "--disable-background-timer-throttling",
             "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]
    if args.real_ips:
        flags.append("--disable-features=" + MDNS_FEATURE)

    states = {}
    for item in args.states.split(","):
        k, _, v = item.partition("=")
        states[k.strip()] = v.strip()

    handler = partial(SimpleHTTPRequestHandler, directory=str(HERE))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    page_url = f"http://127.0.0.1:{server.server_port}/bench.html"

    evidence = {"schema": "dc-redraw/1", "tag": args.tag,
                "generatedUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "config": {"attempts": args.attempts, "probeMib": args.probe_mib,
                           "frameBytes": args.frame, "highWaterBytes": args.high_water,
                           "recvStallMs": args.recv_stall_ms,
                           "recvStallEvery": args.recv_stall_every,
                           "nsFreezeMs": args.ns_freeze_ms,
                           "nsFreezeAfterMs": args.ns_freeze_after_ms,
                           "sender": str(args.browser_a), "receiver": str(args.browser_b),
                           "states": states, "flags": flags},
                "systemStart": system_snapshot(), "llmProcessesStart": llm_processes(),
                "attempts": []}

    with sync_playwright() as pw:
        work = LOCAL / args.tag
        work.mkdir(parents=True, exist_ok=True)
        contexts, pages, cdps, versions = [], {}, {}, {}
        try:
            for name, executable in (("A", args.browser_a), ("B", args.browser_b)):
                profile = work / f"profile-{name}"
                context = pw.chromium.launch_persistent_context(
                    str(profile), executable_path=str(executable), args=flags)
                contexts.append(context)
                page = context.pages[0]
                page.goto(page_url)
                page.wait_for_function("() => window.bench !== undefined")
                page.evaluate("config => bench.init(config)", {
                    "self": name, "frameBytes": args.frame, "highWater": args.high_water,
                    "totalBytes": probe_bytes, "sendTo": None,
                    "ctlMode": "off", "ctlSend": [], "ifaceFilter": "",
                    "recvStallMs": args.recv_stall_ms if name == "B" else 0,
                    "recvStallEvery": args.recv_stall_every})
                cdp = context.new_cdp_session(page)
                cdps[name] = cdp
                versions[name] = cdp.send("Browser.getVersion").get("product")
                pages[name] = page
            apply_states(pages, cdps, states)
            ns_freeze = None
            if args.ns_freeze_ms > 0:
                ns_pid = find_receiver_ns_pid(args.browser_b, work / "profile-B")
                if ns_pid is None:
                    raise SystemExit("receiver network service process not found")
                print(f"[{args.tag}] receiver network service pid {ns_pid}, "
                      f"freeze {args.ns_freeze_ms} ms after {args.ns_freeze_after_ms} ms "
                      f"of each probe", flush=True)
                ns_freeze = (ns_pid, args.ns_freeze_after_ms, args.ns_freeze_ms)
            print(f"[{args.tag}] {versions['A']} (sender) -> {versions['B']} (receiver), "
                  f"{args.attempts} attempts x {args.probe_mib} MiB", flush=True)

            for k in range(1, args.attempts + 1):
                try:
                    r = run_attempt(pages, "A", "B", probe_bytes, freeze=ns_freeze)
                except Exception as error:            # attempt failed: log and continue
                    r = {"error": str(error)[:300]}
                r["attempt"] = k
                evidence["attempts"].append(r)
                if "error" in r:
                    print(f"  attempt {k:3d}: FAILED — {r['error']}", flush=True)
                    continue
                recv_mib = r["recvBytes"] / MIB
                route = (r.get("receiverRoute") or [{}])
                pair = next((p for p in route if p.get("localIp") or p.get("remoteIp")),
                            route[0] if route else {})
                binding = (f"{pair.get('localIp')}:{pair.get('localPort')} -> "
                           f"{pair.get('remoteIp')}:{pair.get('remotePort')}")
                sctp = r.get("senderSctpStats", {}).get("sctp")
                cwnd = sctp.get("congestionWindow") if sctp else None
                print(f"  attempt {k:3d}: rate {r['rate']:8.2f} MiB/s | first300 "
                      f"{r['first300Rate']:8.2f} | {r['attemptMs']:7.1f} ms | recv "
                      f"{recv_mib:5.2f} MiB | waits {r['bpWaits']} | {binding} | "
                      f"cwnd {cwnd}", flush=True)

            evidence["processes"] = {name: browser_processes(work / f"profile-{name}")
                                     for name in ("A", "B")}
        finally:
            for context in contexts:
                try:
                    context.close()
                except Exception:
                    pass
            time.sleep(1.0)

    evidence["systemEnd"] = system_snapshot()
    evidence["llmProcessesEnd"] = llm_processes()
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=1), encoding="utf-8")
    server.shutdown()
    print(f"evidence written to {args.evidence}")


if __name__ == "__main__":
    main()
