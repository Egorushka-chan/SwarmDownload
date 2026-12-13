"""Compare six real DataChannel flows on one PC and with Chrome C on a second PC."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Interface, IPv4Address
import json
from pathlib import Path
from queue import Empty, Full, Queue
import secrets
import tempfile
from threading import Thread
import time


HERE = Path(__file__).resolve().parent
PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8">
<title>SwarmDownload · проверка WebRTC</title>
<h1>Проверка WebRTC в локальной сети</h1>
<p id="status" role="status">Подключение к стенду…</p>
<script src="/lan_peer.js" defer></script></html>""".encode()
SIZE = 8 * 1024**2
PRIVATE = tuple(IPv4Interface(net).network for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
FLAGS_TO_REMOVE = ["--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                   "--disable-backgrounding-occluded-windows"]


class Participant:
    def __init__(self, slot, own_address):
        self.slot = slot
        self.own_address = own_address
        self.token = secrets.token_urlsafe(24)
        self.hello = Queue(1)
        self.tasks = Queue(1)
        self.replies = Queue(1)
        self.address = None

    def command(self, action, **args):
        task_id = secrets.token_hex(8)
        self.tasks.put_nowait(dict(id=task_id, action=action, args=args))
        try:
            reply = self.replies.get(timeout=44 if action == "transfer" else 18)
        except Empty:
            raise RuntimeError(f"{self.slot}: {action} timed out") from None
        if reply.get("id") != task_id:
            raise RuntimeError(f"{self.slot}: unexpected response for {action}")
        if "error" in reply:
            raise RuntimeError(f"{self.slot}: {action}: {reply['error']}")
        return reply["result"]


def handler_for(interface, participants, javascript):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(8)

        def log_message(self, *_):
            pass

        def respond(self, status, body=b"", content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with suppress(ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                self.wfile.write(body)

        def allowed_host(self):
            return (self.headers.get("Host") == f"{interface.ip}:{self.server.server_port}"
                    and IPv4Address(self.client_address[0]) in interface.network)

        def do_GET(self):
            if not self.allowed_host():
                self.respond(403)
            elif self.path == "/":
                self.respond(200, PAGE, "text/html; charset=utf-8")
            elif self.path == "/lan_peer.js":
                self.respond(200, javascript, "text/javascript; charset=utf-8")
            else:
                self.respond(404)

        def do_POST(self):
            if self.path != "/session" or not self.allowed_host():
                self.respond(404)
                return
            origin = f"http://{interface.ip}:{self.server.server_port}"
            auth = self.headers.get("Authorization", "")
            peer = next((p for p in participants if secrets.compare_digest(auth, "Bearer " + p.token)), None)
            address = self.client_address[0]
            if (self.headers.get("Origin") != origin or not peer
                    or (address == str(interface.ip)) != peer.own_address
                    or peer.address not in (None, address)):
                self.respond(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 64 * 1024:
                    self.respond(413)
                    return
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError()
                if "hello" in data:
                    if peer.address is not None or not isinstance(data["hello"], dict):
                        self.respond(409)
                        return
                    peer.address = address
                    peer.hello.put_nowait(data["hello"])
                    result = {"slot": peer.slot}
                elif peer.address is None:
                    self.respond(403)
                    return
                else:
                    if data.get("reply") is not None:
                        if not isinstance(data["reply"], dict):
                            raise ValueError()
                        peer.replies.put_nowait(data["reply"])
                    result = None if data.get("finished") else peer.tasks.get(timeout=5)
            except Empty:
                result = None
            except (ValueError, TypeError):
                self.respond(400)
                return
            except Full:
                self.respond(409)
                return
            self.respond(200, json.dumps(result).encode())

    return Handler


def direct_pair(before, after):
    if before["id"] != after["id"]:
        raise RuntimeError("Selected ICE pair changed during transfer")
    if any(c["type"] not in ("host", "prflx") or c["protocol"] != "udp"
           for c in (after["local"], after["remote"])):
        raise RuntimeError("Selected ICE pair is not direct UDP")


def lan_sdp(sdp, address):
    # Chromium can mask host IPs in SDP and stats. Limit the exchanged host
    # candidates to the TCP source address that reached this LAN listener.
    output = []
    ports = set()
    for line in sdp.splitlines():
        if line.startswith("a=candidate:"):
            fields = line.split()
            if (len(fields) < 8 or fields[2].lower() != "udp" or fields[6:8] != ["typ", "host"]
                    or fields[4] != address and not fields[4].lower().endswith(".local")):
                continue
            port = int(fields[5])
            fields[4] = address
            line = " ".join(fields)
            ports.add(port)
        output.append(line)
    if not ports:
        raise RuntimeError("No direct UDP candidates on the selected LAN interface")
    return "\r\n".join(output) + "\r\n", ports


def verify_route(peer, remote, pair, opposite, advertised):
    for side, other, source, target in (("local", "remote", peer, remote), ("remote", "local", remote, peer)):
        endpoint = pair[side]
        address = endpoint["address"]
        # A browser can label its own endpoint prflx after a STUN binding
        # response. Both opposite ends must select the signaled host address.
        allowed_types = ("host", "prflx") if side == "local" else ("host",)
        if (endpoint["type"] not in allowed_types or endpoint["port"] != opposite[other]["port"]
                or endpoint["protocol"] != "udp"
                or endpoint["port"] not in advertised[source.slot, target.slot]
                or (address and not address.lower().endswith(".local") and address != source.address)):
            raise RuntimeError(f"{peer.slot}/{remote.slot}: ICE {side} type={endpoint['type']} "
                               f"matching_port={endpoint['port'] == opposite[other]['port']} "
                               f"advertised_port={endpoint['port'] in advertised[source.slot, target.slot]} "
                               f"matching_ip={address == source.address if address else 'hidden'}")


def parallel(pool, peers, action, **args):
    jobs = [pool.submit(peer.command, action, **args) for peer in peers]
    return {peer.slot: job.result() for peer, job in zip(peers, jobs)}


def trial(pool, active, phase, split):
    parallel(pool, active, "reset", size=SIZE, phase=phase)
    advertised = {}
    def scoped(desc, sender, receiver):
        sdp, ports = lan_sdp(desc, sender.address)
        advertised[sender.slot, receiver.slot] = ports
        return sdp

    for i, offerer in enumerate(active):
        for answerer in active[i + 1:]:
            offer = scoped(offerer.command("offer", remote=answerer.slot, phase=phase), offerer, answerer)
            answer = scoped(answerer.command("answer", remote=offerer.slot, phase=phase, sdp=offer), answerer, offerer)
            offerer.command("complete", remote=answerer.slot, sdp=answer)
    ready = parallel(pool, active, "ready")
    for peer in active:
        for remote in (p for p in active if p is not peer):
            verify_route(peer, remote, ready[peer.slot][remote.slot], ready[remote.slot][peer.slot], advertised)
    started = time.monotonic()
    result = parallel(pool, active, "transfer")
    elapsed = time.monotonic() - started
    flows = []
    for receiver in active:
        received = result[receiver.slot]["peers"]
        if set(received) != {p.slot for p in active if p is not receiver}:
            raise RuntimeError(f"{receiver.slot}: missing or unexpected DataChannel")
        for sender in (p for p in active if p is not receiver):
            row = received[sender.slot]
            if row["bytes"] != SIZE or row["receiveMs"] <= 0 or not row["gapsMs"]:
                raise RuntimeError(f"{sender.slot}->{receiver.slot}: incomplete receiver evidence")
            before, after = row["before"], row["after"]
            direct_pair(before, after)
            if after["bytesReceived"] - before["bytesReceived"] < SIZE:
                raise RuntimeError(f"{sender.slot}->{receiver.slot}: selected ICE pair did not account for the payload")
            cross = sender.address != receiver.address
            opposite = result[sender.slot]["peers"][receiver.slot]["after"]
            verify_route(receiver, sender, after, opposite, advertised)
            flows.append(dict(sender=sender.slot, receiver=receiver.slot, deliveredBytes=row["bytes"],
                              receiveMs=row["receiveMs"], goodputMiBs=round(SIZE / 1024**2 * 1000 / row["receiveMs"], 3),
                              maxGapMs=round(max(row["gapsMs"]), 3),
                              gapsAtLeast400Ms=sum(g >= 400 for g in row["gapsMs"]),
                              selectedBefore=before, selectedAfter=after,
                              crossHost=cross, senderLanAddress=sender.address, receiverLanAddress=receiver.address,
                              lanEndpointsVerified=True, gapsMs=row["gapsMs"]))
    if sum(f["crossHost"] for f in flows) != (4 if split else 0):
        raise RuntimeError("Unexpected host placement")
    rates = " ".join(f"{f['sender']}{f['receiver']}={f['goodputMiBs']:.2f}" for f in flows)
    print(f"{phase} {'split' if split else 'local'}: {elapsed:.2f}s; {rates} MiB/s; "
          f"max gap {max(f['maxGapMs'] for f in flows):.0f}ms; all bytes verified", flush=True)
    return dict(phase=phase, split=split, elapsedSeconds=elapsed, flows=flows,
                visibility={slot: [item["visibility"], item["visibilityEnd"]] for slot, item in result.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interface", required=True, type=IPv4Interface, help="physical LAN address and prefix")
    parser.add_argument("--mode", choices=("rehearse", "lan"), required=True)
    parser.add_argument("--port", type=int, default=55237)
    parser.add_argument("--edge", type=Path, default=Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"))
    parser.add_argument("--chrome", type=Path, default=Path("C:/Program Files/Google/Chrome/Application/chrome.exe"))
    args = parser.parse_args()
    interface = args.interface
    if not any(interface.network.subnet_of(net) for net in PRIVATE) or interface.network.prefixlen < 16:
        parser.error("--interface must be in an RFC 1918 subnet of /16 or smaller")
    if interface.ip in (interface.network.network_address, interface.network.broadcast_address):
        parser.error("--interface must identify a usable host address")
    if not all(p.is_file() for p in (args.edge, args.chrome)):
        parser.error("supply existing Edge and Chrome executables")
    from playwright.sync_api import sync_playwright

    is_lan = args.mode == "lan"
    participants = [Participant(slot, not (is_lan and slot == "R")) for slot in "ABCR"]
    a, b, c, r = participants
    local_dir = HERE / ".local"
    local_dir.mkdir(exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=args.mode + "-", dir=local_dir))
    output = run_dir / "results.json"
    report = dict(mode=args.mode, sizePerDirection=SIZE, frameBytes=65536, highWaterBytes=1048576,
                  runs=[], complete=False)
    javascript = (HERE / "lan_peer.js").read_bytes()
    with ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer((str(interface.ip), args.port),
                                                         handler_for(interface, participants, javascript)))
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        origin = f"http://{interface.ip}:{server.server_port}"
        print(f"Evidence: {output}", flush=True)
        if is_lan:
            print(f"Open in Chrome on PC 2 within 12 minutes: {origin}/#{r.token}", flush=True)
            try:
                remote_hello = r.hello.get(timeout=720)
            except Empty:
                raise SystemExit("Invitation expired before PC 2 connected.") from None
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=3))
        playwright = stack.enter_context(sync_playwright())
        browsers = [a, b, c] if is_lan else participants
        with tempfile.TemporaryDirectory(prefix="profiles-", dir=run_dir, ignore_cleanup_errors=True) as profiles:
            with ExitStack() as windows:
                # The two C profiles are never active together during a phase.
                for peer in browsers:
                    context = playwright.chromium.launch_persistent_context(
                        str(Path(profiles) / peer.slot), executable_path=str(args.edge if peer is a else args.chrome),
                        headless=False, ignore_default_args=FLAGS_TO_REMOVE)
                    windows.callback(context.close)
                    page = context.pages[0]
                    page.goto(f"{origin}/#{peer.token}")
                    peer.browser = peer.hello.get(timeout=12)
                    cdp = context.new_cdp_session(page)
                    peer.browser["product"] = cdp.send("Browser.getVersion")["product"]
                    cdp.detach()
                if is_lan:
                    r.browser = remote_hello
                    chrome_major = c.browser["product"].split("/", 1)[-1].split(".", 1)[0]
                    user_agent = r.browser.get("userAgent", "")
                    if "Chrome/" + chrome_major + "." not in user_agent or any(
                            suffix in user_agent for suffix in ("Edg/", "OPR/", "Mobile")):
                        raise RuntimeError(f"Open the invitation in desktop Chrome {chrome_major} on PC 2")
                report["browsers"] = {p.slot: p.browser for p in participants}
                print("All tabs connected. Do not minimize the test windows.", flush=True)
                order = (False, True, True, False, False, True) if is_lan else (False, True, True, False)
                for phase, use_r in enumerate(order, 1):
                    active = (a, b, r if use_r else c)
                    row = trial(pool, active, phase, is_lan and use_r)
                    report["runs"].append(row | {"thirdSlot": active[-1].slot})
                    parallel(pool, active, "reset", size=SIZE, phase=phase)
                    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                for peer in participants:
                    peer.command("finish")
                report["complete"] = True
                report["allSplitRoutesVerified"] = is_lan and all(
                    f["lanEndpointsVerified"] for run in report["runs"] for f in run["flows"] if f["crossHost"])
                output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
