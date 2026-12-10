"""In-association regime-switch experiment (PERFORMANCE_AUDIT.md §17, directed item 3).

Question: can the fast/slow regime be switched INSIDE one continuously existing
SCTP association — by idle, by a forced receiver network-service freeze (>= RTO,
which forces T3-RTX), by receiver JS delivery lag, by a dribbled sender input,
or by a deep bulk burst after each of these — WITHOUT recreating the
RTCPeerConnection? Fresh associations at the end serve as the control (the
§16.8.2 redraw experiment showed redraws do not flip the session's draw).

One pair of pages; ONE offer/answer/complete; phases 1..K probe the same
association. Per phase the sender runs bench.probe() (or bench.probe(...,
{dribble:...})) and the harness records rate, first-300 ms rate, backpressure
waits, receiver dead-air gaps and the sender bufferedAmount series.

Measurement-only; no production code touched.

Usage:
  python run_inassoc.py --browser-a <sender.exe> --browser-b <receiver.exe> ^
    --tag inassoc-oo --evidence experiments/webrtc/.local/inassoc-oo.json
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
from run_redraw import find_receiver_ns_pid


def ns_freeze_once(ns_pid, after_ms, duration_ms):
    """Suspend the receiver's network service once (§16.9 causal gate test)."""

    def job():
        time.sleep(after_ms / 1000.0)
        try:
            proc = psutil.Process(ns_pid)
            proc.suspend()
            time.sleep(duration_ms / 1000.0)
            proc.resume()
        except (psutil.Error, OSError):
            pass

    thread = Thread(target=job, daemon=True)
    thread.start()
    return thread


def run_probe(pages, sender, receiver, probe_bytes, opts=None, freeze=None):
    """One probe on the CURRENT association + metric collection."""
    freeze_thread = None
    try:
        call = "bytes => bench.probe(" + json.dumps(receiver) + ", bytes"
        if opts:
            call += ", " + json.dumps(opts)
        call += ")"
        if freeze is not None:
            freeze_thread = ns_freeze_once(freeze[0], freeze[1], freeze[2])
        t0 = time.time()
        result = pages[sender].evaluate(call, probe_bytes)
        recv = pages[receiver].evaluate("bench.progress()")["conns"][sender]
        result["wallMs"] = round((time.time() - t0) * 1000, 1)
        result["recvBytes"] = recv["recv"]
        recv_dump = pages[receiver].evaluate("bench.dump()")
        result["receiverGapsMs"] = recv_dump["conns"][sender].get("recv", {}).get("gaps")
        sender_dump = pages[sender].evaluate("bench.dump()")
        result["senderBufferedSeries"] = sender_dump["conns"][receiver].get(
            "send", {}).get("bufferedSeries")
        return result
    finally:
        if freeze_thread is not None:
            freeze_thread.join()


def new_association(pages, sender, receiver):
    sdp = pages[sender].evaluate(f"bench.offer({json.dumps(receiver)})")
    answer = pages[receiver].evaluate(
        f"bench.answer({json.dumps(sender)}, {json.dumps(sdp)})")
    pages[sender].evaluate(
        f"bench.complete({json.dumps(receiver)}, {json.dumps(answer)})")
    time.sleep(2.0)  # let ICE connect and channels open


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser-a", type=Path, required=True, help="sender slot A")
    parser.add_argument("--browser-b", type=Path, required=True, help="receiver slot B")
    parser.add_argument("--probe-mib", type=float, default=4.0)
    parser.add_argument("--dribble-mib", type=float, default=2.0)
    parser.add_argument("--dribble-ms", type=int, default=10)
    parser.add_argument("--idle-seconds", type=float, default=10.0)
    parser.add_argument("--frame", type=int, default=64 * 1024)
    parser.add_argument("--high-water", type=int, default=MIB)
    parser.add_argument("--recv-stall-ms", type=int, default=20)
    parser.add_argument("--freeze-after-ms", type=int, default=400)
    parser.add_argument("--states", default="A=foreground,B=background")
    parser.add_argument("--real-ips", action="store_true")
    parser.add_argument("--tag", default="inassoc")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()

    for name, exe in (("A", args.browser_a), ("B", args.browser_b)):
        if not exe.exists():
            raise SystemExit(f"browser executable for slot {name} not found: {exe}")

    probe_bytes = int(args.probe_mib * MIB)
    dribble_bytes = int(args.dribble_mib * MIB)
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

    evidence = {"schema": "dc-inassoc/1", "tag": args.tag,
                "generatedUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "config": {"probeMib": args.probe_mib, "dribbleMib": args.dribble_mib,
                           "dribbleMs": args.dribble_ms, "idleSeconds": args.idle_seconds,
                           "frameBytes": args.frame, "highWaterBytes": args.high_water,
                           "recvStallMs": args.recv_stall_ms,
                           "freezeAfterMs": args.freeze_after_ms,
                           "sender": str(args.browser_a), "receiver": str(args.browser_b),
                           "states": states, "flags": flags},
                "systemStart": system_snapshot(), "llmProcessesStart": llm_processes(),
                "phases": []}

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
                    "recvStallMs": 0, "recvStallEvery": 1})
                cdp = context.new_cdp_session(page)
                cdps[name] = cdp
                versions[name] = cdp.send("Browser.getVersion").get("product")
                pages[name] = page
            apply_states(pages, cdps, states)

            ns_pid = find_receiver_ns_pid(args.browser_b, work / "profile-B")
            if ns_pid is None:
                raise SystemExit("receiver network service process not found")

            print(f"[{args.tag}] {versions['A']} (sender) -> {versions['B']} "
                  f"(receiver); receiver NS pid {ns_pid}", flush=True)

            phase_log = []

            def record(name, result, note=""):
                result["phase"] = name
                result["note"] = note
                evidence["phases"].append(result)
                gaps = result.get("receiverGapsMs")
                dead = [round(g, 1) for g in gaps if g >= 200] \
                    if isinstance(gaps, list) else []
                line = (f"  {name:24s} rate {result.get('rate', 0):8.2f} MiB/s | "
                        f"first300 {result.get('first300Rate', 0):8.2f} | "
                        f"{result.get('attemptMs', 0):7.1f} ms | waits "
                        f"{result.get('bpWaits', 0)}")
                if dead:
                    line += f" | receiver dead airs >=200 ms: {dead}"
                if note:
                    line += f" | {note}"
                print(line, flush=True)
                phase_log.append(name)

            new_association(pages, "A", "B")
            print(f"[{args.tag}] association established; phases on ONE association",
                  flush=True)

            r = run_probe(pages, "A", "B", probe_bytes)
            record("p01_base", r)
            r = run_probe(pages, "A", "B", probe_bytes)
            record("p02_base", r)

            time.sleep(args.idle_seconds)
            r = run_probe(pages, "A", "B", probe_bytes)
            record("p03_idle_then_probe", r, f"idle {args.idle_seconds:g} s")

            r = run_probe(pages, "A", "B", probe_bytes,
                          freeze=(ns_pid, args.freeze_after_ms, 400))
            record("p04_nsfreeze400", r, "receiver NS suspended 400 ms mid-transfer")

            r = run_probe(pages, "A", "B", probe_bytes,
                          freeze=(ns_pid, args.freeze_after_ms, 700))
            record("p05_nsfreeze700", r, "receiver NS suspended 700 ms mid-transfer (>= rto_min)")

            pages["B"].evaluate(f"bench.setRecvStall({args.recv_stall_ms})")
            r = run_probe(pages, "A", "B", probe_bytes)
            pages["B"].evaluate("bench.setRecvStall(0)")
            record("p06_recvstall", r, f"receiver JS stall {args.recv_stall_ms} ms/frame")

            r = run_probe(pages, "A", "B", dribble_bytes,
                          opts={"dribble": True, "dribbleMs": args.dribble_ms})
            record("p07_dribble", r, f"dribble input {args.dribble_mib:g} MiB "
                    f"({args.dribble_ms} ms/frame)")

            r = run_probe(pages, "A", "B", probe_bytes)
            record("p08_burst_after_dribble", r, "deep bulk right after dribble")

            r = run_probe(pages, "A", "B", probe_bytes)
            record("p09_post", r)

            time.sleep(args.idle_seconds)
            r = run_probe(pages, "A", "B", probe_bytes)
            record("p10_idle2_then_probe", r, f"idle {args.idle_seconds:g} s again")

            # Control: fresh associations in the same minutes (§16.8.2 redraw).
            new_association(pages, "A", "B")
            r = run_probe(pages, "A", "B", probe_bytes)
            record("c11_redraw", r, "NEW association (control)")
            r = run_probe(pages, "A", "B", probe_bytes)
            record("c12_redraw2", r, "NEW association attempt 2 (control)")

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
