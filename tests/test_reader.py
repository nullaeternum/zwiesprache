"""The reader as you use it: real clicks and keys against a real engine."""
import asyncio
import json
import unittest

from tests import sample
from tests.services import Services
from tests.browser import CHROME, Reader

IN = "!document.querySelector('{}').classList.contains('hidden')"
SETTLED = 0.9          # longer than every delay before the reader saves something


class ReaderTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.r = r = Reader()
        await r.start()
        self.addAsyncCleanup(r.stop)
        book = sample.novel(r.data / "Der Weg.epub")
        job = (await r.api("/api/import", {"path": str(book)}))["job"]
        self.bid = job["book"]
        for _ in range(100):
            if (await r.api("/api/library"))["books"]:
                break
            await asyncio.sleep(0.05)
        await r.open()

    async def read(self):
        await self.r.js(f"openBook('{self.bid}')")
        await self.r.until("document.querySelector('#pageInner .pair')")

    async def place(self):
        p = (await self.r.api(f"/api/books/{self.bid}"))["progress"]
        return p["chapter"], p["para"]

    async def word(self, n=1):
        """Screen position of the nth 'Mann' on the page."""
        return await self.r.js(f"""(() => {{ const el = document.querySelectorAll('#pageInner .pair .de')[{n}];
          const t = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let k;
          while (t.nextNode()) if ((k = t.currentNode.data.indexOf('Mann')) >= 0) break;
          const g = new Range(); g.setStart(t.currentNode, k); g.setEnd(t.currentNode, k + 4);
          const b = g.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }})()""")


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class Shelf(ReaderTest):
    async def ask_to_remove(self):
        await self.r.js("document.querySelector('.tome .del').click()")
        await self.r.until(IN.format("#modal"))

    async def test_enter_does_not_remove_a_book_unless_remove_is_chosen(self):
        await self.ask_to_remove()
        await self.r.key("Enter")
        await self.r.until("document.querySelector('#modal').classList.contains('hidden')")
        await asyncio.sleep(0.2)
        self.assertEqual(len((await self.r.api("/api/library"))["books"]), 1)
        await self.ask_to_remove()
        await self.r.key("Tab")
        await self.r.key("Enter")
        await self.r.until("document.querySelector('#shelf .empty')", "the shelf is empty")
        self.assertEqual((await self.r.api("/api/library"))["books"], [])

    async def test_a_finished_import_does_not_stay_on_the_shelf(self):
        await self.r.js("S.jobs.set('gone', { id: 'gone', name: 'x.epub', state: 'running', pct: .4, msg: 'Reading' }); renderShelf()")
        self.assertEqual(await self.r.js("document.querySelectorAll('.tome.job').length"), 0)

    async def test_pages_left_out_of_a_scan_are_named(self):
        await self.r.js("handlers.import({ id: 'j', state: 'done', title: 'Berlin', skipped: [9, 11] })")
        self.assertIn("pages 9, 11", await self.r.js("document.querySelector('#modalText').textContent"))


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class Position(ReaderTest):
    async def test_resizing_and_quitting_leave_a_newer_position_alone(self):
        await self.read()
        await asyncio.sleep(SETTLED)
        await self.r.api("/api/progress", {"book": self.bid, "ch": 2, "para": 20})       # another window or device
        await self.r.resize(1000, 700)
        await asyncio.sleep(SETTLED)
        self.assertEqual(await self.place(), (2, 20))
        await self.r.js("window.dispatchEvent(new Event('pagehide'))")
        await asyncio.sleep(0.3)
        self.assertEqual(await self.place(), (2, 20))

    async def test_turning_a_page_is_saved_even_when_quitting_at_once(self):
        await self.read()
        await self.r.js("nextPage('swipe').then(() => window.dispatchEvent(new Event('pagehide')))")
        await asyncio.sleep(0.2)
        self.assertGreater((await self.place())[1], 0)

    async def test_stepping_into_the_next_chapter_is_saved(self):
        await self.read()
        await self.r.js("gotoChapter(0, 40)")
        await self.r.js("stepPara(1)")
        await asyncio.sleep(SETTLED)
        self.assertEqual(await self.place(), (1, 0))

    async def test_a_late_chapter_of_the_last_book_is_not_shown_in_the_next(self):
        await self.read()
        await self.r.js(f"""(async () => {{ const real = api; let release;
          api = (p, o) => p.includes('/ch/3') ? new Promise((r) => {{ release = () => r({{ n: 3, title: 'ALT', paras: [], tr: {{}} }}); }}) : real(p, o);
          const late = gotoChapter(3).catch(() => {{}}); await openBook('{self.bid}'); release(); await late; api = real; }})()""")
        self.assertEqual(await self.r.js("[S.ch, S.chapCache.has(3)]"), [0, False])


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class Words(ReaderTest):
    async def test_pressing_a_word_saves_it_and_undo_takes_it_back(self):
        await self.read()
        await self.r.click(*await self.word())
        await self.r.until("document.querySelector('#toast').classList.contains('on')")
        w = (await self.r.api("/api/words"))["words"]
        self.assertEqual([(x["word"], x["sentence"][:12]) for x in w], [("Mann", "Der alte Man")])
        self.assertIsNone(await self.r.js("document.querySelector('#wordcard')"))
        await self.r.js("document.querySelector('#toast button').click()")
        await self.r.until("W.stats.total === 0")
        self.assertEqual((await self.r.api("/api/words"))["words"], [])

    async def test_undo_in_the_word_hoard_takes_the_word_off_the_list(self):
        await self.read()
        await self.r.click(*await self.word())
        await self.r.until("document.querySelector('#toast').classList.contains('on')")
        await self.r.js("showWords()")
        await self.r.until("document.querySelector('.wrow')")
        await self.r.js("document.querySelector('#toast button').click()")
        await self.r.until("!document.querySelector('.wrow')", "the word leaves the list")

    async def test_double_clicking_reads_aloud_and_saves_nothing(self):
        await self.read()
        await self.r.click(*await self.word(), times=2)
        await self.r.until("P.active")
        await asyncio.sleep(0.4)
        self.assertEqual((await self.r.api("/api/words"))["words"], [])

    async def test_a_grade_that_cannot_be_saved_keeps_the_card(self):
        await self.r.api("/api/words", {"word": "Mann", "lemma": "Mann", "lang": "de", "sentence": "Der alte Mann."})
        await self.r.js("startReview()")
        await self.r.key(" ")
        await self.r.offline(True)
        await self.r.key("3")
        await asyncio.sleep(0.3)
        self.assertEqual(await self.r.js("W.review && [W.review.i, W.review.done]"), [0, 0])
        await self.r.offline(False)
        await self.r.key("3")
        await self.r.until("!W.review", "the revision ends")
        self.assertEqual((await self.r.api("/api/words"))["stats"]["due"], 0)


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class Settings(ReaderTest):
    async def test_settings_open_from_the_library_and_escape_closes_them(self):
        await self.r.click_on("#libSettings")
        await self.r.until("document.querySelector('#settings.open')")
        await asyncio.sleep(0.5)
        self.assertTrue(await self.r.js("(() => { const r = document.querySelector('#themeSeg').getBoundingClientRect();"
                                        " return !!document.elementFromPoint(r.x + 5, r.y + 5)?.closest('#settings'); })()"))
        await self.r.js("(() => { const f = document.querySelector('#fontSize'); f.value = 24; f.dispatchEvent(new Event('input')); })()")
        await asyncio.sleep(SETTLED)
        self.assertEqual((await self.r.api("/api/settings"))["fontSize"], 24)
        await self.r.key("Escape")
        await self.r.until("!document.querySelector('.drawer.open')")

    async def tab_to(self, selector):
        for _ in range(60):
            await self.r.key("Tab")
            if await self.r.js(f"document.activeElement.matches('{selector}')"):
                return
        self.fail(f"Tab never reached {selector}")

    async def test_settings_work_from_the_keyboard(self):
        await self.read()
        await self.r.js("document.querySelector('#setBtn').click()")
        await self.tab_to("#fontSize")
        size, page = await self.r.js("[S.settings.fontSize, S.page]")
        await self.r.key("ArrowRight")
        self.assertEqual(await self.r.js("[S.settings.fontSize, S.page]"), [size + 1, page])
        await self.tab_to("#showTr")
        await self.r.key(" ")
        self.assertEqual(await self.r.js("[S.settings.showTranslation, P.active]"), [False, False])

    async def test_closed_panels_cannot_be_reached_with_tab(self):
        await self.read()
        await asyncio.sleep(0.5)
        for _ in range(40):
            await self.r.key("Tab")
            self.assertFalse(await self.r.js("!!document.activeElement.closest('.drawer')"))

    async def test_space_still_plays_after_moving_a_speed_slider_with_the_mouse(self):
        await self.read()
        await self.r.click_on("#deRate")
        await self.r.key(" ")
        await self.r.until("P.active")


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class Phone(ReaderTest):
    async def test_the_mac_shows_a_code_to_scan_as_soon_as_access_is_on(self):
        await self.r.js("openSettings()")
        await self.r.until("document.querySelector('#settings.open') && !document.querySelector('#phoneAccess').checked")
        self.assertIsNone(await self.r.js("document.querySelector('#phoneQr svg')"))
        await self.r.js("document.querySelector('#phoneAccess').click()")
        await self.r.until("document.querySelector('#phoneQr svg')", "the code appears")
        self.assertRegex(await self.r.js("document.querySelector('#phoneUrl').textContent"), r"http://[\w-]+\.local:\d+/\?t=")
        self.assertFalse(await self.r.js("document.querySelector('#phoneAway').checked"), "away from home is off by default")

    async def test_reading_aloud_keeps_the_screen_on(self):
        await self.r.become(390, 844)
        await self.read()
        await self.r.click_on("#playBtn")
        await self.r.until("P.active && !film.paused && film.currentTime > 0", "the silent film plays")
        self.assertFalse(await self.r.js("film.loop || film.muted || !film.isConnected"))      # or WebKit lets the screen sleep
        await self.r.click_on("#playBtn")
        await self.r.until("P.paused && film.paused", "the film stops with the voice")

    async def test_the_voice_goes_on_when_the_silent_film_interrupts_it(self):
        await self.r.become(390, 844)
        await self.read()
        await self.r.click_on("#pageInner")                                  # a touch, so that sound may play
        await self.r.js("""(async () => { P.active = true; P.paused = false; P.audio.src = silentWavURL(30); await P.audio.play();
          const play = film.play; film.play = function () { P.audio.pause(); return play.call(this); }; keepAwake(true); })()""")
        await self.r.until("!film.paused")
        await self.r.until("!P.audio.paused", "the voice goes on")


@unittest.skipUnless(CHROME.exists(), "needs Google Chrome")
class English(ReaderTest):
    """A page without English, with a stand-in for Ollama."""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.s = Services()
        await self.s.start()
        self.addAsyncCleanup(self.s.stop)

    async def choose_ollama(self):
        await self.r.js("openSettings()")
        await self.r.until("document.querySelector('#aiProvider').value === 'off' && ai")
        await self.r.js("""(() => { const p = document.querySelector('#aiProvider'); p.value = 'ollama'; p.dispatchEvent(new Event('change')); })()""")
        await self.r.until("!document.querySelector('#aiBox').classList.contains('hidden')")
        await self.r.js(f"""(() => {{ const u = document.querySelector('#aiUrl'); u.value = '{self.s.url}'; u.dispatchEvent(new Event('change')); }})()""")
        await self.r.until(f"ai.ollamaUrl === '{self.s.url}'")

    SHOWN = "[...document.querySelectorAll('#pageInner .pair[data-i] .en')].filter((e) => e.offsetParent && e.textContent.startsWith('EN ')).length"
    ALL = "document.querySelectorAll('#pageInner .pair[data-i]').length"

    async def test_choosing_a_service_fills_the_page_and_the_next_one_only(self):
        await self.read()
        self.assertEqual(await self.r.js(self.SHOWN), 0)
        self.assertIn("No English", await self.r.js("document.querySelector('#tstatus').textContent"))
        await self.choose_ollama()
        await self.r.until(f"{self.SHOWN} === {self.ALL}", "every paragraph on the page has English")
        await self.r.until("S.ai.state === 'idle' && !document.querySelector('#tstatus').textContent")
        end = await self.r.js("S.pages[S.page + 1][1]")
        self.assertEqual(sorted(await self.r.js("Object.keys(S.chap.tr).map(Number)")), list(range(end)))
        await self.r.js("closeDrawers()")
        await self.r.key("ArrowRight")
        await self.r.until(f"S.page === 1 && {self.SHOWN} === {self.ALL}", "the next page was ready")

    async def test_try_it_and_a_service_that_is_not_there(self):
        await self.read()
        await self.choose_ollama()
        await self.r.js("document.querySelector('#aiTest').click()")
        await self.r.until("document.querySelector('#aiResult').textContent.includes('→ EN Der Abend')")
        await self.r.until("S.ai.state === 'idle'")
        self.s.reply = lambda p, b: (404, {"error": "model not found"})
        await self.r.js("closeDrawers(); gotoChapter(2, 0)")
        await self.r.until("document.querySelector('#tstatus.err')?.textContent.includes('ollama pull')")
        self.s.reply = None
        await self.r.js("document.querySelector('#tstatus button').click()")
        await self.r.until(f"{self.SHOWN} === {self.ALL}", "Try again works")

    async def test_a_pressed_word_is_explained_and_keeps_its_note(self):
        await self.read()
        await self.choose_ollama()
        await self.r.js("document.querySelector('#aiWords').click()")
        await self.r.until("S.settings.aiWords && document.querySelector('#aiWordModel').value === 'gemma3:4b'")
        await self.r.js("closeDrawers()")
        await asyncio.sleep(0.5)                                    # the panel slides away
        await self.r.click(*await self.word())
        await self.r.until("document.querySelector('#wordcard .wc-tr')?.textContent === 'man'")
        text = await self.r.js("document.querySelector('#wordcard').innerText.toLowerCase()")
        for part in ("grammar", "nominative singular", "common phrases", "ein alter mann", "examples", "by gemma3:4b"):
            self.assertIn(part, text)
        self.assertEqual((await self.r.api("/api/words"))["words"], [], "looking a word up does not save it")
        await self.r.js("document.querySelector('.wc-save').click()")
        await self.r.until("document.querySelector('.wc-save.on') && W.stats.total === 1")
        await self.r.key("Escape")
        await self.r.until("!document.querySelector('#wordcard')")
        self.assertTrue(await self.r.js(IN.format("#reader")), "Escape closes the card, not the book")
        await self.r.js("showWords()")
        await self.r.until("document.querySelector('.wl-note')?.textContent.includes('Nominative')")

    async def test_a_word_that_cannot_be_explained_says_why(self):
        await self.read()
        await self.choose_ollama()
        await self.r.js("saveAi({ words: true }).then(closeDrawers)")
        await self.r.until("S.settings.aiWords && S.ai.state === 'idle'")
        await asyncio.sleep(0.5)
        self.s.reply = lambda p, b: (404, {"error": "model not found"})
        await self.r.click(*await self.word())
        await self.r.until("document.querySelector('.wc-error')?.textContent.includes('ollama pull gemma3:4b')")
        self.s.reply = None
        await self.r.js("document.querySelector('.wc-again').click()")
        await self.r.until("document.querySelector('#wordcard .wc-tr')")

    async def test_the_settings_say_where_the_text_goes(self):
        await self.r.js("openSettings()")
        await self.r.until("ai")
        note = "document.querySelector('#aiNote').textContent"
        for url, words in (("http://localhost:11434", "Nothing leaves this Mac"), ("http://localhost.example:11434", "sent to the computer"),
                           ("http://192.168.5.20:11434", "sent to the computer")):
            await self.r.js(f"saveAi({{ provider: 'ollama', ollamaUrl: '{url}' }})")
            await self.r.until(f"ai.ollamaUrl === '{url}' && {note}.includes('{words}')")

    async def test_a_word_pressed_after_the_mac_switched_it_off(self):
        await self.read()
        await self.choose_ollama()
        await self.r.js("saveAi({ words: true }).then(closeDrawers)")
        await self.r.until("S.settings.aiWords && S.ai.state === 'idle'")
        await asyncio.sleep(0.5)
        await self.r.api("/api/ai", {"words": False})
        await self.r.click(*await self.word())
        await self.r.until("document.querySelector('.wc-error')?.textContent.includes('switched off')")

    async def test_a_key_is_saved_and_never_shown_again(self):
        await self.r.js("openSettings()")
        await self.r.until("ai")
        await self.r.js("saveAi({ provider: 'claude' })")
        await self.r.until("ai.provider === 'claude'")
        await self.r.js("document.querySelector('#aiKey').value = 'sk-test-0123456789'; document.querySelector('#aiKeySave').click()")
        await self.r.until("ai.keys.claude && document.querySelector('#aiKey').value === ''")
        self.assertNotIn("sk-test", json.dumps(await self.r.api("/api/ai")) + await self.r.js("document.documentElement.outerHTML"))

    async def test_a_phone_does_not_see_the_settings_for_it(self):
        await self.r.become(390, 844)
        await self.r.js("openSettings()")
        await self.r.until("document.querySelector('#aiSet').classList.contains('hidden')")
