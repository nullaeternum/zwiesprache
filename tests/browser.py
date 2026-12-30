"""The real engine and a hidden Chrome (own empty profile) to press real keys in the reader."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
ROOT = Path(__file__).resolve().parent.parent
KEYS = {"Enter": (13, "\r"), " ": (32, " "), "Escape": (27, ""), "Tab": (9, ""), "ArrowRight": (39, ""), "ArrowLeft": (37, "")}


class Reader:
    """One engine with its own data folder, and one page showing it."""

    async def start(self):
        self.dir = tempfile.TemporaryDirectory(prefix="zwiesprache-ui-", ignore_cleanup_errors=True)
        self.data = Path(self.dir.name)
        env = {**os.environ, "ZW_DATA": str(self.data / "data"), "ZW_PORT": "0", "ZW_TOKEN": "tok",
               "ZW_STANDALONE": "1", "ZW_NETWORK": "::1"}     # the phones' door stays inside this Mac
        self.engine = subprocess.Popen([sys.executable, "-u", str(ROOT / "run_backend.py")], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        line = await asyncio.to_thread(self.engine.stdout.readline)
        self.url = f"http://127.0.0.1:{line.split()[1]}"
        self.http = aiohttp.ClientSession(headers={"X-ZW-Token": "tok"})
        profile = self.data / "chrome"
        self.chrome = subprocess.Popen(
            [str(CHROME), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}", "--no-first-run",
             "--mute-audio", "--window-size=1280,860", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = profile / "DevToolsActivePort"
        for _ in range(200):
            if port_file.exists() and port_file.read_text().count("\n"):
                break
            await asyncio.sleep(0.05)
        port = port_file.read_text().split()[0]
        async with self.http.get(f"http://127.0.0.1:{port}/json") as r:
            page = next(t for t in await r.json(content_type=None) if t["type"] == "page")
        self.ws = await self.http.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0)
        self.n = 0

    async def stop(self):
        await self.ws.close()
        await self.http.close()
        for p in (self.chrome, self.engine):
            p.terminate()
            await asyncio.to_thread(p.wait)
        self.engine.stdout.close()
        self.dir.cleanup()

    async def cdp(self, method, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        while True:
            m = json.loads((await self.ws.receive()).data)
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(m["error"])
                return m["result"]

    async def api(self, path, body=None, method=None):
        async with self.http.request(method or ("POST" if body is not None else "GET"), self.url + path, json=body) as r:
            return await r.json()

    async def js(self, code):
        r = await self.cdp("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"]["exception"].get("description"))
        return r["result"].get("value")

    async def until(self, code, what=None):
        for _ in range(100):
            if await self.js(f"!!({code})"):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"never happened: {what or code}")

    async def open(self):
        await self.cdp("Page.navigate", url=self.url + "/?t=tok")
        await self.until("typeof S !== 'undefined' && S.settings.theme && (document.querySelector('#shelf .tome, #shelf .empty') || S.chap)")

    async def key(self, key):
        code, text = KEYS.get(key, (ord(key.upper()[0]), key))
        for t in ("keyDown", "keyUp"):
            await self.cdp("Input.dispatchKeyEvent", type=t, key=key, windowsVirtualKeyCode=code,
                           **({"text": text} if text and t == "keyDown" else {}))

    async def click(self, x, y, times=1):
        for n in range(1, times + 1):
            for t in ("mousePressed", "mouseReleased"):
                await self.cdp("Input.dispatchMouseEvent", type=t, x=x, y=y, button="left", clickCount=n)

    async def click_on(self, selector):
        x, y = await self.js(f"(() => {{ const r = document.querySelector({selector!r}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
        await self.click(x, y)

    async def resize(self, w, h):
        await self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)

    async def become(self, w, h):
        """An iPhone or iPad of this size, on plain Wi-Fi: touch, and no wake lock because the page is not https."""
        await self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=2, mobile=True)
        await self.cdp("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)
        await self.cdp("Page.enable")
        await self.cdp("Page.addScriptToEvaluateOnNewDocument", source="delete Navigator.prototype.wakeLock")
        await self.open()

    async def offline(self, on):
        await self.cdp("Network.enable")
        await self.cdp("Network.emulateNetworkConditions", offline=on, latency=0, downloadThroughput=-1, uploadThroughput=-1)
