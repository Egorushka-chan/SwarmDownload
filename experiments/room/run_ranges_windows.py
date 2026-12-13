"""Exercise solo, late joins, and range handoff through the Windows app UI."""

import argparse
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import winreg
import zipfile
from contextlib import ExitStack, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from client_resources import ClientResources
from mixed_routes import STATS, install_route_probe, verify_mixed
from run_windows import BLOCK, RANGE, ROOT, check_ready, file_digest, find_browser, select_output, selected_route

MIB = 1024**2
WINDOWS_FLAGS = ["--no-first-run", "--disable-features=msEdgeFirstRunExperience",
                 "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                 "--disable-backgrounding-occluded-windows"]
OBSERVE = """() => {
  const record = window.testTimeline = { assignments: [], started: null, exporting: null, saved: null,
    receipts: {}, metrics: {} };
  const now = () => performance.timeOrigin + performance.now();
  const capture = node => {
    const data = node.dataset;
    record.receipts[data.block] ??= { index: Number(data.block), start: Number(data.start), end: Number(data.end),
      sha256: data.sha256, sender: data.peer, received: now(), route: { localCandidateType: data.localCandidate ?? null,
        remoteCandidateType: data.remoteCandidate ?? null, protocol: data.protocol ?? null,
        relayProtocol: data.relayProtocol ?? null } };
  };
  document.addEventListener('submit', event => {
    if (event.target.elements.namedItem('source')) record.started = now();
  }, true);
  new MutationObserver(mutations => {
    for (const event of mutations) for (const node of event.addedNodes) {
      if (node.nodeType !== Node.ELEMENT_NODE) continue;
      if (node.matches('[data-testid=peer-receipt]')) capture(node);
      else node.querySelectorAll('[data-testid=peer-receipt]').forEach(capture);
    }
    const job = document.querySelector('[data-testid=http-assignment]');
    if (job) {
      const state = [Number(job.dataset.firstBlock), Number(job.dataset.endBlock),
        job.textContent.includes('передача остатка')];
      if (JSON.stringify(state) !== JSON.stringify(record.assignments.at(-1)?.slice(1)))
        record.assignments.push([now(), ...state]);
    }
    const status = document.querySelector('[role=status]')?.textContent;
    if (record.exporting === null && status === 'Проверка SHA-256 и сохранение копии') record.exporting = now();
    if (record.saved === null && status === 'Файл сохранён') record.saved = now();
  }).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
  window.setInterval(() => {
    const read = testId => document.querySelector(`[data-testid=${testId}]`);
    const room = read('room-http-speed');
    const p2p = read('incoming-p2p-speed');
    const eta = read('copy-eta');
    const members = Object.fromEntries([...document.querySelectorAll('[data-testid=member-http-speed]')]
      .map(node => [node.dataset.peer, { rate: Number(node.dataset.rate), label: node.textContent.trim() }]));
    if (Number(room?.dataset.rate) > 0) {
      const active = Object.values(members).filter(member => member.rate > 0).length;
      if (active > (record.metrics.http?.active ?? 0))
        record.metrics.http = { rate: Number(room.dataset.rate), label: room.textContent, active, members };
    }
    if (!record.metrics.peer && Number(p2p?.dataset.rate) > 0)
      record.metrics.peer = { rate: Number(p2p.dataset.rate), label: p2p.textContent };
    if (!record.metrics.eta && Number(eta?.dataset.seconds) > 0)
      record.metrics.eta = { seconds: Number(eta.dataset.seconds), label: eta.textContent };
  }, 1000);
}"""


TRACK_PROGRESS = """() => {
  const copies = window.copies = {};
  const passes = window.copyPasses = {};
  window.finishedEffects = 0;
  window.setInterval(() => {
    const glowing = [...document.querySelectorAll('.track .aura')].filter(a => Number(getComputedStyle(a).opacity) > .05);
    if (glowing.length) window.finishedEffects++;
  }, 100);
  new MutationObserver(() => {
    for (const bar of document.querySelectorAll('[data-testid=copy-progress][data-http]')) {
      const meter = bar.querySelector('.track');
      if (meter.dataset.inputs) window.peerActivity = true;
      if (meter.dataset.httpActive === 'true') window.httpActivity = true;
      const {peer,http,p2p} = bar.dataset;
      const {phase, processed} = bar.dataset;
      if (phase) {
        const values = (passes[peer] ??= {})[phase] ??= [];
        if (values.at(-1) !== Number(processed)) values.push(Number(processed));
      }
      const samples = copies[peer] ??= {};
      const key = Number(http)+Number(p2p);
      samples[key] ??= performance.timeOrigin+performance.now();
    }
  }).observe(document.querySelector('#diagram'), {subtree:true,attributes:true,childList:true});
}"""


def verify_progress(pages, observed, size):
    samples = {}
    for slot, page in pages.items():
        page.wait_for_function("""n => document.querySelectorAll(
            '[data-testid=copy-progress][data-stage=completed]').length === n""", arg=len(pages), timeout=10000)
        samples[slot] = page.evaluate('copies')
        passes = page.evaluate('copyPasses')
        for peer, phases in passes.items():
            for phase, values in phases.items():
                assert phase in ('assembly', 'verification')
                assert values == sorted(values) and 0 <= values[0] <= values[-1] <= size
        # A short pass may be coalesced by SignalR before another browser renders it.
        if size >= 288 * MIB and len(pages) == 3:
            for peer in pages:
                assert set(passes.get(peer, {})) == {'assembly', 'verification'}, (slot, peer)
        observed[slot]['copyPasses'] = passes
        expect(page.locator('.copyStatus[data-ink="6"]')).to_have_count(len(pages))
        bars = page.get_by_test_id('copy-progress').evaluate_all("""nodes => nodes.map(bar => ({
            peer:bar.dataset.peer, http:Number(bar.dataset.http), p2p:Number(bar.dataset.p2p),
            contributions:[...bar.querySelectorAll('[data-bytes]')].map(n=>Number(n.dataset.bytes)).sort()
        }))""")
        assert len(bars) == len(pages)
        for bar in bars:
            other = observed[bar['peer']]
            http = sum(min(BLOCK, size-index*BLOCK) for index in other['httpBlocks'])
            sent = {}
            for entry in other['receipts']:
                sender = entry['sender']
                sent[sender] = sent.get(sender, 0) + entry['end']-entry['start']+1
            assert bar['http'] == http and bar['p2p'] == size-http
            assert sorted(bar['contributions']) == sorted(sent.values())
        observed[slot]['copyBars'] = bars
        page.locator('#diagram').scroll_into_view_if_needed()
        print(f'{slot}: copy totals match, checking glow', flush=True)
        page.wait_for_function('finishedEffects > 0', timeout=5000)
        observed[slot]['effects'] = page.evaluate('''() => ({
            http: !!window.httpActivity, peer: !!window.peerActivity, glow: finishedEffects > 0
        })''')
        assert observed[slot]['effects']['http']
        if len(pages) > 1:
            assert observed[slot]['effects']['peer']
    for slot, local in samples.items():
        delays = [round(remote[slot][n]-t, 2) for n, t in local[slot].items()
                  for other, remote in samples.items() if slot != other and n in remote.get(slot, {}) and 0 < int(n) < size]
        if len(pages) > 1:
            assert delays, 'No intermediate progress samples shared'
            observed[slot]['displayDelayMs'] = dict(count=len(delays), maximum=max(delays))


def archive(path, mib):
    with zipfile.ZipFile(path, 'w') as package, package.open(
            'fixture.bin', 'w', force_zip64=mib * MIB >= zipfile.ZIP64_LIMIT) as item:
        for index in range(mib):
            seed = b'SwarmDownload range experiment v1:' + str(index).encode('ascii')
            item.write(hashlib.shake_256(seed).digest(MIB))


def origin_server(source, app_origin, tokens, limits, slowdown, requests, policy=None, probes=None):
    size = source.stat().st_size
    clocks = {slot: 0. for slot in limits}
    locks = {slot: threading.Lock() for slot in limits}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            slot = tokens.get(self.path)
            match = RANGE.fullmatch(self.headers.get('Range', ''))
            if not slot or not match:
                self.send_error(404)
                return
            start, end = map(int, match.groups())
            if not 0 <= start <= end or start >= size:
                self.send_error(416)
                return
            end = min(end, size - 1)
            if (start, end) == (0, 0) and size > 1:
                content_range = f'bytes 0-0/{size}'
                self.send_response(206)
                self.send_header('Access-Control-Allow-Origin', app_origin)
                self.send_header('Access-Control-Expose-Headers', 'Content-Range')
                self.send_header('Content-Range', content_range)
                self.send_header('Content-Length', '1')
                self.end_headers()
                try:
                    with source.open('rb') as file:
                        self.wfile.write(file.read(1))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                if probes is not None:
                    probes.append(dict(browser=slot, status=206, contentRange=content_range))
                return
            control = sum(request['browser'] == slot for request in requests) < 2
            limit = slowdown if slot == 'A' and slowdown and not control and end - start + 1 > BLOCK else limits[slot]
            conditions = policy(self.path, slot, start, end) if policy else {}
            control = conditions.get('control', control)
            limit = conditions.get('limit', limit)
            status = conditions.get('status', 206)
            content_range = f'bytes {start}-{end}/{size}'
            row = dict(browser=slot, start=start, end=end, control=control, status=status,
                       contentRange=content_range if status == 206 else None, limitBytesPerSecond=limit,
                       started=time.time(), sent=0, finished=None)
            row.update(conditions.get('evidence', {}))
            requests.append(row)
            try:
                self.send_response(status)
                self.send_header('Access-Control-Allow-Origin', app_origin)
                self.send_header('Access-Control-Expose-Headers', 'Content-Range')
                if status != 206:
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                self.send_header('Content-Range', content_range)
                self.send_header('Content-Length', str(end - start + 1))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                with source.open('rb') as file:
                    file.seek(start)
                    while row['sent'] <= end - start:
                        if pace := conditions.get('before_chunk'):
                            pace(row['sent'])
                        payload = file.read(min(64 * 1024, end - start + 1 - row['sent']))
                        if conditions.get('corrupt') and row['sent'] == 0:
                            payload = bytes([payload[0] ^ 1]) + payload[1:]
                        with locks[slot]:
                            clocks[slot] = max(clocks[slot], time.perf_counter()) + len(payload) / limit
                            time.sleep(max(0., clocks[slot] - time.perf_counter()))
                            self.wfile.write(payload)
                            row['sent'] += len(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                row['finished'] = time.time()

    return ThreadingHTTPServer(('127.0.0.1', 0), Handler)


def open_profiles(stack, suite, work, browsers, source_port, browser_http, *, ignore_https_errors=False):
    pages, versions = {}, {}
    for slot, executable in browsers.items():
        profile = work / f'profile-{slot}'
        context = suite.chromium.launch_persistent_context(str(profile), executable_path=str(executable),
                                                          headless=False, args=WINDOWS_FLAGS,
                                                          ignore_https_errors=ignore_https_errors)
        stack.callback(context.close)
        page = context.pages[0]
        pages[slot] = page
        cdp = context.new_cdp_session(page)
        version = cdp.send('Browser.getVersion')
        versions[slot] = {'browser': executable.stem, 'product': version['product'], 'userAgent': version['userAgent']}
        cdp.detach()

        def observe(response, role=slot):
            if response.url.startswith(f'http://127.0.0.1:{source_port}/'):
                if response.request.headers.get('range') == 'bytes=0-0':
                    return
                browser_http.append(dict(browser=role, status=response.status,
                                         contentRange=response.headers.get('content-range')))
        page.on('response', observe)
    return pages, versions


def choose_file(page, browser, profile, file):
    page.bring_to_front()
    pid = find_browser(browser, profile)
    page.get_by_role('button', name='Выбрать файл…').click(no_wait_after=True)
    select_output(pid, file)
    expect(page.locator('.picked-file')).to_have_text(file.name)


def receive_evidence(page):
    result = []
    for entry in page.get_by_test_id('peer-receipt').all():
        result.append(dict(index=int(entry.get_attribute('data-block')), sender=entry.get_attribute('data-peer'),
                           start=int(entry.get_attribute('data-start')), end=int(entry.get_attribute('data-end')),
                           sha256=entry.get_attribute('data-sha256'), route=selected_route(entry)))
    return result


def duplicate_bytes(rows):
    total = sum(row['sent'] for row in rows)
    unique = 0
    end = 0
    for start, next_end in sorted((row['start'], row['start'] + row['sent']) for row in rows):
        unique += max(0, next_end - max(end, start))
        end = max(end, next_end)
    return total - unique


def validate_ranges(source, expected, files, observations, requests, browser_http, mode):
    size = source.stat().st_size
    digests = {slot: file_digest(file) for slot, file in files.items()}
    assert all(value == expected for value in digests.values())
    assert all(file.stat().st_size == size for file in files.values())
    assert sorted((row['browser'], row['status'], row['contentRange']) for row in requests) == sorted(
        (row['browser'], row['status'], row['contentRange']) for row in browser_http)
    controls = [row for row in requests if row['control']]
    work = [row for row in requests if not row['control']]
    second = controls[1]['start']
    assert second > 0 and second % BLOCK == 0

    for slot, observed in observations.items():
        assert [row['start'] for row in controls if row['browser'] == slot] == [0, second], 'Control ranges differ'
        own = [row for row in work if row['browser'] == slot]
        assert len(own) >= (1 if mode.startswith('handoff') else 2), 'Too few assignments'
        assert any(row['end'] - row['start'] + 1 > BLOCK for row in own), 'No multiblock assignment'
        assert all(any(first * BLOCK == row['start'] and min(end * BLOCK, size) - 1 == row['end']
                       for _, first, end, _ in observed['timeline']['assignments']) for row in own)
        if slot != 'A':
            assert work[0]['started'] < observed['joined'] < observed['timeline']['saved'] / 1000
            assert observed['joined'] < observations['A']['timeline']['saved'] / 1000
        if mode != 'solo':
            assert observed['receipts'] and len(observed['routes']) == (1 if mode == 'disconnect' else 2)
        with source.open('rb') as original:
            for receipt in observed['receipts']:
                if mode != 'mixed':
                    assert receipt['route']['localCandidateType'] == receipt['route']['remoteCandidateType'] == 'host'
                assert receipt['start'] == receipt['index'] * BLOCK
                assert receipt['end'] == min(size, receipt['start'] + BLOCK) - 1
                assert any(row['browser'] != slot and row['start'] <= receipt['start'] and
                           row['start'] + row['sent'] > receipt['end'] for row in work)
                original.seek(receipt['start'])
                assert hashlib.sha256(original.read(receipt['end'] - receipt['start'] + 1)).hexdigest() == receipt['sha256']

    handoffs = []
    for old in work:
        if old['sent'] == old['end'] - old['start'] + 1:
            continue
        for new in work:
            if (old['browser'] != new['browser'] and old['start'] < new['start'] <= old['end'] == new['end']
                    and new['start'] % BLOCK == 0
                    and old['start'] + old['sent'] >= new['start']
                    and old['start'] + old['sent'] < new['start'] + BLOCK
                    and new['started'] > old['started']
                    and new['start'] // BLOCK - 1 in observations[old['browser']]['httpBlocks']
                    and new['start'] // BLOCK not in observations[old['browser']]['httpBlocks']
                    and new['start'] // BLOCK in observations[new['browser']]['httpBlocks']
                    and any(stopping and first * BLOCK == old['start'] and min(end * BLOCK, size) - 1 == old['end']
                            for _, first, end, stopping in observations[old['browser']]['timeline']['assignments'])):
                handoffs.append(dict(donor=old['browser'], recipient=new['browser'], boundary=new['start'],
                                     originalEnd=old['end'], donorBytesPastBoundary=old['start'] + old['sent'] - new['start']))
    if mode == 'handoff':
        ranges = [(row['browser'], row['start'], row['end'], row['sent']) for row in work]
        stops = {slot: [job[1:3] for job in data['timeline']['assignments'] if job[3]]
                 for slot, data in observations.items()}
        assert handoffs, f'No acknowledged handoff. HTTP ranges {ranges}, stop indicators {stops}'
    if mode == 'handoff-control':
        assert not handoffs and all(row['sent'] == row['end'] - row['start'] + 1 for row in work)
    recovery = []
    if mode == 'disconnect':
        interrupted = [row for row in work if row['browser'] == 'B' and row['sent'] < row['end'] - row['start'] + 1]
        assert interrupted, 'No interrupted assignment observed'
        for row in interrupted:
            next_index = (row['start'] + row['sent']) // BLOCK
            offset = next_index * BLOCK
            recovery.extend(dict(browser=other['browser'], start=other['start'], end=other['end'], missing=offset)
                            for other in work if other['browser'] != 'B' and other['start'] <= offset <= other['end'])
        assert recovery, 'No replacement assignment observed'
    all_http = sorted({receipt['index'] for observed in observations.values() for receipt in observed['receipts']})
    if mode != 'solo':
        assert len(all_http) > 2
    if len(files) == 3:
        for slot in files:
            assert any(receipt['sender'] == slot and any(
                row['browser'] == slot and row['start'] <= receipt['start'] < row['start'] + row['sent']
                for row in work) for other, observed in observations.items() if other != slot
                       for receipt in observed['receipts'])
    return digests, handoffs, recovery, dict(totalRequests=len(requests), controlRequests=len(controls),
                                   workRequests=len(work), controlBytes=sum(row['sent'] for row in controls),
                                   repeatedControlBytes=duplicate_bytes(controls), workBytes=sum(row['sent'] for row in work),
                                   repeatedWorkBytes=duplicate_bytes(work))


def trial(args, work, source, expected, mode):
    owner = secrets.token_hex(24)
    origin = f'http://127.0.0.1:{args.port}'
    slots = 'A' if mode in ('solo', 'wrong-reference') else 'ABC'
    browsers = {slot: getattr(args, f'browser_{slot.lower()}') for slot in slots}
    limits = dict(zip(slots, (round(rate * MIB) for rate in args.limits), strict=False))
    slowdown = MIB if mode.startswith('handoff') else None
    if slowdown:
        limits = dict(A=8 * MIB, B=12 * MIB, C=12 * MIB)
    files = {slot: work / slot / 'swarm-download.bin' for slot in slots}
    for file in files.values():
        file.parent.mkdir(parents=True)
    tokens = {'/' + secrets.token_urlsafe(24): slot for slot in slots}
    urls = {slot: token for token, slot in tokens.items()}
    requests, browser_http = [], []
    env = os.environ | {'ConnectionStrings__Postgres':
                       f'Host=127.0.0.1;Port={args.postgres_port};Database=swarmdownload;Username=swarmdownload;Timeout=5',
                       'Rooms__OwnerKey': owner, 'ASPNETCORE_ENVIRONMENT': 'Production'}
    if args.settings:
        settings = json.loads(args.settings.read_text(encoding='utf-8-sig'))
        env['PGPASSWORD'] = settings['postgres']
    if mode == 'mixed':
        env |= {'Turn__Urls': args.turn_url, 'Turn__Secret': settings['turn'], 'Turn__RelayOnly': 'false'}
    env['RangePlanning__EnableHandoffs'] = str(mode != 'handoff-control').lower()
    stage = 'application startup'
    pages = {}
    with ExitStack() as stack:
        app_log = stack.enter_context((work / 'app.log').open('wb'))
        dll = ROOT / 'src/SwarmDownload.Server/bin/Debug/net10.0/SwarmDownload.Server.dll'
        web = ROOT / 'src/client/dist'
        app = subprocess.Popen(['dotnet', str(dll), '--urls', origin, '--webroot', str(web)], cwd=ROOT, env=env,
                               stdout=app_log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        stack.callback(app.wait)
        stack.callback(app.terminate)
        check_ready(origin, app)
        server = stack.enter_context(origin_server(source, origin, tokens, limits, slowdown, requests))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        suite = stack.enter_context(sync_playwright())
        try:
            stage = 'browser launch'
            pages, versions = open_profiles(stack, suite, work, browsers, server.server_port, browser_http)
            if mode == 'mixed':
                install_route_probe(pages)
            monitor = stack.enter_context(ClientResources({
                slot: find_browser(executable, work / f'profile-{slot}') for slot, executable in browsers.items()
            }, work)) if args.measure_resources else None
            stage = 'create room'
            a = pages['A']
            a.goto(origin)
            a.locator('[name=name], .calls .own').first.wait_for()
            if not a.locator('[name=name]').count():
                a.get_by_role('button', name='Своя ссылка').first.click()
            a.locator('[name=name]').fill('A')
            reference = '0' * 64 if mode == 'wrong-reference' else expected
            a.locator('[name=reference]').fill(reference)
            a.locator('[name=key]').fill(owner)
            a.get_by_role('button', name='Создать комнату').click()
            invite = a.get_by_role('textbox', name='Ссылка-приглашение')
            expect(invite).to_be_visible(timeout=20_000)
            invitation = invite.input_value()
            joined = {'A': time.time()}
            for slot, page in pages.items():
                if slot != 'A':
                    stage = f'late join {slot}'
                    deadline = time.monotonic() + 30
                    while not any(row['browser'] == 'A' and not row['control'] for row in requests):
                        if time.monotonic() >= deadline:
                            raise RuntimeError('A did not start an assigned range')
                        a.wait_for_timeout(40)
                    page.goto(invitation)
                    page.locator('[name=name]').fill(slot)
                    page.get_by_role('button', name='Войти в комнату').click()
                    expect(page.get_by_role('heading', name='Комната загрузки')).to_be_visible()
                    joined[slot] = time.time()
                stage = f'real save dialog {slot}'
                choose_file(page, browsers[slot], work / f'profile-{slot}', files[slot])
                page.locator('[name=source]').fill(f'http://127.0.0.1:{server.server_port}{urls[slot]}')
                page.evaluate(OBSERVE)
                if args.check_progress:
                    page.evaluate(TRACK_PROGRESS)
                page.get_by_role('button', name='Проверить место').click()
                page.get_by_role('button', name='Начать загрузку').click()
                if args.check_progress:
                    page.locator('#diagram').scroll_into_view_if_needed()

            if args.check_progress and mode == 'swarm':
                stage = 'switch room views without leaving'
                a.get_by_role('button', name='Моя копия', exact=True).click()
                expect(a.get_by_test_id('copy-progress')).to_have_count(1)
                a.locator('#day').click()
                a.locator('.hdrKey').click()
                a.locator('dialog [data-range=hdr]').click()
                a.keyboard.press('Escape')
                a.keyboard.press('1')
                expect(a.get_by_test_id('copy-progress')).to_have_count(3)
                a.locator('#day').click()
                a.wait_for_function("document.querySelector('.track').dataset.progress > .04")
                a.evaluate('window.scrollTo(0,0)')
                a.wait_for_timeout(450)
                track = a.locator('.track canvas').first
                first = track.evaluate('canvas => canvas.toDataURL()')
                a.wait_for_timeout(250)
                assert first != track.evaluate('canvas => canvas.toDataURL()'), 'Gauge did not animate'
                stage = 'animated source and copy signals'
                a.wait_for_function("""() => {
                    const canvas = document.querySelector('#diagram .paths');
                    if (!document.querySelector('.track[data-http-active=true]')) return false;
                    const rect = canvas.getBoundingClientRect();
                    const scale = canvas.width / rect.width;
                    const bounds = selector => document.querySelector(selector).getBoundingClientRect();
                    const sample = (start, end) => {
                        const x = Math.round((bounds(start).right - rect.left) * scale);
                        const width = Math.round((bounds(end).left - rect.left) * scale) - x;
                        if (width <= 0) return 0;
                        const pixels = canvas.getContext('2d').getImageData(x, 0, width, canvas.height).data;
                        let alpha = 0;
                        for (let i = 3; i < pixels.length; i += 4) alpha += pixels[i];
                        return alpha;
                    };
                    const next = [sample('.orbit', '.avatar'), sample('.peer', '.track')];
                    if (!next.every(Boolean)) return false;
                    window.signalSample ??= next;
                    return next.every((value,i) => value !== window.signalSample[i]);
                }""", polling=125, timeout=10000)
                if args.design_preview:
                    args.design_preview.mkdir(parents=True, exist_ok=True)
                    for width, height in [(1366, 768), (390, 844)]:
                        a.set_viewport_size(dict(width=width, height=height))
                        a.wait_for_timeout(650)
                        a.screenshot(path=args.design_preview / f'room-{width}.png',
                                     mask=[a.locator('input, textarea')], mask_color='#111620')
                    a.set_viewport_size(dict(width=1366, height=768))
                a.locator('.user').nth(1).click()
                a.wait_for_timeout(250)
                a.keyboard.press('Escape')
                a.locator('.hdrKey').click()
                a.locator('dialog [data-range=sdr]').click()
                a.keyboard.press('Escape')
                a.locator('#diagram').scroll_into_view_if_needed()

            if mode == 'wrong-reference':
                stage = 'wrong reference aborts staged export'
                message = f'Failed · SHA-256 собранного файла {expected} расходится с ожидаемым.'
                expect(a.get_by_role('alert')).to_have_text(message, timeout=60_000)
                if args.check_progress:
                    a.locator('.copyStatus[data-ink="1"]').click()
                    expect(a.locator('.copyDetail:popover-open')).to_contain_text('SHA-256')
                    a.keyboard.press('Escape')
                    a.locator('.downloadDetails summary').click()
                    a.get_by_role('button', name='Как читать карту блоков').click()
                    expect(a.locator('#blockHelp')).to_be_visible()
                    a.keyboard.press('Escape')
                    expect(a.locator('#blockHelp')).to_be_hidden()
                size = files['A'].stat().st_size
                assert size == 0, 'Unverified bytes reached the final file'
                return dict(mode=mode, size=source.stat().st_size, browsers=versions, expectedSha256=expected,
                            enteredSha256=reference, finalFileSize=size, visibleError=message)

            disconnected = None
            if mode == 'disconnect':
                stage = 'close B during assigned HTTP range'
                deadline = time.monotonic() + 30
                while not (any(row['browser'] == 'C' and not row['control'] for row in requests) and
                           any(row['browser'] == 'B' and not row['control'] and row['finished'] is None
                               and row['sent'] < row['end'] - row['start'] + 1 for row in requests)):
                    if time.monotonic() >= deadline:
                        raise RuntimeError('No active range at B after C began')
                    a.wait_for_timeout(40)
                pages.pop('B').context.close()
                disconnected = time.time()
                files.pop('B')
                for page in pages.values():
                    expect(page.get_by_role('region', name='Участники комнаты').get_by_text('B', exact=True)).to_have_count(0)

            observed = {}
            download_timeout = max(180_000, (source.stat().st_size / min(limits.values()) + 120) * 1000)
            for slot, page in pages.items():
                stage = f'export start {slot}'
                page.wait_for_function('testTimeline.exporting !== null', timeout=download_timeout)
                print(f'{mode} {slot}: export started', flush=True)
                stage = f'completion {slot}'
                expect(page.get_by_role('heading', name='Verified')).to_be_visible(timeout=360_000)
                expect(page.get_by_test_id('file-digest')).to_have_text(expected)
                expect(page.get_by_role('status')).to_have_text('Файл сохранён')
                routes = {route.get_attribute('data-peer'): selected_route(route) | {'label': route.inner_text()}
                          for route in page.get_by_test_id('peer-route').all()}
                timeline = page.evaluate('testTimeline')
                receipts = list(timeline.pop('receipts').values())
                toggle = page.locator('.downloadDetails summary')
                if args.check_progress or toggle.count():
                    expect(toggle).to_have_text('Подробности загрузки')
                    expect(page.locator('.cells')).to_be_hidden()
                    expect(page.locator('.receipts')).to_be_hidden()
                    expect(page.get_by_test_id('copy-eta')).to_be_visible()
                    toggle.click()
                    expect(page.locator('.cells')).to_be_visible()
                    if receipts:
                        expect(page.locator('.receipts')).to_be_visible()
                http_blocks = []
                blocks = page.locator('.cells [title$=" · HTTP"]')
                while True:
                    http_blocks.extend(blocks.evaluate_all("nodes => nodes.map(node => Number(node.title.split(' ')[1]))"))
                    advance = page.get_by_role('button', name='Следующие блоки')
                    if not advance.count() or not advance.is_enabled():
                        break
                    advance.click()
                if toggle.count():
                    toggle.click()
                    expect(page.locator('.cells')).to_be_hidden()
                    expect(page.locator('.receipts')).to_be_hidden()
                    expect(page.get_by_test_id('file-digest')).to_be_visible()
                observed[slot] = dict(joined=joined[slot], timeline=timeline, receipts=receipts,
                                      routes=routes, httpBlocks=http_blocks)
                if mode == 'mixed':
                    observed[slot]['rtcStats'] = page.evaluate(STATS)

            if args.check_progress:
                stage = 'cross-check receiver progress'
                verify_progress(pages, observed, source.stat().st_size)
            stage = 'independent file and network checks'
            digests, handoffs, recovery, totals = validate_ranges(source, expected, files, observed, requests, browser_http, mode)
            if mode == 'mixed':
                verify_mixed(observed)
            resources = monitor.report(observed['A']['timeline']['started'] / 1000, {
                slot: item['timeline']['saved'] / 1000 for slot, item in observed.items()
            }) if monitor else None
        except Exception as error:
            for slot, page in pages.items():
                with suppress(Exception):
                    for message in page.get_by_role('alert').all_text_contents():
                        if 'http://' not in message and 'https://' not in message:
                            print(f'{slot}: {message}', file=sys.stderr)
            # Playwright exceptions can include a typed private URL, invitation or owner key.
            detail = str(error) if isinstance(error, AssertionError) and '\n' not in str(error) else ''
            raise RuntimeError(f'{mode}, {stage}: {type(error).__name__} {detail}') from None

    started = observed['A']['timeline']['started']
    last_saved = max(item['timeline']['saved'] for item in observed.values())
    for item in observed.values():
        item['joinedSeconds'] = round((item.pop('joined') * 1000 - started) / 1000, 3)
        timeline = item['timeline']
        for field in ('started', 'exporting', 'saved'):
            if timeline[field] is not None:
                timeline[field] = round((timeline[field] - started) / 1000, 3)
        for job in timeline['assignments']:
            job[0] = round((job[0] - started) / 1000, 3)
        for receipt in item['receipts']:
            receipt['received'] = round((receipt['received'] - started) / 1000, 3)
    for row in requests:
        for field in ('started', 'finished'):
            row[field] = round((row[field] * 1000 - started) / 1000, 3)
    return dict(mode=mode, size=source.stat().st_size, blockSize=BLOCK, expectedSha256=expected, savedSha256=digests,
                browsers=versions, originLimitsBytesPerSecond=limits, slowABytesPerSecond=slowdown,
                lastCopySeconds=round((last_saved - started) / 1000, 3), totals=totals, handoffs=handoffs, recovery=recovery,
                disconnectedBSeconds=round(disconnected - started / 1000, 3) if disconnected else None,
                participants=observed, http=requests, browserHttp=browser_http, resources=resources)


def main():
    if not __debug__:
        raise SystemExit('Run without -O to enable verification checks.')
    parser = argparse.ArgumentParser(description=__doc__)
    for slot in 'abc':
        parser.add_argument(f'--browser-{slot}', type=Path, required=True)
    parser.add_argument('--mode', choices=['comparison', 'handoff', 'handoff-comparison', 'disconnect', 'solo', 'swarm',
                                           'wrong-reference', 'mixed'],
                        default='comparison')
    parser.add_argument('--limits', type=float, nargs=3, default=(8, 7.5, 6.5), metavar=('A', 'B', 'C'))
    parser.add_argument('--mib', type=int, default=288)
    parser.add_argument('--port', type=int, default=55100)
    parser.add_argument('--postgres-port', type=int, default=55432)
    parser.add_argument('--settings', type=Path)
    parser.add_argument('--turn-url', default='turn:127.0.0.1:53478?transport=tcp')
    parser.add_argument('--design-preview', type=Path)
    parser.add_argument('--check-progress', action='store_true')
    parser.add_argument('--measure-resources', action='store_true')
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    if args.mode == 'mixed' and not args.settings:
        parser.error('mixed requires --settings with a Coturn secret')
    local = Path(__file__).resolve().parent / '.local'
    local.mkdir(exist_ok=True)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    if args.evidence.exists():
        raise SystemExit('Choose a new evidence path.')
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion') as key:
        windows = {name: winreg.QueryValueEx(key, name)[0] for name in ('DisplayVersion', 'CurrentBuild', 'UBR', 'EditionID')}
    route_condition = ('direct candidates withheld only between B and C, Coturn TCP endpoint on localhost'
                       if args.mode == 'mixed' else 'direct host/UDP WebRTC')
    result = dict(os=platform.platform(), windows=windows,
                  network=f'HTTP over loopback, per-slot source pacing, {route_condition}, one Windows PC',
                  runs=[], complete=False)
    with tempfile.TemporaryDirectory(dir=local, prefix='ranges-', ignore_cleanup_errors=True) as directory:
        work = Path(directory)
        source = work / 'fixture.zip'
        archive(source, min(args.mib, 96) if args.mode.startswith('handoff') else args.mib)
        expected = file_digest(source)
        modes = {'comparison': ['swarm', 'solo'], 'handoff-comparison': ['handoff-control', 'handoff']}.get(args.mode, [args.mode])
        for mode in modes:
            print(f'{mode}: {source.stat().st_size} bytes, starting UI trial', flush=True)
            run = trial(args, work / mode, source, expected, mode)
            result['runs'].append(run)
            if mode == 'wrong-reference':
                print('wrong-reference: staged export aborted and final file remained empty', flush=True)
            else:
                print(f'{mode}: {run["lastCopySeconds"]:.3f} s, exported SHA-256 verified', flush=True)
            args.evidence.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    result['complete'] = True
    if args.mode == 'comparison':
        times = {run['mode']: run['lastCopySeconds'] for run in result['runs']}
        result['speedup'] = round(times['solo'] / times['swarm'], 3)
    args.evidence.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
