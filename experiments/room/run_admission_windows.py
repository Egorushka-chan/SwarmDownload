"""Verify room entry, source rejection, small files, and seeding after save."""

import argparse
import hashlib
import json
import os
import platform
import secrets
import subprocess
import tempfile
import threading
import traceback
from contextlib import ExitStack
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from run_ranges_windows import (
    BLOCK, MIB, OBSERVE, ROOT, archive, check_ready, choose_file, file_digest,
    open_profiles, origin_server,
)


def create_room(page, origin, owner, reference=None, test_key=False):
    page.goto(origin)
    page.get_by_role('button', name='Своя ссылка').first.click()
    page.locator('[name=name]').fill('A')
    key = page.locator('[name=key]')
    button = page.get_by_role('button', name='Создать комнату')
    invite = page.get_by_role('textbox', name='Ссылка-приглашение')
    errors = []
    if test_key:
        button.click()
        assert key.evaluate('(input) => input.validity.valueMissing')
        expect(invite).to_have_count(0)
        key.evaluate("input => input.removeAttribute('required')")
        for value in ('', secrets.token_hex(16)):
            key.fill(value)
            button.click()
            error = page.get_by_role('alert')
            expect(error).to_have_text('Неверный ключ владельца.')
            expect(button).to_be_enabled()
            expect(invite).to_have_count(0)
            errors.append(error.inner_text())
    if reference:
        page.locator('[name=reference]').fill(reference)
    key.fill(owner)
    button.click()
    expect(invite).to_be_visible()
    invitation = invite.input_value()
    assert owner not in invitation
    return invitation, errors


def join_room(page, owner_page, invitation, slot, test_name=False):
    page.goto(invitation)
    name = page.locator('[name=name]')
    enter = page.get_by_role('button', name='Войти в комнату')
    display_name = f'Участник {slot}'
    member = owner_page.get_by_role('region', name='Участники комнаты').locator('.peer').get_by_text(display_name, exact=True)
    if test_name:
        enter.click()
        assert name.evaluate('(input) => input.validity.valueMissing')
        expect(member).to_have_count(0)
    expect(page.locator('[name=key]')).to_have_count(0)
    name.fill(display_name)
    enter.click()
    expect(page.get_by_role('heading', name='Комната загрузки')).to_be_visible()
    expect(member).to_be_visible()


def start(page, slot, work, browser, file, url):
    choose_file(page, browser, work / f'profile-{slot}', file)
    page.locator('[name=source]').fill(url)
    page.evaluate(OBSERVE)
    page.get_by_role('button', name='Проверить место').click()
    page.get_by_role('button', name='Начать загрузку').click()


def source_endpoint(stack, source, origin, roles, rows, policy=None, label=None):
    tokens = {'/' + secrets.token_urlsafe(24): slot for slot in roles}
    handler = policy

    if label:
        def handler(path, role, first, last):
            conditions = policy(path, role, first, last) if policy else {}
            conditions['evidence'] = {'source': label}
            return conditions

    server = stack.enter_context(origin_server(source, origin, tokens, dict.fromkeys(roles, 6 * MIB),
                                               None, rows, handler))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return server.server_port, {slot: f'http://127.0.0.1:{server.server_port}{token}' for token, slot in tokens.items()}


def wait_saved(page):
    expect(page.get_by_role('status')).to_have_text('Файл сохранён', timeout=60_000)


def trial(args, root, app_origin, owner, kind):
    work = root / kind
    work.mkdir()
    fixture = work / 'file.zip'
    if kind in ('short', 'exact'):
        size = BLOCK // 4 if kind == 'short' else BLOCK
        fixture.write_bytes(bytes(range(256)) * (size // 256))
    else:
        archive(fixture, 24)
    expected = file_digest(fixture)
    rows, browser_http = [], []
    browsers = {slot: getattr(args, f'browser_{slot.lower()}') for slot in 'ABC'}
    files = {slot: work / slot / 'swarm-download.bin' for slot in browsers}
    for file in files.values():
        file.parent.mkdir()
    with ExitStack() as stack:
        if kind == 'mismatch':
            different = work / 'different-length.bin'
            different.write_bytes(fixture.read_bytes() + b'X')
            _, bad_size = source_endpoint(stack, different, app_origin, 'B', rows, label='different-length')
            _, bad_control = source_endpoint(
                stack, fixture, app_origin, 'C', rows,
                lambda _path, _role, first, _last: {'corrupt': first > 0}, label='changed-control')
            current_roles = 'A'
        else:
            current_roles = 'ABC'
        port, urls = source_endpoint(stack, fixture, app_origin, current_roles, rows)
        if kind == 'mismatch':
            urls |= bad_size | bad_control
        suite = stack.enter_context(sync_playwright())
        pages, versions = open_profiles(stack, suite, work, browsers, port, browser_http)
        tokens = [url.rsplit('/', 1)[-1] for url in urls.values()]
        frames = {'count': 0, 'leaks': 0}

        def verify_frame(frame):
            text = frame.decode('utf-8', errors='replace') if isinstance(frame, bytes) else frame
            frames['count'] += 1
            frames['leaks'] += sum(token in text for token in tokens)

        def inspect(socket):
            socket.on('framesent', verify_frame)
            socket.on('framereceived', verify_frame)

        for page in pages.values():
            page.on('websocket', inspect)
        a = pages['A']
        reference = '0' * 64 if kind == 'wrong-reference' else expected if kind == 'mismatch' else None
        invite, denied = create_room(a, app_origin, owner, reference, test_key=kind == 'seed')
        if kind == 'seed':
            join_room(pages['B'], a, invite, 'B', test_name=True)
        start(a, 'A', work, browsers['A'], files['A'], urls['A'])
        if kind == 'wrong-reference':
            expect(a.get_by_role('status')).to_have_text('Загрузка и обмен блоками', timeout=15_000)
        else:
            wait_saved(a)
        if kind == 'seed':
            expect(a.get_by_role('heading', name='Ожидается сверка копий')).to_be_visible()
            assert file_digest(files['A']) == expected

        for slot in 'BC':
            page = pages[slot]
            if kind != 'seed' or slot != 'B':
                join_room(page, a, invite, slot)
            start(page, slot, work, browsers[slot], files[slot], urls[slot])

        result = dict(kind=kind, size=fixture.stat().st_size, expectedSha256=expected, browsers=versions,
                      http=rows, browserHttp=browser_http)
        if kind in ('mismatch', 'wrong-reference'):
            errors = {}
            targets = 'BC' if kind == 'mismatch' else 'ABC'
            messages = {'B': 'Failed · Размер или SHA-256 первого блока не совпадает.',
                        'C': 'Failed · SHA-256 контрольного блока не совпадает.'}
            for slot in targets:
                message = (messages[slot] if kind == 'mismatch' else
                           f'Failed · SHA-256 собранного файла {expected} расходится с ожидаемым.')
                expect(pages[slot].get_by_role('alert')).to_have_text(message, timeout=60_000)
                assert files[slot].stat().st_size == 0
                errors[slot] = dict(message=message, outputBytes=0)
            if kind == 'mismatch':
                assert [row['start'] for row in rows if row['browser'] == 'B'] == [0]
                assert [row['start'] for row in rows if row['browser'] == 'C'] == [
                    0, next(row['start'] for row in rows if row['browser'] == 'A' and row['start'] > 0)]
                for slot in targets:
                    expect(a.get_by_role('region', name='Участники комнаты').locator('.peer').filter(
                        has_text=slot).get_by_text('Источник ожидает проверки')).to_be_visible()
            result['errors'] = errors
        else:
            digests = {}
            for slot, page in pages.items():
                wait_saved(page)
                expect(page.get_by_role('heading', name='Consistent')).to_be_visible()
                expect(page.get_by_test_id('file-digest')).to_have_text(expected)
                digests[slot] = file_digest(files[slot])
                assert digests[slot] == expected
            result['savedSha256'] = digests
            if kind in ('short', 'exact'):
                assert len(rows) == 3 and all(row['status'] == 206 and row['start'] == 0 and
                    row['end'] == result['size'] - 1 and row['sent'] == result['size'] for row in rows)
            else:
                a_saved = a.evaluate('testTimeline.saved')
                b_received = pages['B'].evaluate('Object.values(testTimeline.receipts)')
                receipt = next(row for row in b_received if row['sender'] == 'A' and row['received'] > a_saved)
                with fixture.open('rb') as original:
                    original.seek(receipt['start'])
                    assert hashlib.sha256(original.read(receipt['end'] - receipt['start'] + 1)).hexdigest() == receipt['sha256']
                assert all(row['control'] for row in rows if row['browser'] == 'B')
                result.update(deniedOwnerKeys=denied, blankNameBlocked=True, keyAbsentFromInvitation=True,
                              displayedNames=['A', 'Участник B', 'Участник C'], savedBeforeReceiptSeconds=round(
                                  (receipt.pop('received') - a_saved) / 1000, 3), receipt=receipt)
        assert frames['count'] > 0 and frames['leaks'] == 0
        assert not any(token in (root / 'app.log').read_text(encoding='utf-8', errors='replace') for token in tokens)
        result['privacy'] = dict(signalRFrames=frames['count'], personalTokensInSignalROrApplicationLog=0)
        return result


def main():
    if not __debug__:
        raise SystemExit('Run without -O to enable verification checks.')
    parser = argparse.ArgumentParser(description=__doc__)
    for slot in 'abc':
        parser.add_argument(f'--browser-{slot}', type=Path, required=True)
    parser.add_argument('--port', type=int, default=55100)
    parser.add_argument('--postgres-port', type=int, default=55432)
    parser.add_argument('--settings', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    kinds = ('seed', 'short', 'exact', 'mismatch', 'wrong-reference')
    parser.add_argument('--case', choices=kinds, action='append')
    args = parser.parse_args()
    if args.evidence.exists():
        parser.error('Choose a new evidence path')
    app_origin = f'http://127.0.0.1:{args.port}'
    settings = json.loads(args.settings.read_text(encoding='utf-8-sig'))
    owner = secrets.token_hex(24)
    env = os.environ | {
        'ASPNETCORE_ENVIRONMENT': 'Production', 'Rooms__OwnerKey': owner, 'PGPASSWORD': settings['postgres'],
        'ConnectionStrings__Postgres': f'Host=127.0.0.1;Port={args.postgres_port};Database=swarmdownload;Username=swarmdownload',
    }
    local = Path(__file__).resolve().parent / '.local'
    result = {'windows': platform.platform(), 'cases': [], 'complete': False}
    with tempfile.TemporaryDirectory(dir=local, prefix='admission-', ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        with (root / 'app.log').open('wb') as log:
            app = subprocess.Popen(
                ['dotnet', str(ROOT / 'src/SwarmDownload.Server/bin/Debug/net10.0/SwarmDownload.Server.dll'),
                 '--urls', app_origin, '--webroot', str(ROOT / 'src/client/dist')], cwd=ROOT, env=env,
                stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                check_ready(app_origin, app)
                for kind in args.case or kinds:
                    try:
                        result['cases'].append(trial(args, root, app_origin, owner, kind))
                        args.evidence.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                        print(f'{kind}: passed', flush=True)
                    except Exception as error:
                        line = next(frame.lineno for frame in reversed(traceback.extract_tb(error.__traceback__))
                                    if Path(frame.filename).name == Path(__file__).name)
                        raise RuntimeError(f'{kind}: {type(error).__name__} at line {line}') from None
            finally:
                app.terminate()
                app.wait()
    result['complete'] = True
    args.evidence.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
