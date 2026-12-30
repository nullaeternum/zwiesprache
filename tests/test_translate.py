"""English for the page being read and notes on pressed words, from Ollama, Claude or OpenAI
(all played by tests/services.py)."""
import asyncio
import json
import stat
import zipfile
from unittest import mock

from aiohttp import ServerTimeoutError, web

from backend import backup, explain, server, translator
from backend.paths import BOOKS, LOGS, SUPPORT
from tests.services import NOTE, Services, until
from tests.test_engine import BID, Engine

KEY = "sk-test-0123456789"
PARAS = [{"k": "h", "t": "Eins"}, {"k": "p", "t": "Wir gehen nach Hause."}, {"k": "s", "t": "*"},
         {"k": "p", "t": "Es wird dunkel."}, {"k": "p", "t": "Niemand spricht."}]


class Translate(Engine):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        translator.KEYS_FILE.unlink(missing_ok=True)
        (BOOKS / BID / "book.json").write_text(json.dumps(
            {"title": "Probe", "author": None, "format": "epub", "lang": "de", "chapters": [{"title": "Eins", "paras": PARAS}]}))
        self.s = Services()
        await self.s.start()
        self.addAsyncCleanup(self.s.stop)
        self.addAsyncCleanup(self.app.translator.close)
        for name in ("CLAUDE_URL", "OPENAI_URL"):
            p = mock.patch.object(translator, name, self.s.url)
            p.start()
            self.addCleanup(p.stop)
        self.said = []
        p = mock.patch.object(self.app.bus, "publish", self.said.append)
        p.start()
        self.addCleanup(p.stop)

    async def choose(self, provider, **more):
        return (await self.post("/api/ai", {"provider": provider, "ollamaUrl": self.s.url,
                                            "keys": {"claude": KEY, "openai": KEY}, **more}))[1]

    async def read(self, *idx, **more):
        r = await self.post("/api/translate", {"book": BID, "items": [[0, i] for i in idx], **more})
        await until(lambda: not self.app.translator.workers, "the translator is done")
        return r

    def english(self):
        return self.app.db.translations_for(BID, 0)

    @property
    def message(self):
        return self.app.translator.status["message"]


class Services_(Translate):
    async def test_nothing_is_sent_anywhere_until_a_service_is_chosen(self):
        self.assertEqual((await self.read(0, 1))[1]["state"], "idle")
        self.assertEqual((self.s.asked, self.english()), ([], {}))

    async def test_each_service_translates_the_page_and_the_result_is_kept(self):
        for provider, model in (("ollama", "translategemma:4b"), ("claude", "claude-opus-5-6"), ("openai", "gpt-6.3-astra")):
            with self.subTest(provider):
                self.app.db.x("DELETE FROM translations")
                self.s.asked.clear()
                self.said.clear()
                await self.choose(provider)
                await self.read(0, 1, 2, 3)
                self.assertEqual(self.english(), {0: "EN Eins", 1: "EN Wir gehen nach Hause.", 3: "EN Es wird dunkel."})
                self.assertEqual({r["model"] for r in self.app.db.q("SELECT model FROM translations")}, {model})
                self.assertIn({"type": "tr", "book": BID, "ch": 0, "idx": 1, "text": "EN Wir gehen nach Hause."}, self.said)
                await self.read(0, 1, 2, 3)
                self.assertEqual(len(self.s.asked), 3, "nothing is translated twice")

    async def test_what_each_service_is_sent(self):
        await self.choose("claude")
        await self.read(4)
        path, head, body = self.s.asked[-1]
        self.assertEqual((path, head["Authorization"], body["fallbacks"]), ("/v1/messages", f"Bearer {KEY}", "default"))
        self.assertIn("<before>\nEs wird dunkel.\n</before>", body["messages"][0]["content"])
        await self.choose("claude", models={"claude": "claude-haiku-5-5"})
        await self.read(3)
        self.assertNotIn("fallbacks", self.s.asked[-1][2])                  # Haiku has none
        await self.choose("openai")
        await self.read(1)
        path, head, body = self.s.asked[-1]
        self.assertEqual((path, head["Authorization"], body["store"]), ("/v1/responses", f"Bearer {KEY}", False))
        await self.choose("ollama")
        await self.read(0)
        path, head, body = self.s.asked[-1]
        self.assertEqual((path, len(body["messages"]), "think" in body), ("/api/chat", 1, False))
        self.assertNotIn(KEY, json.dumps([dict(head), body]))
        await self.choose("ollama", models={"ollama": "qwen3:8b"})
        self.app.db.x("DELETE FROM translations")
        await self.read(0)
        self.assertEqual([m["role"] for m in self.s.asked[-1][2]["messages"]], ["system", "user"])

    async def test_turning_the_page_drops_what_was_not_started(self):
        await self.choose("ollama")
        self.s.hold = asyncio.Event()
        ask = lambda i: self.post("/api/translate", {"book": BID, "items": [[0, i]]})
        await self.post("/api/translate", {"book": BID, "items": [[0, 0], [0, 1], [0, 3]]})
        await until(lambda: self.s.asked)
        await ask(4)
        self.s.hold.set()
        await until(lambda: not self.app.translator.workers)
        self.assertEqual(self.s.texts(), ["Eins", "Niemand spricht."])


class Safe(Translate):
    async def test_english_that_is_there_is_never_replaced(self):
        await self.choose("ollama")
        self.s.hold = asyncio.Event()
        await self.post("/api/translate", {"book": BID, "items": [[0, 1]]})
        await until(lambda: self.s.asked)
        self.app.db.x("INSERT INTO translations VALUES(?,0,1,'by hand','We are going home.',0)", (BID,))
        self.s.hold.set()
        await until(lambda: not self.app.translator.workers)
        self.assertEqual(self.english(), {1: "We are going home."})

    async def test_a_book_removed_meanwhile_leaves_nothing_behind(self):
        await self.choose("ollama")
        self.s.hold = asyncio.Event()
        await self.post("/api/translate", {"book": BID, "items": [[0, 1]]})
        await until(lambda: self.s.asked)
        self.app.db.delete_book(BID)
        self.s.hold.set()
        await until(lambda: not self.app.translator.workers)
        self.assertEqual(self.app.db.q("SELECT * FROM translations"), [])

    async def test_nonsense_from_a_page_is_ignored(self):
        await self.choose("ollama")
        for items in (None, "x", [[0]], [[0, "1"]], [[0, -1]], [[9, 9]], [[True, 1]], [None]):
            self.assertEqual((await self.post("/api/translate", {"book": BID, "items": items}))[0], 200, items)
        self.assertEqual((await self.post("/api/translate", {"book": "../..", "items": [[0, 1]]}))[0], 404)
        self.assertEqual(self.s.asked, [])

    async def test_the_key_stays_in_its_own_private_file(self):
        with self.assertNoLogs("zw", "ERROR"):
            await self.choose("openai")
            self.s.reply = lambda p, b: (400, {"error": {"message": f"bad request with {KEY}"}})
            await self.read(1)
        self.assertNotIn(KEY, self.message)
        self.assertEqual(stat.S_IMODE(translator.KEYS_FILE.stat().st_mode), 0o600)
        for path in ("/api/ai", "/api/settings", "/api/phone"):
            self.assertNotIn(KEY, await (await self.c.get(path)).text(), path)
        for f in list(SUPPORT.glob("library.db*")) + list(LOGS.glob("*")):
            self.assertNotIn(KEY.encode(), f.read_bytes(), f.name)
        for f in backup.FOLDER.glob("*"):
            f.unlink()
        with zipfile.ZipFile(backup.daily()) as z:
            self.assertFalse([n for n in z.namelist() if "key" in n or KEY.encode() in z.read(n)])
        self.assertEqual((await self.post("/api/ai", {"keys": {"openai": ""}}))[1]["keys"], {"claude": True, "openai": False})
        self.assertNotIn("openai", translator.KEYS_FILE.read_text())

    async def test_a_phone_may_read_but_not_change_who_translates(self):
        for name in ("keep_mac_awake", "stay_reachable"):
            p = mock.patch.object(server.App, name)
            p.start()
            self.addCleanup(p.stop)
        await self.choose("ollama")
        await self.post("/api/phone", {"enabled": True})
        head = {"X-ZW-Token": self.app.phone["token"], "Host": "mac.local:47800"}
        with mock.patch.object(web.BaseRequest, "remote", "192.168.5.20"):
            for method, path in (("GET", "/api/ai"), ("POST", "/api/ai"), ("POST", "/api/ai/test")):
                self.assertEqual((await self.c.request(method, path, json={"provider": "off"}, headers=head)).status, 403)
            await self.c.post("/api/settings", json={"aiProvider": "off", "aiOllamaUrl": "http://evil.example"}, headers=head)
            r = await self.c.post("/api/translate", json={"book": BID, "items": [[0, 1]]}, headers=head)
            self.assertEqual(r.status, 200)
        await until(lambda: 1 in self.english())
        self.assertEqual((await self.choose("ollama"))["ollamaUrl"], self.s.url)


class Trouble(Translate):
    async def test_the_reader_is_told_what_is_wrong(self):
        cases = [
            ("ollama", 404, {"error": "model not found"}, "ollama pull translategemma:4b"),
            ("claude", 401, {"type": "error", "error": {"type": "authentication_error", "message": KEY}}, "did not accept the API key"),
            ("claude", 404, {"type": "error", "error": {"type": "not_found_error", "message": "x"}}, "no model called"),
            ("openai", 401, {"error": {"message": KEY}}, "did not accept the API key"),
            ("openai", 429, {"error": {"message": "x", "code": "insufficient_quota"}}, "no credit left"),
        ]
        for provider, status, answer, words in cases:
            with self.subTest(provider=provider, status=status):
                await self.choose(provider)
                self.s.reply = lambda p, b: (status, answer)
                await self.read(1)
                self.assertEqual(self.app.translator.status["state"], "error")
                self.assertIn(words, self.message)
                self.assertNotIn(KEY, self.message)
        self.assertEqual(self.english(), {})

    async def test_ollama_not_running_and_a_missing_key(self):
        await self.choose("ollama", ollamaUrl="http://127.0.0.1:9")
        await self.read(1)
        self.assertIn("Is it running?", self.message)
        await self.choose("claude", keys={"claude": ""})
        await self.read(1)
        self.assertIn("Add your Claude API key", self.message)

    async def test_no_part_of_a_key_is_repeated_from_a_long_message(self):
        long_key = "sk-test-" + "k" * 100
        message = "x" * 160 + long_key
        for provider, answer in (("claude", {"type": "error", "error": {"type": "invalid_request_error", "message": message}}),
                                 ("openai", {"error": {"message": message}})):
            with self.subTest(provider=provider):
                await self.choose(provider, keys={provider: long_key})
                self.s.reply = lambda p, b: (400, answer)
                with self.assertLogs("zw", "WARNING") as logged:
                    await self.read(1)
                self.assertIn("could not answer", self.message)
                self.assertNotIn("sk-test", self.message + "".join(logged.output))

    async def test_changing_the_service_stops_what_the_old_one_was_doing(self):
        await self.choose("claude")
        self.s.hold = asyncio.Event()
        await self.post("/api/translate", {"book": BID, "items": [[0, 1]]})
        await until(lambda: self.s.asked, "Claude was asked")
        old, self.s.hold = self.s.hold, None
        self.s.reply = lambda p, b: (401, {}) if p == "/v1/messages" else None
        await self.choose("ollama")
        old.set()                                                                    # now the old request fails
        await asyncio.sleep(0.1)
        self.assertEqual(self.app.translator.status, {"state": "idle", "message": ""})
        await self.read(1)
        self.assertEqual(self.english(), {1: "EN Wir gehen nach Hause."})

    async def test_an_answer_in_an_unknown_shape_is_told(self):
        shapes = {"ollama": {"message": "hello"}, "openai": {"output": ["hello"]},
                  "claude": {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": None, "stop_reason": "end_turn"}}
        for provider, answer in shapes.items():
            with self.subTest(provider=provider):
                await self.choose(provider)
                self.s.reply = lambda p, b: (200, answer)
                status, r = await self.post("/api/ai/test", {})
                self.assertEqual((status, r["ok"]), (200, False))
                self.assertIn("could not be understood", r["message"])
                await self.read(1)
                self.assertEqual(self.app.translator.status["state"], "error")

    async def test_an_address_that_never_answers_is_not_called_slow(self):
        await self.choose("ollama")
        with mock.patch.object(translator, "_post", side_effect=ServerTimeoutError("Connection timeout")):
            await self.read(1)
        self.assertIn("Is it running?", self.message)

    async def test_after_a_failure_it_waits_for_try_again(self):
        await self.choose("openai")
        self.s.reply = lambda p, b: (401, {})
        await self.read(1)
        self.s.reply = None
        n = len(self.s.asked)
        self.assertEqual((await self.read(1))[1]["state"], "error")
        self.assertEqual(len(self.s.asked), n)
        await self.read(1, retry=True)
        self.assertEqual((self.english(), self.app.translator.status), ({1: "EN Wir gehen nach Hause."}, {"state": "idle", "message": ""}))

    async def test_a_declined_paragraph_is_left_out_and_the_rest_goes_on(self):
        await self.choose("claude")
        self.s.reply = lambda p, b: (200, {**self.s.good(p, b, ""), "stop_reason": "refusal", "content": []}) \
            if "<translate>\nWir" in b["messages"][0]["content"] else None
        await self.read(1, 3)
        self.assertEqual(self.english(), {3: "EN Es wird dunkel."})
        self.assertIn("declined", self.message)
        n = len(self.s.asked)
        await self.read(1, 3)
        self.assertEqual(len(self.s.asked), n, "it is not asked again on every page turn")

    async def test_try_it_shows_a_sentence_or_the_problem(self):
        await self.choose("claude")
        r = (await self.post("/api/ai/test", {}))[1]
        self.assertEqual((r["ok"], r["en"]), (True, "EN " + translator.SAMPLE))
        self.s.reply = lambda p, b: (401, {})
        r = (await self.post("/api/ai/test", {}))[1]
        self.assertEqual((r["ok"], "API key" in r["message"]), (False, True))

    async def test_an_address_that_is_not_one_is_refused(self):
        await self.choose("ollama")
        for bad in ("file:///etc/passwd", "localhost", "http://user:pw@host", "http://a b"):
            self.assertEqual((await self.post("/api/ai", {"ollamaUrl": bad}))[1]["ollamaUrl"], self.s.url, bad)


class Explain(Translate):
    SENTENCE = "Wir gehen nach Hause."

    async def press(self, word="Hause", **more):
        return await self.post("/api/explain", {"word": word, "sentence": self.SENTENCE, "english": "We are going home.", **more})

    async def test_it_is_off_until_switched_on(self):
        self.assertEqual((await self.press())[0], 409)
        await self.choose("claude")                       # translating pages does not switch it on
        self.assertEqual((await self.press())[0], 409)
        self.assertEqual(self.s.asked, [])

    async def test_each_service_explains_a_word_once(self):
        for provider, model in (("ollama", "gemma3:4b"), ("claude", "claude-opus-5-6"), ("openai", "gpt-6.3-astra")):
            with self.subTest(provider):
                self.app.db.x("DELETE FROM word_notes")
                self.s.asked.clear()
                await self.choose(provider, words=True)
                r = (await self.press())[1]
                self.assertEqual((r["ok"], r["model"], r["note"]), (True, model, {**NOTE, "lemma": "Hause"}))
                self.assertEqual((await self.press())[1]["note"], r["note"])
                self.assertEqual(len(self.s.asked), 1, "the second time comes from the library")
                path, _, body = self.s.asked[0]
                self.assertEqual(self.s.schema(path, body), explain.SCHEMA)
                self.assertIn("We are going home.", json.dumps(body))
                await self.press(again=True)
                self.assertEqual(len(self.s.asked), 2)

    async def test_two_presses_at_once_ask_once(self):
        await self.choose("claude", words=True)
        r = await asyncio.gather(self.press(), self.press())
        self.assertEqual([x[1]["ok"] for x in r], [True, True])
        self.assertEqual(len(self.s.asked), 1)

    async def test_a_saved_word_carries_its_note(self):
        await self.choose("claude", words=True)
        await self.press()
        for w in ("Hause", "gehen"):
            await self.post("/api/words", {"word": w, "lang": "de", "sentence": self.SENTENCE})
        ws = {w["word"]: w["note"] for w in (await (await self.c.get("/api/words")).json())["words"]}
        self.assertEqual((ws["Hause"]["translation"], ws["gehen"]), ("man", None))

    async def test_a_messy_answer_is_cleaned_or_refused(self):
        await self.choose("ollama", words=True)
        for answer, ok in (("not json", False), ("[]", False), ("{}", False),
                           ('{"translation": " home ", "article": "le", "examples": "x", "phrases": [1, {"de": "nach Hause"}]}', True)):
            self.s.reply = lambda p, b: (200, self.s.good(p, b, answer))
            r = (await self.press(again=True))[1]
            self.assertEqual(r["ok"], ok, answer)
        self.assertEqual((r["note"]["translation"], r["note"]["article"], r["note"]["examples"], r["note"]["phrases"]),
                         ("home", "", [], [{"de": "nach Hause", "en": ""}]))

    async def test_trouble_is_told_and_nothing_is_kept(self):
        await self.choose("openai", words=True)
        self.s.reply = lambda p, b: (401, {"error": {"message": KEY}})
        r = (await self.press())[1]
        self.assertEqual((r["ok"], "did not accept the API key" in r["message"], KEY in r["message"]), (False, True, False))
        self.s.reply = None
        self.assertTrue((await self.press())[1]["ok"])
        self.assertEqual((await self.press(word=""))[0], 400)
