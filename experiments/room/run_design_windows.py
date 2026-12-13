"""Run from the repository root after building the client. Only the local static build is served."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

from playwright.sync_api import expect, sync_playwright


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


# Count real WebGL point draws, not display refresh callbacks.
DRAW_COUNT = """() => {
    window.frames = 0;
    const native = WebGLRenderingContext.prototype.drawArrays;
    WebGLRenderingContext.prototype.drawArrays = function(...args) {
        const value = native.apply(this, args);
        if (this.canvas.id === 'field' && args[0] === this.POINTS) window.frames++;
        return value;
    };
}"""


def exercise(browser, url, width, height, output):
    page = browser.new_page(viewport=dict(width=width, height=height))
    page.set_default_timeout(8000)
    page.add_init_script('(' + DRAW_COUNT + ')()')
    errors = []
    requests = []
    page.on('pageerror', lambda error: errors.append(error.name))
    page.on('request', lambda request: requests.append(request.resource_type))
    page.goto(url)
    page.wait_for_function('frames > 1')

    def shot(name):
        page.wait_for_timeout(350)
        assert page.evaluate('document.documentElement.scrollWidth') == width
        page.screenshot(path=output / f'{width}-{name}.png')

    shot('home')
    node = page.locator('#peaks button').nth(1)
    node.click()
    expect(node).to_have_attribute('aria-pressed', 'true')
    page.keyboard.press('Escape')
    expect(node).to_have_attribute('aria-pressed', 'false')
    page.locator('#freeze').click()
    start = page.evaluate('frames')
    page.wait_for_timeout(200)
    assert page.evaluate('frames') == start
    page.locator('#freeze').click()
    page.locator('#profile').click()
    page.locator('#profileList button').first.click()
    page.locator('dialog[open] button').last.click()
    page.locator('#day').click()
    page.locator('.hdrKey').click()
    page.locator('dialog [data-range=hdr]').click()
    page.locator('#hdrLevel').press('End')
    page.keyboard.press('Escape')
    page.reload()
    expect(page.locator('#hdrLevel')).to_have_value('100')
    expect(page.locator('footer [data-range=hdr]')).to_have_attribute('aria-pressed', 'true')
    page.wait_for_function("document.querySelector('#rangeNow').textContent.includes(' · ')")
    label = page.locator('#rangeNow').text_content()
    cookie = next(c for c in page.context.cookies() if c['name'] == 'swarm_display_v1')
    assert cookie['value'] == 'hdr.100' and cookie['path'] == '/' and cookie['sameSite'] == 'Lax'
    page.mouse.click(width * .69, height * .48)
    fps = page.evaluate("""async() => {
        const first=frames, t=performance.now();
        await new Promise(resolve=>setTimeout(resolve,1500));
        return Math.round(1000*(frames-first)/(performance.now()-t));
    }""")
    page.locator('.calls .primary').click()
    page.locator('#skip').wait_for()
    page.locator('#skip').click()
    page.wait_for_timeout(450)
    shot('demo')
    page.locator('#mine').click()
    page.locator('#reset').click()
    page.locator('#jump').click()
    expect(page.locator('#count')).to_contain_text('10')
    page.locator('#relay').click()
    expect(page.locator('#relay')).to_have_attribute('aria-checked','false')
    page.locator('#theme').click()
    page.locator('#pause').click()
    page.locator('#home').click()
    page.locator('.calls .own').click()
    shot('create')
    page.locator('input[name=name]').fill('Проверка')
    page.locator('.hdrKey').click()
    page.locator('dialog [data-range=sdr]').click()
    page.keyboard.press('Escape')
    page.goto(url+'#bad')
    expect(page.get_by_role('heading', name="Приглашение недействительно")).to_be_visible()
    page.emulate_media(reduced_motion='reduce')
    page.goto(url)
    expect(page.locator('#freeze')).to_have_attribute('aria-label','Включить анимацию')
    assert not errors, errors[:2]
    assert not set(requests).intersection({'fetch','xhr','websocket'})
    page.context.close()
    return dict(viewport=[width,height], output=label, landingWebglFps=fps, cookie=cookie['value'])


def main():
    root = Path(__file__).resolve().parents[2]
    handler = partial(Quiet, directory=root / 'src/client/dist')
    with ThreadingHTTPServer(('127.0.0.1',0), handler) as server, sync_playwright() as suite:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/'
        for channel in ['msedge','chrome']:
            output = root / 'experiments/room/.local/design' / channel
            output.mkdir(exist_ok=True, parents=True)
            browser = suite.chromium.launch(channel=channel,headless=True)
            for width,height in [(1366,768),(390,844)]:
                result = exercise(browser, url, width, height, output)
                result.update(browser=channel, version=browser.version)
                print(json.dumps(result,ensure_ascii=False),flush=True)
            browser.close()
        server.shutdown()


if __name__ == '__main__':
    main()
