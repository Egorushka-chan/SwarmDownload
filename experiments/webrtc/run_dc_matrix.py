"""E2 screening: isolated in-memory WebRTC DataChannel matrix benchmark.

No OPFS, no HTTP source, no SignalR, no SwarmDownload scheduler: pages talk
over direct host-to-host DataChannels only (see bench.html). The harness
launches browser slots from any combination of executables, drives signaling
through page.evaluate, controls window states, and records harness-side
progress time series plus system state into one evidence JSON.

Usage (screening, 64 MiB per directed connection):

  python experiments/webrtc/run_dc_matrix.py ^
    --browser-a "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" ^
    --browser-b "%LOCALAPPDATA%/Programs/Opera Neon/<ver>/opera.exe" ^
    --mib 64 --states A=foreground,B=background ^
    --evidence experiments/webrtc/.local/screen-mixed.json
"""

import argparse
from functools import partial
import json
import re
import sys
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import psutil
from playwright.sync_api import sync_playwright

MIB = 1024 ** 2
HERE = Path(__file__).resolve().parent
LOCAL = HERE / ".local"
LLM_PATTERN = re.compile(r"(lm[ -]?studio|ollama|llama\.exe|lmstudio)", re.I)
# Same flags as the room harness: they suppress *backgrounding* throttling, so any
# remaining slowness is attributable to the browser itself or to window state.
# --disable-features is assembled in main() so extra feature switches merge into one flag.
THROTTLE_FLAGS = ["--no-first-run", "--disable-features=msEdgeFirstRunExperience",
                  "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                  "--disable-backgrounding-occluded-windows"]
MDNS_FEATURE = "WebRtcHideLocalIpsWithMdns"  # off => real candidate IPs in SDP and getStats
STATES = ("foreground", "background", "minimized", "occluded")


def parse_states(schedule, slots):
    states = {name: "background" for name in slots}
    if schedule:
        for item in schedule.split(","):
            name, _, value = item.partition("=")
            name, value = name.strip(), value.strip()
            if value not in STATES:
                raise SystemExit(f"unknown window state {value!r} (expected one of {STATES})")
            if name not in states:
                raise SystemExit(f"unknown slot {name!r}")
            states[name] = value
    if not any(value == "foreground" for value in states.values()):
        states[slots[0]] = "foreground"
    return states


def system_snapshot():
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {"availableMiB": round(memory.available / MIB, 1),
            "usedPercent": memory.percent,
            "swapUsedMiB": round(swap.used / MIB, 1)}


def llm_processes():
    found = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            name = proc.info["name"] or ""
            if LLM_PATTERN.search(name):
                found.append({"name": name, "pid": proc.info["pid"]})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return found


def browser_processes(profile):
    """All browser processes of a launched profile (parent + children) with command lines.

    Matches processes by resolving their --user-data-dir argument to the profile path, so it
    is insensitive to path normalization differences between what Playwright passed and what
    Chromium re-prints in its command line.
    """
    target = Path(profile).resolve()
    rows = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            args = proc.info["cmdline"] or []
            udd = next((a.split("=", 1)[1] for a in args if a.lower().startswith("--user-data-dir=")), None)
            if not udd or Path(udd).resolve() != target:
                continue
            row = {"pid": proc.pid, "name": proc.info["name"],
                   "isParent": not any(a.startswith("--type=") for a in args),
                   "type": next((a.split("=", 1)[1] for a in args if a.startswith("--type=")), "browser")}
            try:
                row["rssMiB"] = round(proc.memory_info().rss / MIB, 1)
            except (psutil.Error, OSError):
                pass
            row["cmdline"] = " ".join(args)[:1500]
            rows.append(row)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError, ValueError):
            continue
    return rows


def minimize(cdp):
    window = cdp.send("Browser.getWindowForTarget")
    cdp.send("Browser.setWindowBounds",
             {"windowId": window["windowId"], "bounds": {"windowState": "minimized"}})


def place(cdp, bounds):
    window = cdp.send("Browser.getWindowForTarget")
    cdp.send("Browser.setWindowBounds", {"windowId": window["windowId"], "bounds": bounds})


def apply_states(pages, cdps, states):
    front = next(name for name, value in states.items() if value == "foreground")
    rect = {"left": 0, "top": 0, "width": 1100, "height": 850, "windowState": "normal"}
    for name, page in pages.items():
        value = states[name]
        if value == "minimized":
            minimize(cdps[name])
        elif value == "occluded":
            place(cdps[name], rect)
    place(cdps[front], rect)
    pages[front].bring_to_front()


def exchange_signals(pages, slots):
    """Full SDP handshake for every unordered pair; the lower slot offers."""
    for index, offerer in enumerate(slots):
        for answerer in slots[index + 1:]:
            sdp = pages[offerer].evaluate(f"bench.offer({json.dumps(answerer)})")
            answer = pages[answerer].evaluate(f"bench.answer({json.dumps(offerer)}, {json.dumps(sdp)})")
            pages[offerer].evaluate(f"bench.complete({json.dumps(answerer)}, {json.dumps(answer)})")


def collect_progress(pages, slots, timeout_s, stats_interval=0.0, allow_timeout=False):
    series, stats_series, next_stats = [], [], 0.
    deadline = time.time() + timeout_s
    while True:
        snapshot = {name: pages[name].evaluate("bench.progress()") for name in slots}
        series.append({"t": round(time.time(), 3), "conns": snapshot})
        done = all(conn["done"] for snap in snapshot.values() for conn in snap["conns"].values())
        if done:
            return series, stats_series, False
        if time.time() > deadline:
            if not allow_timeout:
                raise SystemExit("benchmark timed out; check that all channels opened")
            return series, stats_series, True  # partial capture: stall evidence
        if stats_interval > 0 and time.time() >= next_stats:
            next_stats = time.time() + stats_interval
            stats_series.append({"t": round(time.time(), 3),
                                 "stats": {name: pages[name].evaluate("bench.sctpStats()") for name in slots}})
        time.sleep(1.0)


def summarize(run):
    """One line per directed connection: rate, backpressure waits, gap percentiles."""
    lines = []
    for name, dump in run["dumps"].items():
        for peer, conn in dump["conns"].items():
            send = conn["send"]
            recv = conn["recv"]
            route = conn.get("route") or []
            pair = next((p for p in route if p.get("localIp") or p.get("remoteIp")), route[0] if route else {})
            binding = f"{pair.get('localIp')} -> {pair.get('remoteIp')}" if pair else "?"
            # ICE-level RTT of the selected candidate pair (getStats candidate-pair), recorded
            # per run; mapped against the ctl-channel RTT to separate transport-path latency
            # from SCTP/application-side latency (audit §15.8).
            crt = next((p.get("currentRoundTripTime") for p in route
                        if p.get("currentRoundTripTime") is not None), None)
            lines.append(
                f"  {name} -> {peer} [{binding}]: sent {send['bytes'] / MIB:8.1f} MiB in "
                f"{send['durationMs'] / 1000:7.1f} s = {send['rateMibPerSecond'] or 0:6.2f} MiB/s | "
                f"recv {recv['bytes'] / MIB:8.1f} MiB @ {recv['rateMibPerSecond'] or 0:6.2f} MiB/s | "
                f"bpWaits {send['bpWaits']:5d} bpWait {send['bpWaitMs'] / 1000:7.1f} s "
                f"drain {send['bpDrainRateMibPerSecond'] or 0:6.2f} MiB/s | "
                f"gaps p50 {recv['gapP50'] or 0:6.2f} p99 {recv['gapP99'] or 0:7.2f} max {recv['gapMax'] or 0:8.2f} ms | "
                f"sctpMax {conn['sctpMaxMessageSize']} lag p99 {dump['lag']['p99'] or 0:.1f} ms"
                + (f" | ctl rtt p50 {conn['ctl']['rttP50'] or 0:6.1f} p99 {conn['ctl']['rttP99'] or 0:6.1f} "
                   f"max {conn['ctl']['rttMax'] or 0:6.1f} ms (n={conn['ctl']['pongsGot']})"
                   if conn.get("ctl") else "")
                + (f" | ice crt {crt * 1000:6.1f} ms" if crt is not None else ""))
    return "\n".join(lines)


def ctl_pings_map(mode, directions, slots):
    """Who emits control pings: both / bulk-senders only / bulk-receivers only.

    Returns per-slot target lists (None = ping every peer, the bench default).
    """
    names = [name for name, _ in slots]
    senders = {name: (directions.get(name, []) if directions else [n for n in names if n != name])
               for name in names}
    if mode == "both":
        return {name: None for name in names}
    ctl = {name: [] for name in names}
    for sender, targets in senders.items():
        for target in targets:
            ctl[sender if mode == "sender" else target].append(target if mode == "sender" else sender)
    return ctl


def run_once(pw, args, slots, states, run_index):
    work = LOCAL / args.tag / f"run-{run_index}"
    work.mkdir(parents=True, exist_ok=True)
    pages, cdps, versions = {}, {}, {}
    contexts = []
    netlog_dir = None
    if args.net_log:
        netlog_dir = Path(args.net_log).resolve()
        netlog_dir.mkdir(parents=True, exist_ok=True)
    try:
        for name, executable in slots:
            profile = work / f"profile-{name}"
            launch_args = list(args.flags)
            if netlog_dir:
                launch_args += [f"--log-net-log={netlog_dir / f'{args.tag}-r{run_index}-{name}.json'}",
                                "--net-log-capture-mode=IncludeSensitive"]
            context = pw.chromium.launch_persistent_context(
                str(profile), executable_path=str(executable), headless=args.headless,
                args=launch_args)
            contexts.append(context)
            page = context.pages[0]
            page.goto(args.page_url)
            page.wait_for_function("() => window.bench !== undefined")
            page.evaluate("config => bench.init(config)", {
                "self": name, "frameBytes": args.frame, "highWater": args.high_water,
                "totalBytes": int(args.mib * MIB),
                # With --directions given, unlisted slots send nothing; without it everyone sends.
                "sendTo": (args.directions_map.get(name, []) if args.directions_map else None),
                "ctlMode": args.ctl_mode, "ctlSend": args.ctl_pings_map.get(name),
                "ifaceFilter": args.iface_map.get(name, "")})
            cdp = context.new_cdp_session(page)
            cdps[name] = cdp
            version = cdp.send("Browser.getVersion")
            versions[name] = {"executable": str(executable), "product": version.get("product"),
                              "revision": version.get("revision"), "userAgent": version.get("userAgent")}
            pages[name] = page
        names = [name for name, _ in slots]
        apply_states(pages, cdps, states)
        exchange_signals(pages, names)
        time.sleep(2.0)  # let ICE connect and channels open
        for page in pages.values():
            page.evaluate("bench.start()")
        series, stats_series, timed_out = collect_progress(
            pages, names, timeout_s=int(args.mib * 4 + 120),
            stats_interval=args.stats_interval, allow_timeout=args.allow_timeout)
        time.sleep(3.0)  # grace for in-flight frames
        dumps = {name: pages[name].evaluate("bench.dump()") for name in names}
        processes = {name: browser_processes(work / f"profile-{name}") for name in names}
        command_lines = {name: next((row["cmdline"] for row in processes[name] if row["isParent"]), "")
                         for name in names}
        return {"versions": versions, "processes": processes, "browserCommandLines": command_lines,
                "memoryEnd": system_snapshot(), "progressSeries": series, "statsSeries": stats_series,
                "timedOut": timed_out, "dumps": dumps,
                "netLogFiles": ({name: str(netlog_dir / f"{args.tag}-r{run_index}-{name}.json")
                                 for name in names} if netlog_dir else {})}
    finally:
        for context in contexts:
            try:
                context.close()
            except Exception:
                pass
        time.sleep(1.0)
        for name in [slot[0] for slot in slots]:
            profile = work / f"profile-{name}"
            for _ in range(20):
                if not browser_processes(profile):
                    break
                time.sleep(0.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser-a", type=Path, required=True)
    parser.add_argument("--browser-b", type=Path, required=True)
    parser.add_argument("--browser-c", type=Path)
    parser.add_argument("--mib", type=float, default=64.0, help="bytes sent per directed connection")
    parser.add_argument("--frame", type=int, default=64 * 1024)
    parser.add_argument("--high-water", type=int, default=MIB, help="sender backpressure threshold, bytes")
    parser.add_argument("--states", default="", help="window state schedule, e.g. A=foreground,B=minimized")
    parser.add_argument("--directions", default="",
                        help="restrict bulk sending, e.g. 'A=B' or 'A=B,C'; default: every slot sends")
    parser.add_argument("--ctl-mode", choices=["separate", "shared", "off"], default="separate",
                        help="control pings on a dedicated channel vs interleaved into the bulk stream vs none")
    parser.add_argument("--ctl-pings", choices=["both", "sender", "receiver"], default="both",
                        help="with --ctl-mode separate: which side emits control pings, derived from --directions")
    parser.add_argument("--iface", default="",
                        help="force candidate addresses: one prefix for all slots ('192.168.3.') "
                             "or per slot 'A=192.168.3.,B=172.23.96.'; empty = no filter. "
                             "Requires --real-ips so SDP carries real IPs instead of mDNS names")
    parser.add_argument("--real-ips", action="store_true",
                        help=f"disable {MDNS_FEATURE} so SDP/getStats show real candidate IPs "
                             "(needed for --iface and for recording bindings)")
    parser.add_argument("--net-log", type=Path,
                        help="directory for per-slot Chromium net-log dumps (--log-net-log); "
                             "files are flushed on browser exit: <tag>-r<run>-<slot>.json")
    parser.add_argument("--allow-timeout", action="store_true",
                        help="on run timeout, write evidence with partial data instead of aborting")
    parser.add_argument("--stats-interval", type=float, default=5.0,
                        help="seconds between WebRTC transport-stat snapshots; 0 disables")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--tag", default="dc-matrix")
    parser.add_argument("--no-throttle-flags", action="store_true",
                        help="launch browsers without backgrounding-throttling suppression")
    parser.add_argument("--headless", action="store_true",
                        help="launch browsers headless (network-service probe, no window effects)")
    parser.add_argument("--extra-arg", action="append", default=[],
                        help="extra Chromium launch argument, repeatable; applied to every slot "
                             "(measurement-only, e.g. --enable-logging=stderr --vmodule=...)")
    parser.add_argument("--browser-stderr", action="store_true",
                        help="surface browser-process stderr via playwright (sets DEBUG=pw:browser) "
                             "so --enable-logging=stderr output reaches the harness console")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()

    slots = [("A", args.browser_a), ("B", args.browser_b)]
    if args.browser_c:
        slots.append(("C", args.browser_c))
    for name, executable in slots:
        if not executable.exists():
            raise SystemExit(f"browser executable for slot {name} not found: {executable}")
    args.flags = [] if args.no_throttle_flags else [
        flag for flag in THROTTLE_FLAGS if not flag.startswith("--disable-features")]
    features = ([] if args.no_throttle_flags else
                [flag.split("=", 1)[1] for flag in THROTTLE_FLAGS if flag.startswith("--disable-features")])
    if args.real_ips:
        features.append(MDNS_FEATURE)
    if features:
        args.flags.append("--disable-features=" + ",".join(features))
    args.flags += list(args.extra_arg)
    if args.browser_stderr:
        # Playwright pipes browser stdio; DEBUG=pw:browser makes it print the
        # browser processes' stderr (incl. --enable-logging=stderr) to our stderr.
        import os
        os.environ["DEBUG"] = "pw:browser"
    args.iface_map = {name: "" for name, _ in slots}
    if args.iface:
        if "=" in args.iface:
            for item in args.iface.split(","):
                name, _, prefix = item.partition("=")
                name = name.strip().upper()
                if name not in args.iface_map:
                    raise SystemExit(f"unknown slot {name!r} in --iface")
                args.iface_map[name] = prefix.strip()
        else:
            for name in args.iface_map:
                args.iface_map[name] = args.iface.strip()
        if not args.real_ips:
            raise SystemExit("--iface requires --real-ips: SDP must carry real candidate IPs, not mDNS names")
    states = parse_states(args.states, [name for name, _ in slots])
    directions = {}
    if args.directions:
        for item in args.directions.split(","):
            slot, _, targets = item.partition("=")
            slot = slot.strip().upper()
            if slot not in [name for name, _ in slots]:
                raise SystemExit(f"unknown slot {slot!r} in --directions")
            directions[slot] = [t.strip().upper() for t in targets.split(",") if t.strip()]
            for target in directions[slot]:
                if target not in [name for name, _ in slots]:
                    raise SystemExit(f"unknown target slot {target!r} in --directions")
    args.directions_map = directions
    args.ctl_pings_map = ctl_pings_map(args.ctl_pings, directions, slots)
    args.tag = re.sub(r"[^A-Za-z0-9_.-]", "_", args.tag)

    # Serve bench.html over localhost HTTP: localhost is a secure context and the
    # origin matches the application's own threat model.
    handler = partial(SimpleHTTPRequestHandler, directory=str(HERE))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    args.page_url = f"http://127.0.0.1:{server.server_port}/bench.html"

    evidence = {"schema": "dc-matrix/2", "tag": args.tag,
                "generatedUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "config": {"mibPerDirection": args.mib, "frameBytes": args.frame,
                           "highWaterBytes": args.high_water, "throttleFlags": args.flags,
                           "states": states, "directions": directions,
                           "ctlMode": args.ctl_mode, "ctlPings": args.ctl_pings,
                           "iface": args.iface_map, "realIps": args.real_ips,
                           "statsIntervalSeconds": args.stats_interval},
                "systemStart": system_snapshot(), "llmProcessesStart": llm_processes(),
                "runs": []}
    with sync_playwright() as pw:
        for run_index in range(1, args.repeat + 1):
            print(f"[{args.tag}] run {run_index}/{args.repeat}: states={states}", flush=True)
            run = run_once(pw, args, slots, states, run_index)
            run["versions"] = {name: run["versions"][name] for name, _ in slots}
            evidence["runs"].append(run)
            print(summarize(run), flush=True)
            if run.get("timedOut"):
                print(f"[{args.tag}] run {run_index} TIMED OUT — partial evidence captured", flush=True)

    evidence["systemEnd"] = system_snapshot()
    evidence["llmProcessesEnd"] = llm_processes()
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=1), encoding="utf-8")
    server.shutdown()
    print(f"evidence written to {args.evidence}")


if __name__ == "__main__":
    sys.exit(main())