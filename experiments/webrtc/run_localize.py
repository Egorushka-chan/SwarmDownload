"""Localization ladder for the session-sticky slow state (PERFORMANCE_AUDIT.md §16.9).

§16.8.2 established: the slow regime survives RTCPeerConnection recreation.
This driver climbs the destruction ladder, one boundary per level, and asks at
each level: is the association drawn fresh, or does the state survive?

  L0  baseline (slow session, 2 probes)
  L1  page.reload() on both sides (same contexts)
  L2  new tab: context.newPage() both sides, old pages closed
  L3  new browser context, sender side (same browser process, new profile partition)
  L4  new renderer process: kill slot A renderers, Chromium revives the page
  L5  network service restart: kill the NS utility process (browser auto-restarts it)
      - L5a sender side, L5b receiver side
  L6  full restart of the sender browser, then optionally receiver

Every probe = one fresh RTCPeerConnection + bench.probe (4 MiB default).
Per level: rates + process identity (browser root, renderer pids, network
service pid) before/after. Measurement-only; no production code touched.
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

from run_dc_matrix import HERE, LOCAL, MIB, MDNS_FEATURE, system_snapshot, llm_processes

FLAGS = ["--no-first-run", "--disable-background-timer-throttling",
         "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]


def tree_snapshot(exe_name):
    """All processes running exe_name: {pid: {ppid, type, subtype}}."""
    out = {}
    for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
        try:
            name = (proc.info["name"] or "").lower()
            if exe_name.lower() not in name:
                continue
            args = proc.info["cmdline"] or []
            joined = " ".join(args)
            subtype = next((a.split("=", 1)[1] for a in args
                            if a.startswith("--utility-sub-type=")), "")
            out[proc.info["pid"]] = {
                "ppid": proc.info["ppid"],
                "type": next((a.split("=", 1)[1] for a in args if a.startswith("--type=")),
                             "browser"),
                "subtype": subtype,
            }
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return out


def new_processes(before, after):
    return {pid: info for pid, info in after.items() if pid not in before}


def slot_identity(exe_name, roots):
    """Browser root + renderer pids + network service pid for one slot's tree."""
    snap = tree_snapshot(exe_name)
    mine = {pid: info for pid, info in snap.items()
            if pid in roots or info["ppid"] in roots or
            any(pid == r or info["ppid"] == r for r in roots)}
    # include grandchildren (renderer's children etc.) transitively
    changed = True
    while changed:
        changed = False
        for pid, info in snap.items():
            if pid not in mine and info["ppid"] in mine:
                mine[pid] = info
                changed = True
    renderers = [p for p, i in mine.items() if i["type"] == "renderer"]
    ns = [p for p, i in mine.items()
          if i["type"] == "utility" and "network.mojom.NetworkService" in i["subtype"]]
    roots_live = [p for p in roots if p in snap]
    return {"roots": roots_live, "renderers": sorted(renderers),
            "networkService": ns[0] if ns else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser-a", type=Path, required=True, help="sender slot A")
    parser.add_argument("--browser-b", type=Path, required=True, help="receiver slot B")
    parser.add_argument("--attempts-per-level", type=int, default=2)
    parser.add_argument("--probe-mib", type=float, default=4.0)
    parser.add_argument("--frame", type=int, default=64 * 1024)
    parser.add_argument("--tag", default="localize")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()

    probe_bytes = int(args.probe_mib * MIB)
    flags = FLAGS + ["--disable-features=" + MDNS_FEATURE]
    exe_a = args.browser_a.name.lower()

    handler = partial(SimpleHTTPRequestHandler, directory=str(HERE))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    handler2 = partial(SimpleHTTPRequestHandler, directory=str(HERE))
    server2 = ThreadingHTTPServer(("127.0.0.1", 0), handler2)
    Thread(target=server2.serve_forever, daemon=True).start()
    page_url = f"http://127.0.0.1:{server.server_port}/bench.html"
    page_url2 = f"http://127.0.0.1:{server2.server_port}/bench.html"

    def probe(pages, sender, receiver):
        sdp = pages[sender].evaluate(f"bench.offer({json.dumps(receiver)})")
        answer = pages[receiver].evaluate(f"bench.answer({json.dumps(sender)}, {json.dumps(sdp)})")
        pages[sender].evaluate(f"bench.complete({json.dumps(receiver)}, {json.dumps(answer)})")
        time.sleep(2.0)
        result = pages[sender].evaluate(
            "bytes => bench.probe(" + json.dumps(receiver) + ", bytes)", probe_bytes)
        recv = pages[receiver].evaluate("bench.progress()")["conns"][sender]
        result["recvBytes"] = recv["recv"]
        return result

    def init_page(page, name, url=None):
        page.goto(url or page_url)
        page.wait_for_function("() => window.bench !== undefined")
        page.evaluate("config => bench.init(config)", {
            "self": name, "frameBytes": args.frame, "highWater": MIB,
            "totalBytes": probe_bytes, "sendTo": None,
            "ctlMode": "off", "ctlSend": [], "ifaceFilter": ""})

    evidence = {"schema": "dc-localize/1", "tag": args.tag,
                "generatedUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "config": {"attemptsPerLevel": args.attempts_per_level,
                           "probeMib": args.probe_mib, "frameBytes": args.frame,
                           "sender": str(args.browser_a), "receiver": str(args.browser_b),
                           "flags": flags},
                "systemStart": system_snapshot(), "llmProcessesStart": llm_processes(),
                "levels": []}

    with sync_playwright() as pw:
        work = LOCAL / args.tag
        work.mkdir(parents=True, exist_ok=True)
        levels = []
        before_a = tree_snapshot(args.browser_a.name)
        before_b = tree_snapshot(args.browser_b.name)
        browser_a = pw.chromium.launch(executable_path=str(args.browser_a), args=flags,
                                       headless=False)
        # Slot B (receiver) stays on a persistent context: Opera Neon closes its
        # page under playwright's non-persistent launch (observed 2026-12-10).
        ctx_b = pw.chromium.launch_persistent_context(
            str(work / 'profile-B'), executable_path=str(args.browser_b), args=flags)
        time.sleep(2.0)
        after_a = tree_snapshot(args.browser_a.name)
        after_b = tree_snapshot(args.browser_b.name)
        new_a = new_processes(before_a, after_a)
        new_b = new_processes(before_b, after_b)
        root_a = next((p for p, i in new_a.items()
                       if i["ppid"] not in new_a), None)
        root_b = next((p for p, i in new_b.items()
                       if i["ppid"] not in new_b), None)
        roots_a = [root_a] if root_a else sorted(new_a)
        roots_b = [root_b] if root_b else sorted(new_b)
        ctx_a = browser_a.new_context()
        pages = {"A": ctx_a.new_page(), "B": ctx_b.new_page()}
        init_page(pages["A"], "A")
        init_page(pages["B"], "B")
        pages["A"].bring_to_front()
        print(f"[{args.tag}] launched: A roots {roots_a}, B roots {roots_b}", flush=True)

        def run_level(name, note, mutate=None):
            print(f"[{args.tag}] level {name}: {note}", flush=True)
            entry = {"level": name, "note": note, "attempts": []}
            try:
                ident = {"A": slot_identity(args.browser_a.name, roots_a),
                         "B": slot_identity(args.browser_b.name, roots_b)}
                entry["identityBefore"] = ident
                if mutate is not None:
                    mutate()
                ident_after = {"A": slot_identity(args.browser_a.name, roots_a),
                               "B": slot_identity(args.browser_b.name, roots_b)}
                entry["identityAfter"] = ident_after
                for k in range(args.attempts_per_level):
                    try:
                        r = probe(pages, "A", "B")
                    except Exception as error:
                        r = {"error": str(error)[:300]}
                    r["attempt"] = k + 1
                    entry["attempts"].append(r)
                    if "error" in r:
                        print(f"  {name} #{k + 1}: FAILED - {r['error']}", flush=True)
                        continue
                    print(f"  {name} #{k + 1}: rate {r['rate']:8.2f} MiB/s | "
                          f"first300 {r['first300Rate']:8.2f} | {r['attemptMs']:7.1f} ms",
                          flush=True)
            except Exception as error:
                entry["levelError"] = str(error)[:300]
                print(f"  {name}: LEVEL FAILED - {entry['levelError']}", flush=True)
            entry["rates"] = [a.get("rate") for a in entry["attempts"] if "rate" in a]
            levels.append(entry)
            evidence["levels"] = levels
            args.evidence.parent.mkdir(parents=True, exist_ok=True)
            args.evidence.write_text(json.dumps(evidence, indent=1), encoding="utf-8")

        # L0 baseline
        run_level("L0-baseline", "fresh launch, same pages, new PC per probe")
        # L1 page reload, both sides
        def mutate_reload():
            pages["A"].reload(); pages["B"].reload()
            init_page(pages["A"], "A"); init_page(pages["B"], "B")
            pages["A"].bring_to_front()
        run_level("L1-reload", "page.reload() both sides", mutate_reload)
        # L2a new tab, sender side only
        def mutate_new_tab_a():
            pages["A"].close()
            pages["A"] = ctx_a.new_page()
            init_page(pages["A"], "A")
            pages["A"].bring_to_front()
        run_level("L2a-new-tab-A", "sender: context.newPage() (new renderer, same context)", mutate_new_tab_a)
        # L2b new tab, receiver side only
        def mutate_new_tab_b():
            pages["B"].close()
            pages["B"] = ctx_b.new_page()
            init_page(pages["B"], "B")
        run_level("L2b-new-tab-B", "receiver: context.newPage() (new renderer, same context)", mutate_new_tab_b)
        # L2c cross-origin navigation on the sender: same context, fresh renderer
        def mutate_cross_origin_a():
            pages["A"].goto(page_url2)
            init_page(pages["A"], "A", url=page_url2)
            pages["A"].bring_to_front()
        run_level("L2c-cross-origin-A", "sender: same page navigated to a second origin (new renderer)", mutate_cross_origin_a)
        # L3 new browser context, sender side (same browser process)
        def mutate_new_context():
            pages["A"].close()
            ctx_a.close()
            nctx = browser_a.new_context()
            globals()["ctx_a"] = nctx
            pages["A"] = nctx.new_page()
            init_page(pages["A"], "A")
            pages["A"].bring_to_front()
        run_level("L3-new-context-A", "sender: browser.newContext() (same process)", mutate_new_context)
        def revive_page(side, ctx):
            for attempt in range(3):
                try:
                    try:
                        pages[side].close()
                    except Exception:
                        pass
                    pages[side] = ctx.new_page()
                    init_page(pages[side], side)
                    if side == "A":
                        pages["A"].bring_to_front()
                    return True
                except Exception:
                    time.sleep(1.5)
            return False

        # L4 new renderer: kill ONE A renderer, let Chromium revive the tab
        def mutate_kill_renderer():
            ident = slot_identity(args.browser_a.name, roots_a)
            if ident["renderers"]:
                try:
                    psutil.Process(ident["renderers"][0]).kill()
                except psutil.Error:
                    pass
            time.sleep(2.0)
            if not revive_page("A", ctx_a):
                raise RuntimeError("could not revive sender page after renderer kill")
        run_level("L4-new-renderer-A", "one sender renderer killed -> new renderer", mutate_kill_renderer)
        # L5a network service restart, sender side
        def wait_new_ns(slot, roots, old_ns):
            for _ in range(20):
                time.sleep(1.0)
                ident = slot_identity(args.__dict__[f"browser_{slot.lower()}"].name, roots)
                new_ns = ident["networkService"]
                if new_ns and new_ns != old_ns:
                    print(f"  new network service pid {new_ns} (was {old_ns})", flush=True)
                    return True
            return False

        def mutate_kill_ns_a():
            ident = slot_identity(args.browser_a.name, roots_a)
            old = ident["networkService"]
            if old:
                try:
                    psutil.Process(old).kill()
                except psutil.Error:
                    pass
            ok = wait_new_ns("A", roots_a, old)
            time.sleep(1.0)
            if not revive_page("A", ctx_a):
                raise RuntimeError("could not revive sender page after NS restart")
            if not ok:
                raise RuntimeError("network service pid did not change")
        run_level("L5a-ns-restart-A", "sender network service killed -> browser restarts it", mutate_kill_ns_a)
        # L5b network service restart, receiver side
        def mutate_kill_ns_b():
            ident = slot_identity(args.browser_b.name, roots_b)
            old = ident["networkService"]
            if old:
                try:
                    psutil.Process(old).kill()
                except psutil.Error:
                    pass
            ok = wait_new_ns("B", roots_b, old)
            time.sleep(1.0)
            if not revive_page("B", ctx_b):
                raise RuntimeError("could not revive receiver page after NS restart")
            if not ok:
                raise RuntimeError("network service pid did not change")
        run_level("L5b-ns-restart-B", "receiver network service killed -> browser restarts it", mutate_kill_ns_b)
        # L6 full restart of the sender browser (receiver session untouched)
        def mutate_restart_a():
            nonlocal ctx_a, browser_a
            try:
                pages["A"].close()
            except Exception:
                pass
            try:
                ctx_a.close()
            except Exception:
                pass
            try:
                browser_a.close()
            except Exception:
                pass
            time.sleep(2.0)
            before = tree_snapshot(args.browser_a.name)
            browser_a = pw.chromium.launch(executable_path=str(args.browser_a), args=flags,
                                           headless=False)
            time.sleep(2.0)
            after = tree_snapshot(args.browser_a.name)
            newp = new_processes(before, after)
            new_root = next((p for p, i in newp.items() if i["ppid"] not in newp), None)
            if new_root:
                roots_a.append(new_root)
            ctx_a = browser_a.new_context()
            pages["A"] = ctx_a.new_page()
            init_page(pages["A"], "A")
            pages["A"].bring_to_front()
        run_level("L6-restart-A", "full sender browser restart", mutate_restart_a)

        for b in (browser_a, ctx_b):
            try:
                b.close()
            except Exception:
                pass

    evidence["systemEnd"] = system_snapshot()
    evidence["llmProcessesEnd"] = llm_processes()
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=1), encoding="utf-8")
    server.shutdown()
    print(f"evidence written to {args.evidence}")


if __name__ == "__main__":
    main()
