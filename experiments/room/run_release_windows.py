"""Verify release scenarios through the Compose app, using desktop browser profiles."""

import argparse
import hashlib
import hmac
import json
import platform
import secrets
import subprocess
import tempfile
import threading
import time
import traceback
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from run_admission_windows import create_room, join_room
from run_ranges_windows import MIB, ROOT, archive, choose_file, file_digest, open_profiles, origin_server


ORIGIN = "https://localhost:50800"
ROLES = "ABC"


def docker(args, *command):
    return subprocess.run(
        ["docker", "compose", "-p", args.project, *command], cwd=args.compose_dir, check=True,
        capture_output=True, encoding="utf-8", errors="replace"
    ).stdout


def signed_target(key):
    path = "/" + secrets.token_urlsafe(24)
    expiry = str(int(time.time()) + 600)
    signature = hmac.new(key, f"{path}:{expiry}".encode(), hashlib.sha256).hexdigest()
    return f"{path}?X-Swarm-Expires={expiry}&X-Swarm-Signature={signature}"


def track_credentials(page, private):
    def frames(socket):
        private.extend(parse_qs(urlsplit(socket.url).query).get("id", []))

        def packet(payload):
            if not isinstance(payload, str):
                return
            for frame in payload.split("\x1e"):
                if not frame:
                    continue
                message = json.loads(frame)
                result = message.get("result")
                if isinstance(result, dict) and "resumeProof" in result:
                    private.append(result["resumeProof"])
                    private.extend(ice["credential"] for ice in result["ice"]["iceServers"])

        socket.on("framereceived", packet)

    page.on("websocket", frames)


def copy_diagnostics(page):
    page.bring_to_front()
    page.get_by_role("button", name="Скопировать диагностику").click()
    expect(page.get_by_text("Диагностика скопирована.")).to_be_visible()
    report = page.evaluate("navigator.clipboard.readText()")
    title, *lines = report.splitlines()
    assert title == "SwarmDownload 1.0.0" and len(lines) == 5
    fields = dict(line.split("=", 1) for line in lines)
    assert fields["Connection"] == "connected"
    return report, fields


def verify_preview(page, size):
    start = page.get_by_role("button", name="Начать загрузку")
    expect(start).to_be_disabled()
    page.get_by_role("button", name="Проверить место").click()
    estimate = page.get_by_test_id("space-estimate")
    expect(estimate).to_have_attribute("data-file-bytes", str(size))
    expect(estimate.get_by_text("OPFS в профиле браузера", exact=False)).to_be_visible()
    expect(estimate.get_by_text("По квоте браузера доступно", exact=False)).to_be_visible()
    expect(estimate.get_by_text("Проверьте свободное место на этом диске", exact=False)).to_be_visible()
    expect(start).to_be_enabled()
    return start


def choose_output(page, args, profiles, slot, path):
    try:
        choose_file(page, args.browser, profiles / f"profile-{slot}", path)
    except AssertionError:
        status = page.locator(".picked-file").count()
        alerts = page.get_by_role("alert").all_text_contents()
        # Report browser error kinds only. A path or URL in an alert must stay local.
        print(f"Save picker {slot}: selected={bool(status)}, alerts={len(alerts)}, "
              f"securityError={any('SecurityError' in alert or 'secure' in alert for alert in alerts)}", flush=True)
        raise


def journal(args, private, source_rows, probe_rows):
    logs = {}
    configs = {}
    for service in ("web", "postgres", "coturn"):
        container = docker(args, "ps", "-q", service).strip()
        logs[service] = subprocess.run(["docker", "logs", container], check=True, capture_output=True,
                                       encoding="utf-8", errors="replace")
        config = subprocess.run(
            ["docker", "inspect", "--format", "{{json .HostConfig.LogConfig}}", container],
            check=True, capture_output=True, text=True
        ).stdout
        configs[service] = json.loads(config)
        assert configs[service] == {"Type": "json-file", "Config": {"max-file": "3", "max-size": "10m"}}
    inputs = {name: output.stdout + output.stderr for name, output in logs.items()}
    inputs["source"] = json.dumps([*source_rows, *probe_rows])
    assert all(value.strip() for value in inputs.values())
    counts = {name: sum(value.count(secret) for secret in set(private) if secret)
              for name, value in inputs.items()}
    assert counts == dict.fromkeys(inputs, 0), f"Private canary match counts: {counts}"
    events = [json.loads(line)["State"] for line in logs["web"].stdout.splitlines() if line.strip()]
    assert {event["Event"] for event in events} <= {
        "ServerStarted", "RoomCreated", "ParticipantJoined", "DownloadStarted", "DownloadCompleted",
        "ParticipantDisconnected", "RangeReassigned", "RangeContinued", "DownloadFailed"
    }
    return events, counts, configs


def run(args, work, profiles):
    settings = dict(line.split("=", 1) for line in (args.compose_dir / ".env").read_text(
        encoding="utf-8-sig").splitlines() if line and not line.startswith("#") and "=" in line)
    private = [settings[key] for key in ("ROOM_OWNER_KEY", "POSTGRES_PASSWORD", "TLS_PASSWORD", "TURN_SECRET")]
    signing_key = secrets.token_bytes(32)
    urls = {slot: signed_target(signing_key) for slot in (*ROLES, "failure")}
    tokens = {target: slot for slot, target in urls.items()}
    rows, probes, responses = [], [], []
    fixture = work / "fixture.zip"
    archive(fixture, 128)
    size, expected = fixture.stat().st_size, file_digest(fixture)
    limits = {"A": 3 * MIB, "B": 2 * MIB, "C": 4 * MIB, "failure": 12 * MIB}
    with ExitStack() as stack:
        source = stack.enter_context(origin_server(fixture, ORIGIN, tokens, limits, None, rows, probes=probes))
        thread = threading.Thread(target=source.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(source.shutdown)
        suite = stack.enter_context(sync_playwright())
        pages, versions = open_profiles(stack, suite, profiles, dict.fromkeys(ROLES, args.browser),
                                        source.server_port, responses, ignore_https_errors=True)
        for page in pages.values():
            page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=ORIGIN)
            track_credentials(page, private)
        personal_urls = {slot: f"http://127.0.0.1:{source.server_port}{target}" for slot, target in urls.items()}
        for slot, target in urls.items():
            parts = urlsplit(personal_urls[slot])
            private.extend([personal_urls[slot], target, parts.path[1:], parts.query,
                            "X-Swarm-Signature", parse_qs(parts.query)["X-Swarm-Signature"][0]])
        query_canary = secrets.token_hex(24)
        private.append(query_canary)
        assert pages["A"].request.get(f"{ORIGIN}/health/ready").text() == "Healthy"
        print("Compose ready; exercising desktop room", flush=True)
        invitation, _ = create_room(pages["A"], f"{ORIGIN}/?probe={query_canary}", settings["ROOM_OWNER_KEY"], expected)
        private.extend([invitation, urlsplit(invitation).fragment, urlsplit(invitation).fragment.split("=", 1)[1]])

        files = {}
        for slot, page in pages.items():
            if slot != "A":
                if slot == "B":
                    pages["A"].wait_for_function("document.querySelector('[data-testid=http-assignment]')")
                join_room(page, pages["A"], invitation, slot)
            dest = work / slot
            dest.mkdir()
            files[slot] = dest / "swarm-download.bin"
            choose_output(page, args, profiles, slot, files[slot])
            page.locator("[name=source]").fill(personal_urls[slot])
            start = verify_preview(page, size)
            if slot == "A":
                page.locator("[name=source]").fill(personal_urls["B"])
                expect(page.get_by_test_id("space-estimate")).to_have_count(0)
                page.locator("[name=source]").fill(personal_urls["A"])
                start = verify_preview(page, size)
            start.click()

        deadline = time.monotonic() + 40
        while not (any(row["browser"] == "C" and not row["control"] for row in rows) and
                   any(row["browser"] == "B" and not row["control"] and row["finished"] is None
                       and row["sent"] < row["end"] - row["start"] + 1 for row in rows)):
            assert time.monotonic() < deadline, "B lacks an active range while C is downloading"
            pages["A"].wait_for_timeout(40)
        _, before_exit = copy_diagnostics(pages["B"])
        assert before_exit["Stage"] == "downloading" and before_exit["Error"] == "none"
        pages["B"].context.close()
        print("B disconnected mid-range; waiting for A and C to save", flush=True)

        for slot in "AC":
            page = pages[slot]
            expect(page.get_by_role("heading", name="Verified")).to_be_visible(timeout=180_000)
            expect(page.get_by_test_id("file-digest")).to_have_text(expected)
            assert file_digest(files[slot]) == expected
        pages["C"].locator(".downloadDetails summary").click()
        expect(pages["C"].get_by_test_id("peer-receipt").first).to_be_visible()

        invitation, _ = create_room(pages["C"], ORIGIN, settings["ROOM_OWNER_KEY"], "0" * 64)
        private.extend([invitation, urlsplit(invitation).fragment, urlsplit(invitation).fragment.split("=", 1)[1]])
        failed_dir = work / "failure"
        failed_dir.mkdir()
        failed = failed_dir / "swarm-download.bin"
        choose_output(pages["C"], args, profiles, "C", failed)
        pages["C"].locator("[name=source]").fill(personal_urls["failure"])
        verify_preview(pages["C"], size).click()
        expect(pages["C"].get_by_role("alert")).to_contain_text("расходится с ожидаемым", timeout=140_000)
        report, failure = copy_diagnostics(pages["C"])
        assert failure["Stage"] == "saving" and failure["Error"] == "SAVE_FAILED"
        assert failed.stat().st_size == 0
        assert not any(value in report for value in private if value)
        assert probes and all(probe["contentRange"] == f"bytes 0-0/{size}" for probe in probes)
        print("Clipboard and failed export verified; checking four log sources", flush=True)

        events, counts, configs = journal(args, private, rows, probes)
        room_events = [event for event in events if event.get("DiagnosticRoomId") == before_exit["DiagnosticRoomId"]]
        disconnected = next(event for event in room_events if event["Event"] == "ParticipantDisconnected"
                            and event["DiagnosticParticipantId"] == before_exit["DiagnosticParticipantId"])
        reassigned = next(event for event in room_events if event["Event"] == "RangeReassigned"
                          and event["PreviousLeaseId"] == disconnected["PreviousLeaseId"])
        continued = next(event for event in room_events if event["Event"] == "RangeContinued"
                         and event["LeaseId"] == reassigned["LeaseId"])
        completed = [event for event in room_events if event["Event"] == "DownloadCompleted"]
        failed_event = next(event for event in events if event["Event"] == "DownloadFailed"
                            and event["DiagnosticRoomId"] == failure["DiagnosticRoomId"])
        for key in ("DiagnosticRoomId", "DiagnosticParticipantId"):
            assert failed_event[key] == failure[key]
        assert failed_event["Code"] == failure["Error"] and failed_event["Stage"] == failure["Stage"]
        assert len(completed) == 2 and len(room_events) < size // (4 * MIB)
        return dict(os=platform.platform(), browsers=versions, postgresReady=True, rotation=configs,
                    localTlsValidation="temporary test profiles accept development certificate",
                    profileAndExportOnDifferentVolumes=profiles.drive != work.drive,
                    limitBytesPerSecond=limits, fixtureBytes=size, expectedSha256=expected,
                    savedSha256=dict.fromkeys("AC", expected), checkedLogMatches=counts, probeResponses=probes,
                    roomEventCount=len(room_events), disconnectChain=[disconnected, reassigned, continued, *completed],
                    clipboard=report, matchingFailure=failed_event, failedFileBytes=failed.stat().st_size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-dir", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--profiles-dir", type=Path, help="Existing directory for isolated browser profiles")
    args = parser.parse_args()
    local = ROOT / "experiments" / "room" / ".local"
    local.mkdir(exist_ok=True)
    try:
        with ExitStack() as stack:
            work = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=local, prefix="swarm-release-",
                                                                        ignore_cleanup_errors=True)))
            profiles = Path(stack.enter_context(tempfile.TemporaryDirectory(
                dir=args.profiles_dir, prefix="swarm-profiles-", ignore_cleanup_errors=True))) if args.profiles_dir else work
            result = run(args, work, profiles)
    except Exception as error:
        # Playwright exceptions can include a typed URL or a value from a form.
        location = next(frame for frame in reversed(traceback.extract_tb(error.__traceback__))
                        if Path(frame.filename) == Path(__file__))
        raise SystemExit(f"Release scenario stopped at {location.name}:{location.lineno} ({type(error).__name__})") from None
    args.evidence.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
