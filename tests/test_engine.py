import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from aiohttp import ClientConnectionError, ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from backend import backup, server, tts
from backend.db import DB, DEFAULT_SETTINGS
from backend.paths import AUDIO, BOOKS, DB_PATH, SUPPORT

BOOK = {"title": "Probe", "author": None, "format": "epub", "lang": "de", "chapters": [
    {"title": "Eins", "paras": [{"k": "h", "t": "Eins"}, {"k": "p", "t": "Wir gehen nach Hause."}]}]}
BID = "0123456789abcdef"


class Engine(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for f in SUPPORT.glob("library.db*"):
            f.unlink()
        (BOOKS / BID).mkdir(parents=True, exist_ok=True)
        (BOOKS / BID / "book.json").write_text(json.dumps(BOOK))
        self.app = server.App("tok")
        self.app.db.add_book({"id": BID, "title": "Probe", "format": "epub", "n_chapters": 1, "n_paras": 2})
        self.c = TestClient(TestServer(self.app.build()), headers={"X-ZW-Token": "tok"})
        await self.c.start_server()

    async def asyncTearDown(self):
        await self.c.close()
        self.app.db.c.close()

    async def post(self, path, body):
        r = await self.c.post(path, json=body)
        return r.status, await r.json() if r.content_type == "application/json" else None

    async def words(self):
        return (await (await self.c.get("/api/words")).json())["words"]


class Words(Engine):
    PRESS = {"word": "Hause", "lang": "de", "sentence": "Wir gehen nach Hause.", "sentence_tr": "We are going home.",
             "book_id": BID, "book_title": "Probe", "chapter": 0, "para": 1}

    async def test_a_pressed_word_is_saved_with_its_sentence_and_nothing_else(self):
        status, r = await self.post("/api/words", self.PRESS)
        self.assertEqual((status, r["existed"]), (200, False))
        w = (await self.words())[0]
        self.assertEqual((w["word"], w["sentence"], w["sentence_tr"]), ("Hause", "Wir gehen nach Hause.", "We are going home."))
        self.assertFalse({"data", "definition", "translation"} & set(w))

    async def test_pressing_it_again_keeps_the_first_sentence(self):
        await self.post("/api/words", self.PRESS)
        _, r = await self.post("/api/words", {**self.PRESS, "sentence": "Zu Hause ist es still."})
        self.assertTrue(r["existed"])
        self.assertEqual([w["sentence"] for w in await self.words()], ["Wir gehen nach Hause."])

    async def test_a_known_word_is_not_underlined_in_any_form_and_can_be_unmarked(self):
        await self.post("/api/settings", {"knownLevel": 0})
        await self.post("/api/words", {**self.PRESS, "word": "Träumen"})
        rare = lambda m: m["marks"]["Traum"]["rare"]
        self.assertTrue(rare((await self.post("/api/marks", {"words": ["Traum"]}))[1]))
        await self.post("/api/known", {"word": "Träumen", "known": True})
        self.assertFalse(rare((await self.post("/api/marks", {"words": ["Traum"]}))[1]))
        self.assertTrue((await self.words())[0]["known"])
        await self.post("/api/known", {"word": "Träumen", "known": False})
        self.assertFalse((await self.words())[0]["known"])

    async def test_a_grade_returns_the_next_intervals(self):
        _, r = await self.post("/api/words", self.PRESS)
        _, g = await self.post(f"/api/words/{r['id']}/review", {"grade": 2})
        self.assertEqual(g["intervals"], ["10 min", "2 d", "4 d", "7 d"])


class EarlyVersions(Engine):
    async def test_their_settings_are_gone(self):
        s = await (await self.c.get("/api/settings")).json()
        self.assertFalse({"model", "lookupModel", "keepAlive", "prefetchPages"} & set(s))


class SettingsTool(unittest.TestCase):
    def test_it_changes_valid_settings_only_and_keeps_the_pairing_code_to_itself(self):
        with tempfile.TemporaryDirectory() as d:
            db = DB(Path(d) / "library.db")
            db.update_settings({"phoneToken": "secret-code"})
            db.c.close()
            run = lambda *a: subprocess.run([sys.executable, "tools/settings.py", *a], env={**os.environ, "ZW_DATA": d},
                                            cwd=Path(__file__).parent.parent, capture_output=True, text=True)
            self.assertEqual(run("fontSize", "22").returncode, 0)
            self.assertEqual(run("markRare", "False").returncode, 0)
            for bad in (("fontSize", "900"), ("aiProvider", "skynet"), ("phoneAccess", "true"), ("phoneToken", "x"), ("nonsense", "1")):
                self.assertNotEqual(run(*bad).returncode, 0, bad)
            shown = run().stdout
            self.assertRegex(shown, r"fontSize +22 +15 to 30")
            self.assertRegex(shown, r"markRare +false")
            self.assertNotIn("secret-code", shown)


class OldLibrary(unittest.TestCase):
    def test_opening_it_clears_leftovers_and_keeps_every_translation(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "library.db"
            c = sqlite3.connect(f)
            c.executescript("""
              CREATE TABLE lookups(key TEXT PRIMARY KEY, word TEXT, lang TEXT, model TEXT, data TEXT, created REAL);
              INSERT INTO lookups VALUES('k','w','de','gemma3:4b','{}',0);
              CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
              INSERT INTO settings VALUES('lookupModel','"gemma3:4b"'),('theme','"light"');
              CREATE TABLE translations(book_id TEXT, chapter INTEGER, para INTEGER, model TEXT, text TEXT, created REAL,
                PRIMARY KEY(book_id, chapter, para));
              INSERT INTO translations VALUES('b',0,1,'claude-haiku-5-5','one',0),('b',0,2,'translategemma:4b','two',0);
            """)
            c.close()
            db = DB(f)
            self.assertEqual(db.q("SELECT name FROM sqlite_master WHERE name='lookups'"), [])
            self.assertEqual([r["key"] for r in db.q("SELECT key FROM settings")], ["theme"])
            self.assertEqual(db.translations_for("b", 0), {1: "one", 2: "two"})
            db.c.close()


class Settings(Engine):
    async def test_invalid_values_are_not_saved(self):
        bad = {"knownLevel": "abc", "theme": "purple", "fontSize": 900, "showTranslation": "yes", "order": None, "pausePara": True}
        await self.post("/api/settings", {**bad, "layout": "side"})
        s = await (await self.c.get("/api/settings")).json()
        self.assertEqual({k: s[k] for k in bad}, {k: DEFAULT_SETTINGS[k] for k in bad})
        self.assertEqual(s["layout"], "side")
        self.assertEqual((await self.post("/api/marks", {"words": ["Hause"]}))[0], 200)

    async def test_a_bad_value_already_stored_falls_back_to_the_default(self):
        self.app.db.x("INSERT INTO settings VALUES('knownLevel', '\"abc\"')")
        self.assertEqual((await self.post("/api/marks", {"words": ["Hause"]}))[0], 200)


class Phone(Engine):
    """An iPhone or iPad on the same Wi-Fi."""
    async def asyncSetUp(self):
        for name in ("keep_mac_awake", "stay_reachable"):       # they start macOS's caffeinate
            p = mock.patch.object(server.App, name)
            p.start()
            self.addCleanup(p.stop)
        await super().asyncSetUp()
        await self.post("/api/phone", {"enabled": True})
        self.code = self.app.phone["token"]

    async def ask(self, address, path="/api/library", code=None, host="mac.local:47800"):
        with mock.patch.object(web.BaseRequest, "remote", address):
            r = await self.c.get(path, headers={"X-ZW-Token": code or self.code, "Host": host})
            return r.status

    async def test_a_paired_device_on_the_same_network_gets_in(self):
        for address in ("192.168.5.20", "10.0.0.7", "172.20.10.2"):
            self.assertEqual(await self.ask(address), 200, address)
        self.assertEqual(await self.ask("192.168.5.20", "/"), 200)

    async def test_the_wrong_code_does_not(self):
        self.assertEqual(await self.ask("192.168.5.20", code="guess"), 401)
        self.assertEqual(await self.ask("192.168.5.20", code="tok"), 401)            # the Mac window's own code

    async def test_nobody_from_outside_the_network_gets_in(self):
        for address in ("8.8.8.8", "100.101.102.103", None):                         # the internet, Tailscale, unknown
            self.assertEqual(await self.ask(address), 403, address)
        self.assertEqual(await self.ask("127.0.0.1", host="zwiesprache.example.ts.net"), 403)     # through a tunnel

    async def test_away_from_home_only_tailscale_gets_in_and_only_with_the_code(self):
        await self.post("/api/phone", {"away": True})
        self.assertEqual(await self.ask("100.101.102.103"), 200)
        self.assertEqual(await self.ask("100.101.102.103", code="guess"), 401)
        for address in ("8.8.8.8", "100.128.0.1", None):
            self.assertEqual(await self.ask(address), 403, address)
        await self.post("/api/phone", {"away": False})
        self.assertEqual(await self.ask("100.101.102.103"), 403)

    async def test_a_device_cannot_change_the_pairing(self):
        self.assertEqual(await self.ask("192.168.5.20", "/api/phone"), 403)

    async def test_a_new_code_and_switching_off_lock_it_out(self):
        await self.post("/api/phone", {"newToken": True})
        self.assertEqual(await self.ask("192.168.5.20"), 401)
        await self.post("/api/phone", {"enabled": False})
        self.assertEqual(await self.ask("192.168.5.20", code=self.app.phone["token"]), 403)

    async def test_a_page_that_is_open_is_cut_off_too(self):
        for change in ({"newToken": True}, {"enabled": False}):
            with self.subTest(change=change):
                await self.post("/api/phone", {"enabled": True})
                mac = await self.c.get("/api/events", headers={"X-ZW-Token": "tok"})
                with mock.patch.object(web.BaseRequest, "remote", "192.168.5.20"):
                    phone = await self.c.get("/api/events", headers={"X-ZW-Token": self.app.phone["token"], "Host": "mac.local"})
                self.assertEqual((mac.status, phone.status), (200, 200))
                await self.post("/api/phone", change)
                self.app.bus.publish({"type": "tr", "text": "private"})
                self.assertNotIn(b"private", await asyncio.wait_for(phone.content.read(), 3))
                while b"private" not in await asyncio.wait_for(mac.content.readline(), 3):   # the Mac's own window goes on
                    pass
                mac.close()

    async def test_only_a_paired_device_keeps_the_mac_awake(self):
        await self.ask("192.168.5.20", code="guess")
        await self.ask("192.168.5.20", "/")
        server.App.keep_mac_awake.assert_not_called()
        await self.ask("192.168.5.20")
        server.App.keep_mac_awake.assert_called()


class Door(unittest.IsolatedAsyncioTestCase):
    """The network door itself. It opens on ::1 here, so nothing outside this Mac can reach the test."""
    async def asyncSetUp(self):
        for f in SUPPORT.glob("library.db*"):
            f.unlink()
        for p in (mock.patch.object(server, "NETWORK", "::1"), mock.patch.object(server.App, "stay_reachable")):
            p.start()
            self.addCleanup(p.stop)

    async def engine(self):
        a = server.App("tok")
        await a.listen(0)
        self.addAsyncCleanup(a.runner.cleanup)
        self.addCleanup(a.db.c.close)
        return a

    async def phone(self, a, body=None):
        async with ClientSession(headers={"X-ZW-Token": "tok"}) as s:
            async with s.request("POST" if body else "GET", f"http://127.0.0.1:{a.port}/api/phone", json=body) as r:
                return await r.json()

    async def is_open(self, a):
        try:
            async with ClientSession() as s, s.get(f"http://[::1]:{a.port}/") as r:
                return r.status == 200
        except ClientConnectionError:
            return False

    async def test_it_opens_and_closes_at_once_and_stays_closed_by_default(self):
        a = await self.engine()
        self.assertFalse(await self.is_open(a))
        r = await self.phone(a, {"enabled": True})
        self.assertTrue(r["open"] and await self.is_open(a))
        self.assertRegex(r["urls"][0], rf"^http://[\w-]+\.local:{a.port}/\?t=[\w-]{{20,}}$")
        self.assertIn("<svg", r["qr"])
        r = await self.phone(a, {"enabled": False})
        self.assertFalse(r["open"] or r["urls"] or r["qr"] or await self.is_open(a))
        self.assertTrue((await self.phone(a))["port"], "the Mac's own window still works")

    async def test_away_from_home_the_code_holds_the_tailscale_address(self):
        a = await self.engine()
        with mock.patch.object(server, "tailscale_address", return_value="100.101.102.103"):
            r = await self.phone(a, {"enabled": True})
            self.assertFalse(r["away"] or any("100.101" in u for u in r["urls"]), "off by default")
            r = await self.phone(a, {"away": True})
        self.assertTrue(r["tailscale"] and r["urls"][0].startswith(f"http://100.101.102.103:{a.port}/?t="))
        with mock.patch.object(server, "tailscale_address", return_value=""):
            r = await self.phone(a)
        self.assertEqual((r["away"], r["tailscale"], ".local" in r["urls"][0]), (True, False, True))

    async def test_it_is_open_again_after_a_restart(self):
        a = await self.engine()
        await self.phone(a, {"enabled": True})
        self.assertTrue(await self.is_open(await self.engine()))

    async def test_a_taken_port_is_reported(self):
        first = await self.engine()
        second = server.App("tok")
        with self.assertLogs("zw", "WARNING"):
            await second.listen(first.port)
        self.addAsyncCleanup(second.runner.cleanup)
        self.addCleanup(second.db.c.close)
        r = await self.phone(second, {"enabled": True})
        self.assertEqual((r["open"], r["portOk"], r["urls"]), (False, False, []))


class Books(Engine):
    async def test_a_crash_while_renaming_leaves_the_book_whole(self):
        with mock.patch("os.replace", side_effect=OSError("disk full")), self.assertLogs("aiohttp.server", "ERROR"):
            await self.post(f"/api/books/{BID}/meta", {"title": "Neu"})
        self.assertEqual(json.loads((BOOKS / BID / "book.json").read_text())["title"], "Probe")
        self.assertEqual((await (await self.c.get(f"/api/books/{BID}")).json())["title"], "Probe")

    async def test_renaming_works(self):
        self.assertEqual((await self.post(f"/api/books/{BID}/meta", {"title": "Neu"}))[0], 200)
        self.assertEqual(json.loads((BOOKS / BID / "book.json").read_text())["title"], "Neu")


class Backup(Engine):
    def setUp(self):
        for f in backup.FOLDER.glob("*"):
            f.unlink()

    async def test_a_backup_restores_translations_and_book_text(self):
        self.app.db.x("INSERT INTO translations VALUES(?,0,1,'claude','We are going home.',0)", (BID,))
        z = backup.daily()
        with tempfile.TemporaryDirectory() as d, zipfile.ZipFile(z) as f:
            f.extractall(d)
            db = sqlite3.connect(Path(d) / "library.db")
            self.assertEqual(db.execute("SELECT text FROM translations").fetchall(), [("We are going home.",)])
            db.close()
            self.assertEqual(json.loads((Path(d) / "books" / BID / "book.json").read_text()), BOOK)

    async def test_one_a_day_and_the_newest_fourteen_are_kept(self):
        kept = backup.FOLDER / "before-fixes"
        kept.write_text("not ours to delete")
        day = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
        made = [backup.daily(day + 86400 * n) for n in range(20)]
        self.assertIsNone(backup.daily(day + 86400 * 19 + 60))
        self.assertEqual(sorted(backup.FOLDER.glob("library-*.zip")), sorted(made[-14:]))
        self.assertTrue(kept.exists())


class Speech(unittest.IsolatedAsyncioTestCase):
    async def test_one_listener_leaving_does_not_silence_the_other(self):
        class Voice:                                    # stands in for Microsoft's online service
            def __init__(self, *a, **k): pass

            async def stream(self):
                await asyncio.sleep(0.05)
                yield {"type": "audio", "data": b"mp3"}

        t = tts.TTS()
        with mock.patch.object(tts.edge_tts, "Communicate", Voice):
            first = asyncio.create_task(t.clip("Guten Tag.", "de-DE-KatjaNeural", 0))
            await asyncio.sleep(0.01)
            second = asyncio.create_task(t.clip("Guten Tag.", "de-DE-KatjaNeural", 0))
            await asyncio.sleep(0.01)
            first.cancel()
            self.assertTrue((AUDIO / f"{(await second)['key']}.mp3").exists())
