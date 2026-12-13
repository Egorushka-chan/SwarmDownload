"""Run Stage 3 through the published client and two desktop browser profiles."""

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import psutil
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "storage"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage.run_windows import select_output

ROOT = Path(__file__).resolve().parents[2]
BLOCK = 4 * 1024**2
SIZE = 3 * BLOCK
EXPECTED = "3bc869c2e9c7e3e9058ecac297e9a593e3374c87181cccef8be1ee844c527170"
RANGE = re.compile(r"bytes=(\d+)-(\d+)$")


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def fixture(source, origin, tokens, requests):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            role = tokens.get(self.path)
            match = RANGE.fullmatch(self.headers.get("Range", ""))
            if not role or not match:
                self.send_error(404)
                return

            start, end = map(int, match.groups())
            if not 0 <= start <= end < SIZE:
                self.send_error(416)
                return

            content_range = f"bytes {start}-{end}/{SIZE}"
            if (start, end) != (0, 0):
                requests.append({"browser": role, "start": start, "end": end,
                                 "status": 206, "contentRange": content_range})
            self.send_response(206)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Expose-Headers", "Content-Range")
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", content_range)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            with source.open("rb") as file:
                file.seek(start)
                left = end - start + 1
                while left:
                    chunk = file.read(min(left, 64 * 1024))
                    self.wfile.write(chunk)
                    left -= len(chunk)

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def find_browser(executable, profile):
    for proc in psutil.process_iter(["cmdline", "name"]):
        args = proc.info["cmdline"] or []
        if ((proc.info["name"] or "").lower() == executable.name.lower()
                and f"--user-data-dir={profile}" in args
                and not any(arg.startswith("--type=") for arg in args)):
            return proc.pid
    raise RuntimeError("Browser profile process could not be found")


def check_ready(origin, server):
    for _ in range(120):
        if server.poll() is not None:
            raise RuntimeError("Application process stopped during startup")
        try:
            with urlopen(origin + "/health/ready", timeout=1) as response:
                if response.read() == b"Healthy":
                    return
        except OSError:
            time.sleep(.25)
    raise RuntimeError("PostgreSQL readiness check did not succeed")


def selected_route(locator):
    return {name: locator.get_attribute(f"data-{attribute}") for name, attribute in [
        ("localCandidateType", "local-candidate"), ("remoteCandidateType", "remote-candidate"),
        ("protocol", "protocol"), ("relayProtocol", "relay-protocol")
    ]}


def verify_route(route, mode):
    candidates = (route["localCandidateType"], route["remoteCandidateType"])
    assert all(candidates), "Selected ICE candidate types unavailable"
    if mode == "relay":
        assert candidates == ("relay", "relay"), "Relay candidate pair was not selected"
    else:
        assert "relay" not in candidates, "Direct candidate pair was not selected"


def trial(args, work):
    settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    origin = f"http://127.0.0.1:{args.port}"
    source = work / "fixture.bin"
    source.write_bytes(hashlib.shake_256(b"SwarmDownload stage 3 fixture v1").digest(SIZE))
    assert file_digest(source) == EXPECTED
    env = os.environ | {
        "ConnectionStrings__Postgres":
            f"Host=127.0.0.1;Port={args.postgres_port};Database=swarmdownload;Username=swarmdownload;Timeout=5",
        "PGPASSWORD": settings["postgres"], "Rooms__OwnerKey": settings["owner"],
        "Turn__Secret": settings["turn"], "Turn__Urls": args.turn_url,
        "Turn__RelayOnly": str(args.mode == "relay").lower(), "ASPNETCORE_ENVIRONMENT": "Production"
    }
    dll = ROOT / "src/SwarmDownload.Server/bin/Debug/net10.0/SwarmDownload.Server.dll"
    web = ROOT / "src/client/dist"
    files = {slot: work / slot / "swarm-download.bin" for slot in ("A", "B")}
    for file in files.values():
        file.parent.mkdir()
    requests = []
    tokens = {"/" + secrets.token_urlsafe(24): slot for slot in files}
    stage = "server startup"
    pages = {}
    with ExitStack() as stack:
        log_path = work / "app.log"
        app_log = stack.enter_context(log_path.open("wb"))
        app = subprocess.Popen(
            ["dotnet", str(dll), "--urls", origin, "--webroot", str(web)], cwd=ROOT, env=env,
            stdout=app_log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        stack.callback(app.wait)
        stack.callback(app.terminate)
        check_ready(origin, app)
        http = stack.enter_context(fixture(source, origin, tokens, requests))
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(http.shutdown)
        suite = stack.enter_context(sync_playwright())
        versions = {}
        try:
            for slot, executable in (("A", args.browser_a), ("B", args.browser_b)):
                stage = f"launch browser {slot}"
                profile = work / f"profile-{slot}"
                context = suite.chromium.launch_persistent_context(
                    str(profile), executable_path=str(executable), headless=False,
                    args=["--no-first-run", "--disable-features=msEdgeFirstRunExperience"])
                stack.callback(context.close)
                page = context.new_page()
                pages[slot] = page
                cdp = context.new_cdp_session(page)
                versions[slot] = {"browser": executable.stem, "product": cdp.send("Browser.getVersion")["product"]}
                cdp.detach()

            a, b = pages["A"], pages["B"]
            stage = "create room with owner key"
            a.goto(origin)
            a.get_by_role('button', name='Своя ссылка').first.click()
            a.locator("[name=name]").fill("Владелец A")
            a.locator("[name=reference]").fill(EXPECTED)
            a.locator("[name=key]").fill(secrets.token_hex(24))
            a.get_by_role("button", name="Создать комнату").click()
            expect(a.get_by_role("alert")).to_have_text("Неверный ключ владельца.")
            a.locator("[name=key]").fill(settings["owner"])
            a.get_by_role("button", name="Создать комнату").click()
            invite = a.get_by_role("textbox", name="Ссылка-приглашение")
            expect(invite).to_be_visible(timeout=20_000)
            stage = "join by invitation and check participants"
            b.goto(invite.input_value())
            b.locator("[name=name]").fill("Участник B")
            b.get_by_role("button", name="Войти в комнату").click()
            expect(b.get_by_role("region", name="Участники комнаты").locator(".peer").get_by_text("Владелец A")).to_be_visible()
            expect(a.get_by_role("region", name="Участники комнаты").locator(".peer").get_by_text("Участник B")).to_be_visible()

            for token, slot in tokens.items():
                stage = f"choose output in real save dialog {slot}"
                page = pages[slot]
                page.bring_to_front()
                page.locator("[name=source]").fill(f"http://127.0.0.1:{http.server_port}{token}")
                profile = work / f"profile-{slot}"
                browser = args.browser_a if slot == "A" else args.browser_b
                pid = find_browser(browser, profile)
                page.get_by_role("button", name="Выбрать файл…").click(no_wait_after=True)
                select_output(pid, files[slot])
                expect(page.locator(".picked-file")).to_have_text(files[slot].name)

            stage = "source validation and file transfer"
            for page in (a, b):
                page.get_by_role("button", name="Проверить место").click()
                page.get_by_role("button", name="Начать загрузку").click(timeout=20_000)
            for page in (a, b):
                expect(page.get_by_role("heading", name="Verified")).to_be_visible(timeout=60_000)
                expect(page.get_by_test_id("file-digest")).to_have_text(EXPECTED)
                expect(page.get_by_role("status")).to_have_text("Файл сохранён")
            stage = "route and receiver evidence"
            receipt = b.get_by_test_id("peer-receipt")
            expect(receipt).to_have_count(1)
            index = int(receipt.get_attribute("data-block"))
            start = int(receipt.get_attribute("data-start"))
            end = int(receipt.get_attribute("data-end"))
            digest = receipt.get_attribute("data-sha256")
            for page in pages.values():
                expect(page.get_by_test_id("peer-route")).to_have_text("TURN" if args.mode == "relay" else "Напрямую")
            routes = {slot: selected_route(page.get_by_test_id("peer-route")) for slot, page in pages.items()}
            on_receipt = selected_route(receipt)
            for route in [*routes.values(), on_receipt]:
                verify_route(route, args.mode)
            assert index in (1, 2) and start == index * BLOCK and end == start + BLOCK - 1
            with source.open("rb") as file:
                file.seek(start)
                assert hashlib.sha256(file.read(BLOCK)).hexdigest() == digest
        except Exception as error:
            print(f"Trial stopped at {stage}.", file=sys.stderr)
            for slot, page in pages.items():
                with suppress(Exception):
                    print(f"Browser {slot}: {page.get_by_role('alert').all_text_contents()}", file=sys.stderr)
            if stage.startswith("launch browser"):
                print(error, file=sys.stderr)
            app_output = log_path.read_text(encoding="utf-8", errors="replace")
            for private in [*settings.values(), *tokens]:
                app_output = app_output.replace(private, "[redacted]")
            print("\n".join(app_output.splitlines()[-28:]), file=sys.stderr)
            # Automation exceptions can include a typed URL or a secret. Keep them out of the report.
            raise RuntimeError(f"{stage}: {type(error).__name__}") from None

    actual = {slot: file_digest(file) for slot, file in files.items()}
    assert actual == {"A": EXPECTED, "B": EXPECTED}
    assert all(file.stat().st_size == SIZE for file in files.values())
    observed = {slot: [item["start"] for item in requests if item["browser"] == slot] for slot in files}
    control = (3 - index) * BLOCK
    assert observed == {"A": [0, control, start], "B": [0, control]}, observed
    return {
        "mode": args.mode, "os": platform.platform(), "browsers": versions,
        "postgresReady": True, "ownerKeyRejected": True, "joinedByInvitation": True,
        "visibleToEachOther": True, "size": SIZE, "blockSize": BLOCK,
        "expectedSha256": EXPECTED, "savedSha256": actual, "http": requests,
        "selectedRoutes": routes, "browserBReceipt": {
            "index": index, "start": start, "end": end, "sha256": digest,
            "source": "P2P", "committedInOpfs": True, "selectedRoute": on_receipt
        },
        "browserBRequestedTransferredRange": False
    }


def main():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification checks.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["direct", "relay"])
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--browser-a", type=Path, required=True)
    parser.add_argument("--browser-b", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--port", type=int, default=55100)
    parser.add_argument("--postgres-port", type=int, default=55432)
    parser.add_argument("--turn-url", default="turn:127.0.0.1:53478?transport=tcp")
    args = parser.parse_args()
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    local = Path(__file__).resolve().parent / ".local"
    local.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local, prefix=f"{args.mode}-", ignore_cleanup_errors=True) as work:
        result = trial(args, Path(work))
    with args.evidence.open("x", encoding="utf-8") as file:
        file.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(f"{args.mode}: both saved SHA-256 values match, B received the assigned block from A by DataChannel")


if __name__ == "__main__":
    main()
