"""Run one Windows browser storage trial in a fresh profile (Python 3.11+)."""
import argparse
import csv
import ctypes
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

import psutil
from playwright.sync_api import sync_playwright

from fixture import generate
from serve import EXPECTED

BASE = Path(__file__).resolve().parent


def select_output(browser_pid, path):
    # Address only the file-name Edit and OK button of this browser's save dialog.
    ui = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    ui.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    ui.SendMessageW.restype = wintypes.LPARAM
    ui.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
    ui.GetDlgItem.restype = wintypes.HWND
    for attempt in range(150):
        dialogs = []
        allowed = {browser_pid, *(p.pid for p in psutil.Process(browser_pid).children(recursive=True))}

        @callback
        def visit(hwnd, unused):
            owner = wintypes.DWORD()
            ui.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            name = ctypes.create_unicode_buffer(256)
            ui.GetClassNameW(hwnd, name, 256)
            if owner.value in allowed and name.value == "#32770":
                dialogs.append(hwnd)
            return True

        ui.EnumWindows(visit, 0)
        for dialog in dialogs:
            edits = []

            @callback
            def visit_child(hwnd, unused):
                name = ctypes.create_unicode_buffer(256)
                ui.GetClassNameW(hwnd, name, 256)
                if name.value == "Edit" and ui.IsWindowVisible(hwnd):
                    edits.append(hwnd)
                return True

            ui.EnumChildWindows(dialog, visit_child, 0)
            for edit in edits:
                length = ui.SendMessageW(edit, 14, 0, 0)
                if not 0 < length < 1024:
                    continue
                old = ctypes.create_unicode_buffer(length + 1)
                ui.SendMessageW(edit, 13, len(old), ctypes.addressof(old))
                if not old.value.startswith(path.stem):
                    continue
                value = ctypes.create_unicode_buffer(str(path))
                ui.SendMessageW(edit, 12, 0, ctypes.addressof(value))
                ui.PostMessageW(ui.GetDlgItem(dialog, 1), 0x00F5, 0, 0)
                return
        time.sleep(0.1)
    raise RuntimeError("Save dialog with expected suggested name not found")


def allow_resume(browser_pid):
    from pywinauto import Desktop

    for _ in range(60):
        windows = Desktop(backend="uia").windows()
        for window in windows:
            if window.process_id() != browser_pid or "Стенд хранения" not in window.window_text():
                continue
            buttons = {b.window_text(): b for b in window.descendants(control_type="Button")}
            for yes, no in [("Разрешить", "Не разрешать"), ("Allow", "Don't allow")]:
                if yes in buttons and no in buttons:
                    buttons[yes].invoke()
                    return
        time.sleep(.2)


def trial(browser, mode, evidence, work):
    profile = work / "profile"
    output = work / (mode + "-16.bin")
    source = work / "source.bin"
    assert generate(source) == EXPECTED
    url = f"http://127.0.0.1:18734/?mode={mode}&batch=16"
    log = evidence / "ranges.log"
    with log.open("x") as stream, subprocess.Popen(
        [sys.executable, BASE/"serve.py", source, "--block-mib", "4"], stderr=stream
    ) as server:
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("Source exited")
                try:
                    with urllib.request.urlopen(url + "&ready=1", timeout=.5):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError("Source not ready")
            with sync_playwright() as pw:
                ctx = pw.chromium.launch_persistent_context(str(profile), executable_path=str(browser),
                    headless=False, args=["--no-first-run", "--disable-features=msEdgeFirstRunExperience"])
                try:
                    root = next(p for p in psutil.process_iter(["cmdline","name"])
                        if p.info["name"].lower() == browser.name.lower()
                        and f"--user-data-dir={profile}" in (p.info["cmdline"] or [])
                        and not any(arg.startswith("--type=") for arg in p.info["cmdline"]))
                    page = ctx.new_page()
                    page.goto(url)
                    base_free = shutil.disk_usage(work).free
                    rows = []
                    done = threading.Event()
                    start = time.perf_counter()

                    def sample():
                        while not done.is_set():
                            rss = 0
                            for proc in [root, *root.children(recursive=True)]:
                                try:
                                    rss += proc.memory_info().rss
                                except psutil.NoSuchProcess:
                                    pass
                            rows.append((time.perf_counter()-start, rss, base_free-shutil.disk_usage(work).free))
                            done.wait(.2)

                    monitor = threading.Thread(target=sample)
                    monitor.start()
                    try:
                        page.click("#start", no_wait_after=True)
                        print("Picker requested:", page.locator("#status").inner_text(), flush=True)
                        select_output(root.pid, output)
                        page.wait_for_function("() => /Закройте вкладку|Ошибка/.test(document.querySelector('#status').textContent)", timeout=180000)
                        before = page.locator("#status").inner_text()
                        print(before, flush=True)
                        assert before.startswith("Закройте вкладку")
                        page.close()
                        page = ctx.new_page()
                        page.goto(url)
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            permission = pool.submit(allow_resume, root.pid)
                            page.click("#resume", no_wait_after=True)
                            permission.result()
                        page.wait_for_function("() => /Файл сохранён|Ошибка|Error:/.test(document.querySelector('#status').textContent)", timeout=600000)
                        after = page.locator("#status").inner_text()
                        print(after, flush=True)
                        assert after.startswith("Файл сохранён")
                        check_start = time.perf_counter()
                        with output.open("rb") as result:
                            digest = hashlib.file_digest(result, "sha256").hexdigest()
                        verify = time.perf_counter()-check_start
                        assert digest == EXPECTED and output.stat().st_size == 2**31
                    finally:
                        done.set()
                        monitor.join()
                        with (evidence/"samples.csv").open("x", newline="") as out:
                            writer = csv.writer(out)
                            writer.writerow(["seconds","workingSetBytes","volumeDeltaBytes"])
                            writer.writerows(rows)
                finally:
                    ctx.close()
        finally:
            server.terminate()
    ids = [int(x)//(4*1024**2) for x in re.findall(r"range (\d+)-", log.read_text())]
    order = [37*i % 512 for i in range(512)]
    assert ids == order[:17] + order[16:], "Unexpected range requests"
    record = dict(browser=str(browser), mode=mode, before=before, after=after, sha256=digest,
        size=2**31, verifySeconds=verify, rangeCount=len(ids), repeated=80,
        peakWorkingSet=max(x[1] for x in rows), peakVolumeDelta=max(x[2] for x in rows),
        maxSampleInterval=max(b[0]-a[0] for a,b in zip(rows, rows[1:])))
    (evidence/"result.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    print(record)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable verification checks.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("browser", type=Path)
    parser.add_argument("mode", choices=["direct","opfs"])
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    args.evidence.mkdir(exist_ok=False, parents=True)
    with tempfile.TemporaryDirectory(dir=args.evidence.resolve().parent, prefix="trial-",
                                     ignore_cleanup_errors=True) as temp:
        trial(args.browser, args.mode, args.evidence, Path(temp))
