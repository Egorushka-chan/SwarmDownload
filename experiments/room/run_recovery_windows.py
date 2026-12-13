"""Verify recovery in three real Windows browser profiles."""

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
from collections import Counter
from contextlib import ExitStack, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

from run_ranges_windows import (
    BLOCK, MIB, ROOT, archive, check_ready, choose_file, duplicate_bytes, file_digest,
    open_profiles, origin_server, receive_evidence,
)

WIRE = r"""(() => {
    const wire = window.recoveryWire = { channels: [], incoming: [], sent: [], held: [], hold: [], flip: [] };
    const nativeCreate = RTCPeerConnection.prototype.createDataChannel;
    const nativeSend = RTCDataChannel.prototype.send;
    const state = new WeakMap();
    function bind(channel, channelIndex) {
        const flow = { channelIndex };
        state.set(channel, flow);
        channel.addEventListener('message', ({data}) => {
            if (typeof data !== 'string') return;
            const message = JSON.parse(data);
            if (['ack', 'reject', 'want', 'have'].includes(message.type))
                wire.incoming.push({ ...message, channel: channelIndex, at: Date.now() });
        });
        return flow;
    }
    RTCPeerConnection.prototype.createDataChannel = function (...args) {
        const channel = nativeCreate.apply(this, args);
        bind(channel, wire.channels.push(channel) - 1);
        return channel;
    };
    function send(channel, data) {
        const flow = state.get(channel);
        if (typeof data === 'string') {
            const message = JSON.parse(data);
            if (message.type === 'block') {
                flow.block = message.index;
                flow.hash = message.sha256;
                flow.first = true;
            }
        } else if (flow.first) {
            flow.first = false;
            const flip = wire.flip.includes(flow.channelIndex) && flow.block === wire.target;
            wire.sent.push({ channel: flow.channelIndex, block: flow.block, sha256: flow.hash, flip, at: Date.now() });
            if (flip) {
                data = new Uint8Array(data.buffer, data.byteOffset, data.byteLength).slice();
                data[0] ^= 1;
            }
        }
        nativeSend.call(channel, data);
    }
    RTCDataChannel.prototype.send = function (data) {
        const flow = state.get(this) ?? bind(this, -1);
        if (typeof data === 'string') {
            const message = JSON.parse(data);
            if (message.type === 'block' && message.index === wire.target &&
                wire.hold.includes(flow.channelIndex)) {
                wire.held.push([this, data]);
                return;
            }
        }
        send(this, data);
    };
    wire.release = () => {
        wire.hold = [];
        for (const [channel, data] of wire.held.splice(0)) if (channel.readyState === 'open') send(channel, data);
    };
})();"""

READ_MAP = """async id => {
    try {
        const root = await navigator.storage.getDirectory();
        const dir = await root.getDirectoryHandle('swarm-' + id);
        const text = await (await (await dir.getFileHandle('map.json')).getFile()).text();
        return text ? JSON.parse(text) : [];
    } catch (error) {
        if (error.name === 'NotFoundError') return [];
        throw error;
    }
}"""


def wait(page, condition, description, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := condition():
            return result
        page.wait_for_timeout(40)
    raise AssertionError(description)


def opfs(page, room):
    return page.evaluate(READ_MAP, room)


def receipt(page, block, sender):
    return next((row for row in receive_evidence(page) if row['index'] == block and row['sender'] == sender), None)


def covers(row, block):
    return row['start'] <= block * BLOCK <= row['end']


def save_and_hash(pages, files, expected):
    hashes = {}
    for role, page in pages.items():
        expect(page.get_by_role('heading', name='Verified')).to_be_visible(timeout=120_000)
        expect(page.get_by_test_id('file-digest')).to_have_text(expected)
        hashes[role] = file_digest(files[role])
        assert hashes[role] == expected, f'{role}: exported file hash'
    return hashes


def verify_deadline(args, launch_app, app, a, b, c, origin, invitation, room, owner, versions, resume):
    def sql(statement):
        result = subprocess.run(['docker', 'exec', args.postgres_container, 'psql', '-XAtq', '-U',
                                 'swarmdownload', '-d', 'swarmdownload', '-v', 'ON_ERROR_STOP=1', '-c', statement],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, 'test database query failed'
        return result.stdout.strip()

    def deadline(id):
        value = sql(f"SELECT expires_at FROM rooms WHERE id = '{id}'")
        return datetime.fromisoformat(value) if value else None

    def open_form(page, target):
        page.goto(target)
        if target == origin:
            page.get_by_role("button", name="Своя ссылка").first.click()
        page.locator('[name=name]').fill('A')

    leaving = datetime.now(timezone.utc)
    for page in [a, b, c]:
        page.goto(origin)
    original = wait(a, lambda: deadline(room), 'empty room deadline was not persisted')
    assert 86398 <= (original - leaving).total_seconds() <= 86410
    open_form(a, origin)
    a.locator('[name=key]').fill(owner)
    a.get_by_role('button', name='Создать комнату').click()
    field = a.get_by_role('textbox', name='Ссылка-приглашение')
    expect(field).to_be_visible()
    second_invite = field.input_value()
    second_room = second_invite.split('room=', 1)[1]
    a.goto(origin)
    second_original = wait(a, lambda: deadline(second_room), 'second room deadline was not recorded')
    # Backdate the second room only to exercise crossing the deadline while stopped.
    boundary = second_original - timedelta(hours=24) + timedelta(seconds=5)
    sql(f"UPDATE rooms SET expires_at = '{boundary.isoformat()}' WHERE id = '{second_room}'")
    app.kill()
    app.wait()
    assert datetime.now(timezone.utc) < boundary
    while datetime.now(timezone.utc) <= boundary:
        time.sleep(.1)
    launch_app()
    assert deadline(room) == original
    assert deadline(second_room) == boundary
    rejoin_boundary = datetime.now(timezone.utc) + timedelta(seconds=15)
    sql(f"UPDATE rooms SET expires_at = '{rejoin_boundary.isoformat()}' WHERE id = '{room}'")
    open_form(a, invitation)
    a.get_by_role('button', name='Войти в комнату').click()
    expect(a.get_by_role('heading', name='Комната загрузки')).to_be_visible()
    rejoined = datetime.now(timezone.utc)
    assert rejoined < rejoin_boundary
    assert deadline(room) is None
    recovered = resume()
    while datetime.now(timezone.utc) <= rejoin_boundary:
        a.wait_for_timeout(100)
    expect(a.get_by_role('heading', name='Verified')).to_be_visible()
    a.goto(origin)
    renewed = wait(a, lambda: deadline(room), 'new deadline missing after leaving again')
    assert renewed > original
    open_form(a, second_invite)
    a.get_by_role('button', name='Войти в комнату').click()
    message = 'Приглашение недействительно или истекло.'
    expect(a.get_by_role('alert')).to_have_text(message)
    return dict(mode='empty-room', windows=platform.platform(), browsers=versions,
                originalDeadline=original.isoformat(), deadlineAfterRestart=original.isoformat(),
                secondsFromLeaving=(original - leaving).total_seconds(), renewedDeadline=renewed.isoformat(),
                secondRecordedDeadline=second_original.isoformat(), backdatedDeadline=boundary.isoformat(),
                sameProfileRejoined=True, timerClearedOnEntry=True, resumed=recovered,
                secondsBeforeCompressedDeadline=(rejoin_boundary - rejoined).total_seconds(),
                activeAfterCompressedDeadline=True, expiryMessage=message)


def trial(args, mode, work):
    source = work / 'fixture.zip'
    mib = 224 if mode == 'expiry' else 128 if mode in ('resume-tab', 'resume-new-link', 'restart', 'restart-missing') else 64
    archive(source, mib)
    expected = file_digest(source)
    origin = f'http://127.0.0.1:{args.port}'
    owner = secrets.token_hex(24)
    tokens = {slot: '/' + secrets.token_urlsafe(24) for slot in 'ABCD'}
    paths = {path: slot if slot != 'D' else 'B' for slot, path in tokens.items()}
    browsers = {slot: getattr(args, f'browser_{slot.lower()}') for slot in 'ABC'}
    files = {slot: work / slot / 'swarm-download.bin' for slot in 'ABC'}
    for file in files.values():
        file.parent.mkdir()
    requests, browser_http, counts = [], [], Counter()
    knobs = {'expired': False, 'block': None}
    across_restart = threading.Event()

    def policy(path, role, start, end):
        counts[path] += 1
        control = counts[path] <= 2
        replacement = path == tokens['D']
        expired = path == tokens['B'] and knobs['expired']
        damage = mode == 'corrupt-terminal' and not control and role == 'B' and (
            start == knobs['block'] * BLOCK and end == start + BLOCK - 1 if knobs['block'] is not None else False)
        def pace(sent):
            if sent >= BLOCK and knobs.get('holdRange') == (role, start, end):
                across_restart.wait(timeout=45)

        return dict(control=control, status=403 if expired else 206, corrupt=damage,
                    limit=(12 if control and mode.startswith('corrupt-') else 2 if role == 'A' else 2.5) * MIB,
                    before_chunk=pace if mode == 'restart' else None,
                    evidence=dict(link='fresh' if replacement else 'initial', corrupt=damage))

    env = os.environ | {'ConnectionStrings__Postgres':
                        f'Host=127.0.0.1;Port={args.postgres_port};Database=swarmdownload;Username=swarmdownload;Timeout=5',
                        'Rooms__OwnerKey': owner, 'ASPNETCORE_ENVIRONMENT': 'Production',
                        'RangePlanning__EnableHandoffs': 'false'}
    if args.settings:
        env['PGPASSWORD'] = json.loads(args.settings.read_text(encoding='utf-8-sig'))['postgres']
    dll = ROOT / 'src/SwarmDownload.Server/bin/Debug/net10.0/SwarmDownload.Server.dll'
    web = ROOT / 'src/client/dist'
    pages = {}
    stage = 'application startup'
    with ExitStack() as stack:
        log = stack.enter_context((work / 'app.log').open('wb'))
        def launch_app():
            process = subprocess.Popen(['dotnet', str(dll), '--urls', origin, '--webroot', str(web)],
                                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            stack.callback(process.wait)
            stack.callback(process.terminate)
            check_ready(origin, process)
            return process

        app = launch_app()
        limit = 8 * MIB if mode == 'empty-room' else MIB
        server = stack.enter_context(origin_server(source, origin, paths, dict.fromkeys('ABC', limit),
                                                  None, requests, policy))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        stack.callback(across_restart.set)
        suite = stack.enter_context(sync_playwright())

        def direct_url(role):
            return f'http://127.0.0.1:{server.server_port}{tokens[role]}'

        def start(slot, link=None):
            page = pages[slot]
            page.locator('[name=source]').fill(direct_url(link or slot))
            page.get_by_role('button', name='Проверить место').click()
            page.get_by_role('button', name='Начать загрузку').click()

        def join(page, invitation, slot):
            page.goto(invitation)
            page.locator('[name=name]').fill(slot)
            page.get_by_role('button', name='Войти в комнату').click()
            expect(page.get_by_role('heading', name='Комната загрузки')).to_be_visible()

        try:
            stage = 'browser launch and room entry'
            pages, versions = open_profiles(stack, suite, work, browsers, server.server_port, browser_http)
            resync = {}
            resume_at = {}
            server_ranges = []
            for slot, page in pages.items():
                page.add_init_script(WIRE)
                resync[slot] = []

                def on_socket(socket, role=slot):
                    def messages(value):
                        if isinstance(value, str):
                            for item in value.split('\x1e'):
                                if item:
                                    yield json.loads(item)

                    def observe_frame(value):
                        for message in messages(value):
                            if message.get('target') == 'Resume':
                                resume_at.setdefault(role, time.time())
                                state = message['arguments'][-1]
                                if state is not None:
                                    resync[role].append(state)

                    def observe_snapshot(value):
                        for message in messages(value):
                            if message.get('target') == 'RoomChanged':
                                server_ranges.extend(message['arguments'][0]['assignments'])

                    socket.on('framesent', observe_frame)
                    if mode == 'restart':
                        socket.on('framereceived', observe_snapshot)

                page.on('websocket', on_socket)
            a, b, c = (pages[slot] for slot in 'ABC')
            a.goto(origin)
            a.get_by_role('button', name='Своя ссылка').first.click()
            a.locator('[name=name]').fill('A')
            a.locator('[name=reference]').fill(expected)
            a.locator('[name=key]').fill(owner)
            a.get_by_role('button', name='Создать комнату').click()
            invite = a.get_by_role('textbox', name='Ссылка-приглашение')
            expect(invite).to_be_visible()
            invitation = invite.input_value()
            room = invitation.split('room=', 1)[1]
            for slot in 'BC':
                join(pages[slot], invitation, slot)
            if mode == 'empty-room':
                stage = 'start A before emptying room'
                choose_file(a, browsers['A'], work / 'profile-A', files['A'])
                start('A')

                def working_checkpoint():
                    indexes = [entry['index'] for entry in opfs(a, room)]
                    return indexes if len(indexes) >= 3 else None

                saved = wait(a, working_checkpoint, 'A saved at least one working block')

                def resume():
                    stage_start = time.time()
                    output = work / 'resumed' / files['A'].name
                    output.parent.mkdir()
                    choose_file(a, browsers['A'], work / 'profile-A', output)
                    start('A')
                    hashes = save_and_hash({'A': a}, {'A': output}, expected)
                    resumed = [row for row in requests if row['started'] >= stage_start]
                    assert resumed and not any(covers(row, index) for row in resumed for index in saved)
                    return dict(retainedBlocks=saved, newRequests=len(resumed), independentSha256=hashes['A'])

                stage = 'database deadline and OPFS after restart'
                return verify_deadline(args, launch_app, app, a, b, c, origin, invitation, room, owner, versions, resume)
            for slot, page in pages.items():
                stage = f'system save dialog {slot}'
                choose_file(page, browsers[slot], work / f'profile-{slot}', files[slot])
            stage = 'start transfer'
            start('A')
            first = wait(a, lambda: next((row for row in requests
                                         if row['browser'] == 'A' and not row['control']), None), 'A HTTP work')
            if mode.startswith('corrupt-'):
                knobs['block'] = first['start'] // BLOCK
                a.evaluate("""([block, hold]) => Object.assign(recoveryWire, {target: block, hold: [hold], flip: [0]})""",
                           [knobs['block'], 0 if mode == 'corrupt-peer' else 1])
                if mode == 'corrupt-peer':
                    c.evaluate('(block) => Object.assign(recoveryWire, {target: block, hold: [-1]})', knobs['block'])
            start('B')
            start('C')

            if mode == 'expiry':
                stage = 'expire B and observe reassignment'
                first_b = wait(b, lambda: next((row for row in requests if row['browser'] == 'B'
                               and not row['control']), None), 'B HTTP work')
                outbound = first_b['start'] // BLOCK
                b.evaluate('(block) => Object.assign(recoveryWire, {target: block, hold: [-1, 0]})', outbound)
                knobs['expired'] = True
                denied = wait(b, lambda: next((row for row in requests if row['status'] == 403), None), 'B HTTP 403')
                expect(b.get_by_role('alert')).to_contain_text('HTTP 403')
                paused = opfs(b, room)
                b.evaluate('recoveryWire.release()')
                sent = wait(b, lambda: receipt(a, outbound, 'B') or receipt(c, outbound, 'B'),
                            'B did not send a block via WebRTC while expired')
                replacement = wait(b, lambda: next((row for row in requests if row['browser'] != 'B' and
                                  row['started'] > denied['started'] and covers(row, denied['start'] // BLOCK)), None),
                                   'B range was not reassigned')
                continued = wait(b, lambda: receipt(b, denied['start'] // BLOCK, replacement['browser']),
                                 'B did not receive reassigned block via WebRTC')
                stage = 'renew B source'
                b.locator('[name=source]').fill(direct_url('D'))
                b.get_by_role('button', name='Проверить новую ссылку').click()
                resumed = wait(b, lambda: next((row for row in requests if row['link'] == 'fresh'
                              and not row['control'] and row['status'] == 206), None), 'B fresh HTTP work')
                details = dict(denied=denied, reassigned=replacement, receivedWhileExpired=continued,
                               sentWhileExpired=sent, opfsOnExpiry=paused, resumed=resumed)
                assert all(item in opfs(b, room) for item in paused)
            elif mode in ('resume-tab', 'resume-new-link'):
                stage = 'close B mid-block and rejoin in its profile'
                active = wait(b, lambda: next((row for row in requests if row['browser'] == 'B' and not row['control']
                              and row['finished'] is None and BLOCK + 256 * 1024 < row['sent'] < BLOCK * 2), None),
                              'B did not partially receive a second block')
                stored = opfs(b, room)
                interrupted = active['start'] // BLOCK + 1
                assert any(item['index'] == interrupted - 1 for item in stored)
                assert all(item['index'] != interrupted for item in stored)
                context = b.context
                b = context.new_page()
                reset = time.time()
                pages['B'].close()
                pages['B'] = b
                expect(a.get_by_role('region', name='Участники комнаты').get_by_text('B', exact=True)).to_have_count(0)
                join(b, invitation, 'B')
                files['B'] = work / 'B' / 'reopened' / 'swarm-download.bin'
                files['B'].parent.mkdir()
                choose_file(b, browsers['B'], work / 'profile-B', files['B'])
                b.on('response', lambda response: browser_http.append(dict(
                    browser='B', status=response.status, contentRange=response.headers.get('content-range')))
                    if response.url.startswith(f'http://127.0.0.1:{server.server_port}/') else None)
                start('B', 'D' if mode == 'resume-new-link' else None)
                details = dict(interrupted=active, interruptedBlock=interrupted, beforeClose=stored, reopenedAt=reset)
            elif mode == 'restart-missing':
                stage = 'restart with B absent and measure reservation timeout'
                missing = wait(b, lambda: next((row for row in requests if row['browser'] == 'B' and not row['control']
                               and row['finished'] is None and 0 < row['sent'] < MIB), None),
                               'B has no partially received working block')
                gap = missing['start'] // BLOCK
                assert all(item['index'] != gap for item in opfs(b, room))
                app.kill()
                app.wait()
                for page in pages.values():
                    expect(page.get_by_test_id('coordinator-offline')).to_be_visible()
                pages.pop('B').close()
                restarting = time.time()
                app = launch_app()
                for page in pages.values():
                    expect(page.get_by_test_id('coordinator-offline')).to_have_count(0, timeout=30_000)
                    expect(page.get_by_role('region', name='Участники комнаты').locator('.counter')).to_have_text('2')
                first_resume = min(resume_at.values())
                reassigned = wait(a, lambda: next((row for row in requests if row['browser'] != 'B'
                                  and row['started'] >= restarting and covers(row, gap)), None),
                                  'missing B range was not reassigned', seconds=45)
                delay = reassigned['started'] - first_resume
                assert 29.5 <= delay <= 34, f'unexpected assignment delay {delay:.3f} s'
                details = dict(missingRange=missing, interruptedBlock=gap, firstResume=first_resume,
                               waitSeconds=delay, reassigned=reassigned)
            elif mode == 'restart':
                stage = 'stop coordinator during active HTTP and WebRTC'
                wait(b, lambda: all(page.get_by_test_id('peer-receipt').count() for page in pages.values()),
                     'not all clients exchanged data before stopping')
                active = wait(a, lambda: next((row for row in requests if not row['control'] and row['finished'] is None
                              and row['end'] - row['start'] + 1 >= 3 * BLOCK and 0 < row['sent'] < MIB), None),
                              'no newly started long HTTP request')
                donor = active['browser']
                index = active['start'] // BLOCK
                knobs['holdRange'] = (donor, active['start'], active['end'])
                assert covers(active, index)
                assert all(item['index'] != index for item in opfs(pages[donor], room))
                app.kill()
                app.wait()
                stopped = time.time()
                for page in pages.values():
                    expect(page.get_by_test_id('coordinator-offline')).to_be_visible()
                before_restart = wait(a, lambda: next((entry for role, page in pages.items() if role != donor
                                      and (entry := receipt(page, index, donor))), None), 'no new DataChannel receipt offline')
                observed_at = time.time()
                assert any(item['index'] == index for item in opfs(pages[donor], room))
                try:
                    with urlopen(origin + '/health/live', timeout=.25):
                        raise AssertionError('Coordinator still reachable')
                except OSError:
                    pass
                pages_before = {role: page.evaluate('performance.timeOrigin') for role, page in pages.items()}
                server_ranges.clear()
                restarting = time.time()
                app = launch_app()
                for page in pages.values():
                    expect(page.get_by_test_id('coordinator-offline')).to_have_count(0, timeout=30_000)
                    expect(page.get_by_role('region', name='Участники комнаты').locator('.counter')).to_have_text('3')
                assert pages_before == {role: page.evaluate('performance.timeOrigin') for role, page in pages.items()}
                in_flight = [row for row in requests if row['started'] < stopped
                             and (row['finished'] is None or row['finished'] > restarting)
                             and not row['control']]
                assert in_flight, 'no pre-existing range survived server restart'
                assert all(resync.values()), 'not every client reported saved work'
                assert any(state['range'] for states in resync.values() for state in states), 'no active range reported'
                assert index in resync[donor][0]['saved'], 'offline checkpoint not reported on resume'
                restored = [state['range'] for states in resync.values() for state in states if state['range']]
                reconciled = [dict(firstBlock=lease['firstBlock'], endBlock=lease['endBlock']) for lease in server_ranges
                              if any(active['id'] == lease['id'] and active['nextBlock'] == lease['firstBlock']
                                     and active['endBlock'] == lease['endBlock'] for active in restored)]
                assert reconciled, 'coordinator did not preserve the lease and its next block'
                across_restart.set()
                details = dict(stopped=stopped, restarting=restarting, offlineReceiptAt=observed_at,
                               offlineReceipt=before_restart,
                               activeAtStop=active, activeAcrossRestart=in_flight, reportedWork=resync,
                               reconciledRanges=list({tuple(item.items()): item for item in reconciled}.values()),
                               rejoinedWithoutReload=True)
            else:
                stage = 'transmit corrupted DataChannel block'
                index = knobs['block']
                if mode == 'corrupt-peer':
                    wait(c, lambda: receipt(c, index, 'A'), 'C did not store the valid copy')
                    a.evaluate('recoveryWire.release()')
                flipped = wait(a, lambda: a.evaluate('recoveryWire.sent.find(frame => frame.flip)'), 'no frame mutation')
                with source.open('rb') as original:
                    original.seek(index * BLOCK)
                    assert hashlib.sha256(original.read(BLOCK)).hexdigest() == flipped['sha256']
                wait(a, lambda: a.evaluate('(index) => recoveryWire.incoming.some(frame => '
                                           'frame.type === "reject" && frame.index === index)', index),
                     'receiver did not reject mutated DataChannel bytes')
                if mode == 'corrupt-peer':
                    c.evaluate('recoveryWire.release()')
                stage = 'verify alternate source and preserved blocks'
                saved_before = opfs(b, room)
                details = dict(block=index, frame=flipped, opfsAfterFirstRejection=saved_before)
                if mode == 'corrupt-peer':
                    details['alternate'] = wait(b, lambda: receipt(b, index, 'C'), 'alternate P2P copy missing')
                    assert not any(row['browser'] == 'B' and covers(row, index) for row in requests)
                else:
                    retry = wait(b, lambda: next((row for row in requests if row['browser'] == 'B'
                                 and row['start'] == index * BLOCK and row['end'] == (index + 1) * BLOCK - 1), None),
                                 'HTTP Range retry missing')
                    details['retry'] = retry
                    if mode == 'corrupt-terminal':
                        error = b.get_by_test_id('block-integrity-error')
                        expect(error).to_be_visible()
                        assert error.get_attribute('data-attempts') == '2'
                        details['visibleError'] = error.inner_text()
                        details['attempts'] = int(error.get_attribute('data-attempts'))
                    else:
                        wait(b, lambda: any(item['index'] == index and item['source'] == 'HTTP'
                             for item in opfs(b, room)), 'HTTP retry not committed')
                    a.evaluate('recoveryWire.release()')
                assert all(item in opfs(b, room) for item in saved_before)

            stage = 'independent export hashes'
            successful = {slot: page for slot, page in pages.items() if slot != 'B' or mode != 'corrupt-terminal'}
            hashes = save_and_hash(successful, files, expected)
            if mode in ('resume-tab', 'resume-new-link'):
                assert all(item in opfs(b, room) for item in stored)
                previous = {item['index'] for item in stored}
                controls = [row for row in requests if row['browser'] == 'B' and row['started'] >= reset and row['control']]
                if mode == 'resume-new-link':
                    assert len(controls) == 2 and all(row['status'] == 206 and row['link'] == 'fresh' for row in controls)
                else:
                    assert not controls
                repeated = [row for row in requests if row['browser'] == 'B' and row['started'] >= reset
                            and (mode == 'resume-tab' or not row['control'])
                            and any(covers(row, index) for index in previous)]
                assert not repeated, 'B repeated an already committed range outside source verification'
                assert not any(row['index'] in previous for row in receive_evidence(b))
                filled = next(item for item in opfs(b, room) if item['index'] == interrupted)
                details.update(afterReturn=opfs(b, room), filledGap=filled, repeatedHttp=repeated, controlHttp=controls)
            if mode == 'restart':
                repeated = duplicate_bytes([row for row in requests if not row['control']])
                assert repeated == 0, 'working HTTP bytes were fetched again'
                details['repeatedWorkingHttpBytes'] = repeated
            if mode == 'corrupt-terminal':
                wait(b, lambda: len(opfs(b, room)) == (source.stat().st_size - 1) // BLOCK,
                     'B did not retain all other blocks')
                assert not any(item['index'] == knobs['block'] for item in opfs(b, room))
                assert sum(row['browser'] == 'B' and covers(row, knobs['block']) for row in requests) == 1
                assert a.evaluate('recoveryWire.sent.filter(frame => frame.flip).length') == 1
                assert files['B'].stat().st_size == 0
                details['retainedBlocks'] = len(opfs(b, room))
                details['unverifiedOutputBytes'] = files['B'].stat().st_size
            http_headers = [(row['browser'], row['status'], row['contentRange']) for row in requests]
            observed_headers = [(row['browser'], row['status'], row['contentRange']) for row in browser_http]
            assert Counter(http_headers) == Counter(observed_headers), 'browser and source HTTP logs disagree'
            return dict(mode=mode, windows=platform.platform(), browsers=versions, size=source.stat().st_size,
                        expectedSha256=expected, savedSha256=hashes, details=details,
                        http=requests, browserHttp=browser_http,
                        peerReceipts={slot: receive_evidence(page) for slot, page in pages.items()})
        except Exception as error:
            for slot, page in pages.items():
                with suppress(Exception):
                    for message in page.get_by_role('alert').all_text_contents():
                        if 'http://' not in message and 'https://' not in message:
                            print(f'{slot}: {message}', file=sys.stderr)
            detail = str(error) if isinstance(error, AssertionError) else ''
            if 'http://' in detail or 'https://' in detail:
                detail = ''
            raise RuntimeError(f'{mode}, {stage}: {type(error).__name__} {detail}') from None


def main():
    if not __debug__:
        raise SystemExit('Run without -O to enable verification checks.')
    parser = argparse.ArgumentParser(description=__doc__)
    for slot in 'abc':
        parser.add_argument(f'--browser-{slot}', type=Path, required=True)
    parser.add_argument('--mode', choices=['resume-tab', 'resume-new-link', 'restart', 'restart-missing', 'empty-room', 'expiry',
                                          'corrupt-peer', 'corrupt-http', 'corrupt-terminal'], required=True)
    parser.add_argument('--port', type=int, default=55100)
    parser.add_argument('--postgres-port', type=int, default=55432)
    parser.add_argument('--settings', type=Path)
    parser.add_argument('--postgres-container', default='swarm-recovery-pg')
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    local = Path(__file__).resolve().parent / '.local'
    local.mkdir(exist_ok=True)
    if args.evidence.exists():
        raise SystemExit('Choose a new evidence path.')
    with tempfile.TemporaryDirectory(dir=local, prefix='recovery-', ignore_cleanup_errors=True) as directory:
        evidence = trial(args, args.mode, Path(directory))
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if args.mode == 'empty-room':
        print('empty-room: verified room deadlines and the resumed export')
    else:
        print(f'{args.mode}: verified {len(evidence.get("savedSha256", {}))} exported files')


if __name__ == '__main__':
    main()
