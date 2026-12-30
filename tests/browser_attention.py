"""Offline browser check. Serve real routes in memory. Stub all broker data."""
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect


def main(root):
    os.environ["ALPACA_DESK_HOME"] = root
    from atrade import server, attention
    server.orders.current_mode = lambda: "paper"
    from scripts import attention as cli

    cli.install()
    cli.CACHE.mkdir()
    cli.save(cli.CACHE / "SPY.json", cli.demo_data("SPY", attention.today_utc()))
    manifest = Path(root) / "scanners" / "crowd-attention" / "plugin.yaml"
    with manifest.open("a") as f:
        f.write('description: <img src=x onerror="window.injected=1">\n')
    client = TestClient(server.app)
    errors, scans, forbidden = [], [], []

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.netloc != "desk.test":
            forbidden.append(path)
            return route.abort()
        if path.startswith("/api/scanners/"):
            scans.append(request.post_data_json)
        elif request.method != "GET" and not path.startswith("/api/plugins/"):
            forbidden.append(path)
            return route.abort()
        fixtures = {"/api/session": {"mode":"paper","paper":True,"key":"mock"},
                    "/api/clock": {}, "/api/account": {}, "/api/expirations": [], "/api/symbols": []}
        if path in fixtures:
            return route.fulfill(json=fixtures[path])
        if not (path in {"/", "/api/gates", "/api/strategies"}
                or path.startswith(("/static/", "/api/plugins", "/api/scanners/"))):
            forbidden.append(path)
            return route.abort()
        response = client.request(request.method, path, content=request.post_data,
                                  headers={"content-type": "application/json"})
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers["content-type"])

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"), headless=True)
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/*", serve)
        page.goto("http://desk.test/")
        panel = page.locator("#chainScreens")
        expect(panel).to_be_hidden()
        page.click('[data-view="plugins"]')
        page.get_by_text("Enable scanner", exact=True).click()
        expect(page.get_by_text("Disable scanner", exact=True)).to_be_visible()
        assert not page.evaluate("window.injected") and not page.locator("#plugBox img").count()
        page.click('[data-view="trade"]')
        expect(panel).to_be_visible()
        assert not scans
        page.click("#scanBtn")
        for value in ("DEMO", "SPY", "30 distinct authors", "3.00×", "Mood 72/100", "Attention spike"):
            expect(panel).to_contain_text(value)
        page.fill("#symIn", "AAPL")
        page.press("#symIn", "Enter")
        expect(page.locator("#screenResults")).to_be_empty()
        page.click("#scanBtn")
        expect(panel).to_contain_text("AAPL · No valid snapshot")
        page.click('[data-view="plugins"]')
        page.get_by_text("Disable scanner", exact=True).click()
        expect(page.get_by_text("Enable scanner", exact=True)).to_be_visible()
        page.click('[data-view="trade"]')
        expect(panel).to_be_hidden()
        assert scans == [{"symbol": "SPY"}, {"symbol": "AAPL"}], scans
        assert not errors and not forbidden, (errors, forbidden)
        print("PASS", browser.version, "opt-in, literal metadata, panel, symbol reset, unavailable, disable")
        browser.close()
    client.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(tmp)
