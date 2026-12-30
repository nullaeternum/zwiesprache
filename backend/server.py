"""Zwiesprache backend: a small local web server the app window talks to."""
import asyncio
import hashlib
import ipaddress
import re
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from aiohttp import web

from . import backup, explain, importer, lexicon, translator
from .db import DB
from .paths import AUDIO, BOOKS, LOGS, OCR_BIN, SUPPORT, WEB
from .tts import TTS, prune_cache, segments

log = logging.getLogger("zw")
BOOK_ID = re.compile(r"^[0-9a-f]{16}$")


def book_id(value):
    """Book ids are 16 hex characters; anything else (e.g. '..') is rejected."""
    if not isinstance(value, str) or not BOOK_ID.match(value):
        raise web.HTTPNotFound()
    return value


# --------------------------------------------------------------------------- helpers
class Bus:
    """Server-sent events to every open page."""

    def __init__(self):
        self.subs = set()
        self.phones = set()                  # those of them that are not this Mac's own window

    def close(self, only_phones=False):
        """End the streams, and drop what they have not sent yet. A page that may still come in does so by itself."""
        for q in list(self.phones if only_phones else self.subs):
            while not q.empty():
                q.get_nowait()
            q.put_nowait(None)

    def publish(self, msg):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


class Library:
    """Parsed books (JSON on disk), with a small in-memory cache."""

    def __init__(self):
        self.cache = {}

    def path(self, book_id):
        return BOOKS / book_id

    def get(self, book_id):
        if not isinstance(book_id, str) or not BOOK_ID.match(book_id):
            return None
        b = self.cache.get(book_id)
        if b is None:
            f = self.path(book_id) / "book.json"
            if not f.exists():
                return None
            b = json.loads(f.read_text())
            if len(self.cache) >= 3:
                self.cache.pop(next(iter(self.cache)))
            self.cache[book_id] = b
        return b

    def para(self, book_id, ch, idx):
        b = self.get(book_id)
        try:
            return b["chapters"][ch]["paras"][idx]
        except (TypeError, IndexError, KeyError):
            return None

    def save(self, book_id, book):
        """Write the whole file beside the old one, then swap: a crash can't leave half a book."""
        f = self.path(book_id) / "book.json"
        tmp = f.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(book, ensure_ascii=False))
            os.replace(tmp, f)
        finally:
            tmp.unlink(missing_ok=True)
        self.forget(book_id)

    def forget(self, book_id):
        self.cache.pop(book_id, None)


def percent(book, ch, para):
    counts = [len(c["paras"]) for c in book["chapters"]]
    total = sum(counts) or 1
    done = sum(counts[:ch]) + para
    return round(100.0 * done / total, 1)


def same(a, b):
    """Constant-time token comparison (an empty expected token never matches)."""
    return bool(b) and secrets.compare_digest(str(a).encode(), str(b).encode())


# ------------------------------------------------------------------ iPhone and iPad
# The Mac's own window always talks to 127.0.0.1. While phone access is on, a second door on the same port
# is open to the network (IPv4 only: a phone's IPv6 address does not show whether it is on this network).
NETWORK = os.environ.get("ZW_NETWORK") or "0.0.0.0"


def nearby(address):
    """Is this another device on the same network (home Wi-Fi, hotspot), not the internet or a tunnel?"""
    try:
        a = ipaddress.ip_address(address or "")
    except ValueError:
        return False
    return a.is_private and not a.is_loopback


TAILNET = ipaddress.ip_network("100.64.0.0/10")          # the addresses Tailscale gives its devices


def on_tailnet(address):
    try:
        return ipaddress.ip_address(address or "") in TAILNET
    except ValueError:
        return False


def tailscale_address():
    """This Mac's address in the owner's Tailscale network, or "" while Tailscale is off."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("100.100.100.100", 9))       # Tailscale's own address; no packet is sent
            mine = sk.getsockname()[0]
            return mine if on_tailnet(mine) else ""
    except OSError:
        return ""


def network_names():
    """How a phone can reach this Mac: its .local name (stays the same) and its address now."""
    names = []
    try:
        name = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True,
                              timeout=3).stdout.strip()
        if name:
            names.append(f"{name}.local")
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.168.0.1", 9))           # no packet is sent; this just picks the Wi-Fi address
            if nearby(sk.getsockname()[0]):
                names.append(sk.getsockname()[0])
    except OSError:
        pass
    return names


# --------------------------------------------------------------------------- app
class App:
    def __init__(self, token):
        self.token = token
        self.db = DB()
        self.bus = Bus()
        self.lib = Library()
        self.tts = TTS()
        self._bg = set()             # background speech jobs (kept referenced until done)
        self.jobs = {}
        self.freq = lexicon.Frequency()
        self.marks_cache = {}          # (form, lang) -> (lemma, rank, lemma_rank)
        self.coverage_cache = {}
        self.import_lock = asyncio.Lock()
        st = self.db.settings()
        self.phone = self.phone_settings(st)
        self.translator = translator.Translator(self.db, self.lib, self.bus)
        self.explaining = {}             # (word, sentence) -> the task that is asking about it
        self.port = 0
        self.port_ok = False         # got the fixed port that the phones know
        self.runner = None
        self.door = None             # listening on the network, while phone access is on
        self.door_lock = asyncio.Lock()
        self.caffeinate = None
        self.caffeinate_at = 0.0
        self.awake_on_power = None     # caffeinate -s while phone access is on
        self.dict = lexicon.Dictionary()

    # ---- middleware ----------------------------------------------------------
    @staticmethod
    def from_this_mac(request):
        """The Mac's own window: a loopback peer that addresses us as localhost and was not proxied.
        (A tunnel or proxy on this Mac also connects from loopback.) This never grants access by itself:
        the tokens below do that."""
        if request.remote not in ("127.0.0.1", "::1"):
            return False
        if any(h in request.headers for h in ("X-Forwarded-For", "Forwarded")):
            return False
        host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    @web.middleware
    async def auth(self, request, handler):
        p = request.path
        remote = not self.from_this_mac(request)
        phone_on = self.phone["enabled"] and bool(self.phone["token"])
        if remote:
            log.info("phone %s %s via %s", request.method, p, request.host)     # path only: tokens stay out of the log
            if not phone_on:
                return web.Response(status=403, text="Phone access is turned off in Zwiesprache on the Mac.")
            if not nearby(request.remote) and not (self.phone["away"] and on_tailnet(request.remote)):
                return web.Response(status=403, text="Zwiesprache only opens on the same Wi-Fi as the Mac, or through "
                                                     "Tailscale if that is switched on in its Settings.")
        if p.startswith("/api/") or p.startswith("/audio/") or p.startswith("/cover/"):
            tok = request.headers.get("X-ZW-Token") or request.query.get("t") or ""
            is_mac = not remote and same(tok, self.token)
            ok = is_mac or (phone_on and same(tok, self.phone["token"]))
            if not ok:
                return web.json_response({"error": "unauthorized"}, status=401)
            if remote:
                self.keep_mac_awake()
            if p.startswith(("/api/phone", "/api/ai")) and not is_mac:
                return web.json_response({"error": "only on the Mac"}, status=403)
        resp = await handler(request)
        if p.startswith("/api/") and isinstance(resp, web.Response):
            resp.headers["Cache-Control"] = "no-store"
        elif p.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"       # always revalidate: phones pick up updates
        return resp

    # ---- iPhone and iPad ---------------------------------------------------------
    async def listen(self, port):
        self.runner = web.AppRunner(self.build(), access_log=None, handle_signals=False, shutdown_timeout=1.5,
                                    handler_cancellation=True)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        try:
            await site.start()
            self.port_ok = True
        except OSError:
            log.warning("port %s busy: phone access unavailable this time", port)
            await site.stop()
            site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        await self.set_door()

    async def set_door(self):
        """Open or close the door to the network, as the setting says."""
        async with self.door_lock:
            want = self.phone["enabled"] and self.port_ok
            if want and not self.door:
                door = web.TCPSite(self.runner, NETWORK, self.port)
                try:
                    await door.start()
                    self.door = door
                    log.info("open to phones on the network, port %s", self.port)
                except OSError as e:
                    log.warning("could not open to the network: %s", e)
                    await door.stop()
            elif self.door and not want:
                door, self.door = self.door, None
                await door.stop()
                log.info("closed to phones")

    def keep_mac_awake(self):
        """While the phone is in use, stop the Mac from idle-sleeping (for 15 minutes after the last request)."""
        now = time.time()
        if now - self.caffeinate_at < 300:
            return
        self.caffeinate_at = now
        try:
            if self.caffeinate and self.caffeinate.poll() is None:
                self.caffeinate.terminate()
            self.caffeinate = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-t", "900"],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    def stay_reachable(self):
        """While phone access is on, keep the Mac from sleeping when it is plugged in (caffeinate -s only
        holds on mains power), so the phone can reach it. Ends with the engine."""
        want = self.phone["enabled"]
        alive = self.awake_on_power is not None and self.awake_on_power.poll() is None
        if want and not alive:
            try:
                self.awake_on_power = subprocess.Popen(["/usr/bin/caffeinate", "-s", "-w", str(os.getpid())],
                                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
        elif not want and alive:
            self.awake_on_power.terminate()
            self.awake_on_power = None

    @staticmethod
    def phone_settings(st):
        return {"enabled": bool(st.get("phoneAccess")), "token": st.get("phoneToken") or "", "away": bool(st.get("phoneAway"))}

    def phone_info(self):
        away = tailscale_address() if self.phone["away"] else ""
        names = ([away] if away else []) + network_names() if self.door else []      # the first one is in the QR code
        urls = [f"http://{n}:{self.port}/?t={self.phone['token']}" for n in names]
        qr = ""
        if urls:
            try:
                import qrcode
                import qrcode.image.svg
                img = qrcode.make(urls[0], image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
                qr = img.to_string(encoding="unicode")
            except Exception as e:
                log.warning("qr failed: %s", e)
        return {"enabled": self.phone["enabled"], "open": bool(self.door), "port": self.port, "portOk": self.port_ok,
                "away": self.phone["away"], "tailscale": bool(away),
                "urls": urls, "qr": qr}

    async def get_phone(self, request):
        return web.json_response(await asyncio.to_thread(self.phone_info))

    async def set_phone(self, request):
        d = await request.json()
        changes = {}
        if "enabled" in d:
            changes["phoneAccess"] = bool(d["enabled"])
        if "away" in d:
            changes["phoneAway"] = bool(d["away"])
        if d.get("newToken") or (d.get("enabled") and not self.phone["token"]):
            changes["phoneToken"] = secrets.token_urlsafe(18)
        st = self.db.update_settings(changes)
        self.phone = self.phone_settings(st)
        self.bus.close(only_phones=True)     # each request is checked, but an open page's stream was let in under the old settings
        self.stay_reachable()
        await self.set_door()
        return web.json_response(await asyncio.to_thread(self.phone_info))

    # ---- pages ---------------------------------------------------------------
    async def index(self, request):
        return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    # ---- library -------------------------------------------------------------
    async def library(self, request):
        books = []
        for b in self.db.books():
            books.append({"id": b["id"], "title": b["title"], "author": b["author"], "format": b["format"],
                          "chapters": b["n_chapters"], "paras": b["n_paras"], "cover": bool(b["has_cover"]),
                          "percent": b["percent"] or 0, "lastOpened": b["last_opened"], "added": b["added"]})
        return web.json_response({"books": books, "last": self.db.last_book(), "words": self.db.word_stats(),
                                  "jobs": list(self.jobs.values())})

    async def book(self, request):
        bid = book_id(request.match_info["id"])
        meta = self.db.book(bid)
        b = self.lib.get(bid)
        if not meta or not b:
            return web.json_response({"error": "not found"}, status=404)
        self.db.touch_book(bid)
        toc = [{"title": c["title"], "n": len(c["paras"]), "sections": c.get("sections", [])} for c in b["chapters"]]
        return web.json_response({"id": bid, "title": b["title"], "author": b.get("author"), "format": b["format"],
                                  "toc": toc, "progress": self.db.progress(bid),
                                  "translated": self.db.count_translations(bid)})

    async def chapter(self, request):
        bid = book_id(request.match_info["id"])
        n = int(request.match_info["n"])
        b = self.lib.get(bid)
        if not b or not (0 <= n < len(b["chapters"])):
            return web.json_response({"error": "not found"}, status=404)
        c = b["chapters"][n]
        tr = self.db.translations_for(bid, n)
        return web.json_response({"n": n, "title": c["title"], "paras": c["paras"],
                                  "tr": {str(k): v for k, v in tr.items()}})

    async def cover(self, request):
        bid = book_id(request.match_info["id"])
        for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
            f = BOOKS / bid / f"cover{ext}"
            if f.exists():
                return web.FileResponse(f, headers={"Cache-Control": "max-age=86400"})
        raise web.HTTPNotFound()

    async def rename_book(self, request):
        bid = book_id(request.match_info["id"])
        d = await request.json()
        title = str(d.get("title") or "").strip()[:200]
        author = str(d.get("author") or "").strip()[:200] or None
        b = self.lib.get(bid)
        if not b or not title:
            return web.json_response({"error": "not found"}, status=404)
        self.lib.save(bid, {**b, "title": title, "author": author})
        self.db.x("UPDATE books SET title=?, author=? WHERE id=?", (title, author, bid))
        return web.json_response({"ok": True, "title": title, "author": author})

    async def delete_book(self, request):
        bid = book_id(request.match_info["id"])
        self.db.delete_book(bid)
        self.lib.forget(bid)
        shutil.rmtree(BOOKS / bid, ignore_errors=True)
        return web.json_response({"ok": True})

    async def progress(self, request):
        d = await request.json()
        bid, ch, para = d["book"], int(d["ch"]), int(d["para"])
        b = self.lib.get(bid)
        if b:
            self.db.set_progress(bid, ch, para, percent(b, ch, para))
        return web.json_response({"ok": True})

    # ---- import --------------------------------------------------------------
    async def import_book(self, request):
        if request.content_type.startswith("multipart/"):
            reader = await request.multipart()
            field = await reader.next()
            while field is not None and field.name != "file":
                field = await reader.next()
            if field is None:
                return web.json_response({"error": "no file"}, status=400)
            name = Path(field.filename or "book").name
            if Path(name).suffix.lower() not in (".epub", ".pdf"):
                return web.json_response({"error": "Only EPUB and PDF files are supported."}, status=400)
            tmp = BOOKS / f".upload-{uuid.uuid4().hex}{Path(name).suffix.lower()}"
            h = hashlib.sha1()
            try:
                with open(tmp, "wb") as f:
                    while chunk := await field.read_chunk(1 << 20):
                        f.write(chunk)
                        h.update(chunk)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            digest = h.hexdigest()
        else:
            d = await request.json()
            src = Path(str(d.get("path", ""))).expanduser()
            inbox = (SUPPORT / "inbox").resolve()
            staged = src.resolve().parent == inbox
            if not staged and os.environ.get("ZW_STANDALONE") != "1":
                return web.json_response({"error": "not allowed"}, status=403)
            if src.suffix.lower() not in (".epub", ".pdf"):
                return web.json_response({"error": "Only EPUB and PDF files are supported."}, status=400)
            if not src.is_file():
                return web.json_response({"error": "file not found"}, status=400)
            name = re.sub(r"^[0-9A-Fa-f]{8}-", "", src.name) if staged else src.name
            tmp = BOOKS / f".upload-{uuid.uuid4().hex}{src.suffix.lower()}"
            await asyncio.to_thread(shutil.move if staged else shutil.copyfile, src, tmp)

            def sha(path):
                h = hashlib.sha1()
                with open(path, "rb") as f:
                    while chunk := f.read(1 << 20):
                        h.update(chunk)
                return h.hexdigest()

            digest = await asyncio.to_thread(sha, tmp)
        bid = digest[:16]
        running = next((j for j in self.jobs.values() if j["book"] == bid and j["state"] == "running"), None)
        if (self.db.book(bid) and (BOOKS / bid / "book.json").exists()) or running:
            tmp.unlink(missing_ok=True)
            return web.json_response({"exists": True, "id": bid} if not running else {"job": running})
        job = {"id": uuid.uuid4().hex[:8], "book": bid, "name": name, "state": "running", "pct": 0.0,
               "msg": "Waiting…" if self.import_lock.locked() else "Opening…"}
        self.jobs[job["id"]] = job
        asyncio.create_task(self._run_import(job, tmp, name, bid))
        return web.json_response({"job": job})

    async def _run_import(self, job, tmp, name, bid):
        loop = asyncio.get_running_loop()

        def progress(frac, msg):
            job["pct"], job["msg"] = round(frac, 3), msg
            loop.call_soon_threadsafe(self.bus.publish, {"type": "import", **job})

        try:
            async with self.import_lock:            # one book at a time: parsing/OCR is heavy on 8 GB
                book, cover = await asyncio.to_thread(importer.parse_book, tmp, OCR_BIN, progress, name)
            d = BOOKS / bid
            d.mkdir(parents=True, exist_ok=True)
            final = d / f"original{tmp.suffix}"
            tmp.rename(final)
            self.lib.save(bid, book)
            if cover:
                (d / f"cover{cover[1] if cover[1] in ('.jpg', '.jpeg', '.png', '.gif', '.webp') else '.jpg'}").write_bytes(cover[0])
            self.db.add_book({"id": bid, "title": book["title"], "author": book.get("author"),
                              "format": book["format"], "lang": book.get("lang"),
                              "n_chapters": len(book["chapters"]),
                              "n_paras": sum(len(c["paras"]) for c in book["chapters"]),
                              "has_cover": bool(cover), "source_name": name})
            job.update(state="done", pct=1.0, msg="Done", title=book["title"], skipped=book.get("skipped") or [])
        except Exception as e:
            log.exception("import failed")
            tmp.unlink(missing_ok=True)
            job.update(state="error", msg=str(e) if isinstance(e, importer.ImportError_) else f"Import failed: {e}")
        self.bus.publish({"type": "import", **job})

    # ---- translation ------------------------------------------------------------
    async def translate(self, request):
        """The page being read asks for the English it lacks. It arrives as "tr" events."""
        d = await request.json()
        self.translator.want(book_id(d.get("book")), d.get("items"), retry=bool(d.get("retry")))
        return web.json_response(self.translator.status)

    def ai_info(self):
        s, have = self.db.settings(), translator.keys()
        return {"provider": s["aiProvider"], "words": s["aiWords"], "ollamaUrl": s["aiOllamaUrl"],
                "suggested": translator.SUGGESTED,
                "models": {p: s[k] for p, k in translator.MODEL_SETTING.items()},
                "keys": {p: p in have for p in translator.WITH_KEY}}       # whether there is one, never the key

    async def get_ai(self, request):
        return web.json_response(self.ai_info())

    async def set_ai(self, request):
        d = await request.json()
        changes = {"aiProvider": d.get("provider"), "aiOllamaUrl": d.get("ollamaUrl"), "aiWords": d.get("words")}
        for p, model in (d.get("models") or {}).items():
            if p in translator.MODEL_SETTING and isinstance(model, str) and model.strip():
                changes[translator.MODEL_SETTING[p]] = model.strip()
        self.db.update_settings({k: v for k, v in changes.items() if v is not None})
        for p, key in (d.get("keys") or {}).items():
            if p in translator.WITH_KEY and isinstance(key, str) and len(key) <= 500:
                await asyncio.to_thread(translator.save_key, p, key.strip())
        await self.translator.close()        # a service that is no longer wanted must not fail later on
        self.translator.fresh_start()
        return web.json_response(self.ai_info())

    async def test_ai(self, request):
        """Settings ▸ Try it: one short sentence, through the chosen service."""
        try:
            text, model = await translator.translate(self.db.settings(), translator.SAMPLE)
        except (translator.ServiceError, translator.Declined) as e:
            return web.json_response({"ok": False, "message": str(e)})
        return web.json_response({"ok": True, "de": translator.SAMPLE, "en": text, "model": model})

    async def explain(self, request):
        """A German word was pressed: what it means in its sentence. Kept, so asking again is free ("again" asks anew)."""
        d, s = await request.json(), self.db.settings()
        word, sentence, english = (str(d.get(k) or "").strip() for k in ("word", "sentence", "english"))
        if not word or len(word) > 100:
            return web.json_response({"error": "no word"}, status=400)
        if s["aiProvider"] == "off" or not s["aiWords"]:
            return web.json_response({"error": "off"}, status=409)
        key = (word, sentence)
        found = None if d.get("again") else self.db.word_note(*key)
        if not found:
            task = self.explaining.get(key)
            if not task:
                task = self.explaining[key] = asyncio.create_task(self._explain(s, word, sentence, english))
                task.add_done_callback(lambda _: self.explaining.pop(key, None))
            try:
                found = await asyncio.shield(task)      # the card may be closed meanwhile: the answer is kept all the same
            except (translator.ServiceError, translator.Declined) as e:
                return web.json_response({"ok": False, "message": str(e)})
        note, model = found
        return web.json_response({"ok": True, "note": note, "model": model, "freq": self.freq.of(word, "de")})

    async def _explain(self, settings, word, sentence, english):
        note, model = await explain.explain(settings, word, sentence, english)
        self.db.save_word_note(word, sentence, model, note)
        return note, model

    async def translated(self, request):
        bid = book_id(request.match_info["id"])
        b = self.lib.get(bid)
        if not b:
            return web.json_response({"error": "not found"}, status=404)
        done = {(r["chapter"], r["para"]): r["model"] for r in
                self.db.q("SELECT chapter, para, model FROM translations WHERE book_id=?", (bid,))}
        total = have = 0
        by = {}
        for n, c in enumerate(b["chapters"]):
            for i, p in enumerate(c["paras"]):
                if p.get("k") == "s":
                    continue
                total += 1
                m = done.get((n, i))
                if m is not None:
                    have += 1
                    by[m] = by.get(m, 0) + 1
        return web.json_response({"total": total, "translated": have, "by": by})

    # ---- bookmarks ------------------------------------------------------------
    async def get_bookmarks(self, request):
        return web.json_response({"bookmarks": self.db.bookmarks(book_id(request.match_info["id"]))})

    async def add_bookmark(self, request):
        bid = book_id(request.match_info["id"])
        d = await request.json()
        ch, para = int(d["ch"]), int(d["para"])
        p = self.lib.para(bid, ch, para)
        if p is None:
            return web.json_response({"error": "not found"}, status=404)
        nid = self.db.add_bookmark(bid, ch, para, str(d.get("note") or "")[:2000], p["t"][:160])
        return web.json_response({"id": nid, "bookmarks": self.db.bookmarks(bid)})

    async def edit_bookmark(self, request):
        self.db.update_bookmark(int(request.match_info["bid"]), str((await request.json()).get("note") or "")[:2000])
        return web.json_response({"ok": True})

    async def delete_bookmark(self, request):
        self.db.delete_bookmark(int(request.match_info["bid"]))
        return web.json_response({"ok": True})

    # ---- words I know / words I may not know ------------------------------------------
    def _mark_info(self, form, lang):
        key = (form, lang)
        hit = self.marks_cache.get(key)
        if hit is None:
            lemma = self.dict.lemma_of(form) if lang == "de" else None
            rank = (self.freq.of(form, lang) or {}).get("rank")
            lrank = (self.freq.of(lemma, lang) or {}).get("rank") if lemma else None
            alts = self.dict.lemmas_of(form) if lang == "de" else set()
            hit = (lemma, rank, lrank, alts)
            if len(self.marks_cache) > 60000:
                self.marks_cache.clear()
            self.marks_cache[key] = hit
        return hit

    def _is_rare(self, form, lang, level, known, mid_cap):
        lemma, rank, lrank, alts = self._mark_info(form, lang)
        if lemma is None and mid_cap:
            return False, lemma                      # a name (Gregor, Samsa), not vocabulary
        if (lemma or form).lower() in known or form.lower() in known or alts & known:
            return False, lemma
        common = (rank is not None and rank <= level) or (lrank is not None and lrank <= level)
        return not common, lemma

    async def marks(self, request):
        d = await request.json()
        lang = "en" if d.get("lang") == "en" else "de"
        st = self.db.settings()
        level, known = int(st.get("knownLevel") or 0), self.db.known(lang)
        out = {}
        for w in (d.get("words") or [])[:3000]:
            if not isinstance(w, str) or len(w) < 3:
                continue
            rare, lemma = self._is_rare(w, lang, level, known, w[:1].isupper())
            out[w] = {"rare": rare, "lemma": lemma}
        return web.json_response({"marks": out})

    def _base_form(self, word, lang):
        """What "known" is stored under, so that it covers every form of the word."""
        return (self.dict.lemma_of(word) if lang == "de" else None) or word

    async def set_known(self, request):
        d = await request.json()
        word = str(d.get("word") or "").strip()
        if not word:
            return web.json_response({"error": "no word"}, status=400)
        lang = "en" if d.get("lang") == "en" else "de"
        self.db.set_known(self._base_form(word, lang), lang, bool(d.get("known", True)))
        self.coverage_cache.clear()
        return web.json_response({"ok": True})

    async def coverage(self, request):
        """How many of the words in this book you probably know (level + words marked as known)."""
        bid = book_id(request.match_info["id"])
        b = self.lib.get(bid)
        if not b:
            return web.json_response({"error": "not found"}, status=404)
        st = self.db.settings()
        level, known = int(st.get("knownLevel") or 0), self.db.known("de")
        key = (bid, level, len(known), hash(frozenset(known)))
        if key not in self.coverage_cache:
            def compute():
                total = rare = 0
                for ch in b["chapters"]:
                    for p in ch["paras"]:
                        if p["k"] != "p":
                            continue
                        toks = re.findall(r"[^\W\d_]{3,}", p["t"])
                        for j, w in enumerate(toks):
                            is_rare, lemma = self._is_rare(w, "de", level, known, w[:1].isupper() and j > 0)
                            if lemma is None and w[:1].isupper():
                                continue
                            total += 1
                            rare += is_rare
                return {"known": round(100 * (total - rare) / max(1, total)), "words": total}
            self.coverage_cache[key] = await asyncio.to_thread(compute)
        return web.json_response(self.coverage_cache[key])

    # ---- saved words ------------------------------------------------------------
    async def words(self, request):
        q = request.query
        due = q.get("due") == "1"
        ws = self.db.words(q.get("q") or None, due_only=due)
        if due:
            for w in ws:
                w["intervals"] = lexicon.preview_intervals(w)
        known = {lang: self.db.known(lang) for lang in ("de", "en")}
        for w in ws:
            w["freq"] = self.freq.of(w["word"], w["lang"])
            w["known"] = self._base_form(w["word"], w["lang"]).lower() in known[w["lang"]]
        return web.json_response({"words": ws, "stats": self.db.word_stats()})

    async def add_word(self, request):
        d = await request.json()
        if not d.get("word"):
            return web.json_response({"error": "missing word"}, status=400)
        wid, existed = self.db.add_word({**d, "lang": "en" if d.get("lang") == "en" else "de"})
        return web.json_response({"id": wid, "existed": existed, "stats": self.db.word_stats()})

    async def delete_word(self, request):
        self.db.delete_word(int(request.match_info["id"]))
        return web.json_response({"ok": True, "stats": self.db.word_stats()})

    async def review_word(self, request):
        wid = int(request.match_info["id"])
        grade = max(0, min(3, int((await request.json()).get("grade", 2))))
        w = self.db.word(wid)
        if not w:
            return web.json_response({"error": "not found"}, status=404)
        f = lexicon.schedule(w, grade)
        self.db.update_schedule(wid, f)
        return web.json_response({"ok": True, "intervals": lexicon.preview_intervals(f), "stats": self.db.word_stats()})

    # ---- speech -------------------------------------------------------------
    async def speech(self, request):
        q = request.query
        bid, ch, idx, lang = q["book"], int(q["ch"]), int(q["idx"]), q.get("lang", "de")
        para = self.lib.para(bid, ch, idx)
        if para is None:
            return web.json_response({"error": "not found"}, status=404)
        s = self.db.settings()
        if lang == "en":
            text = self.db.translation(bid, ch, idx)
            if text is None:
                return web.json_response({"error": "not translated"}, status=409)
            voice, rate = q.get("voice") or s["enVoice"], q.get("rate", s["enRate"])
        else:
            text = para["t"]
            voice, rate = q.get("voice") or s["deVoice"], q.get("rate", s["deRate"])
        if not re.search(r"[^\W\d_]", text):
            return web.json_response({"skip": True, "nseg": 1, "seg": 0})
        segs = segments(text)
        k = max(0, int(q.get("seg", 0)))
        if k >= len(segs):            # a page still holding the old, finer split asks for a piece that no longer exists
            return web.json_response({"skip": True, "nseg": len(segs), "seg": k})
        off, seg_text = segs[k]
        if k == 0:                    # the reader will want the rest of the paragraph within seconds: start it now
            for _, t in segs[1:]:
                self._speak_later(t, voice, int(rate))
        try:
            res = await self.tts.clip(seg_text, voice, int(rate))
        except Exception as e:
            log.warning("tts failed: %s", e)
            return web.json_response({"error": "tts", "detail": str(e)[:200]}, status=502)
        words = [[a + off, b + off, t0, t1] for a, b, t0, t1 in res["words"]]
        return web.json_response({"url": f"/audio/{res['key']}.mp3", "words": words, "seg": k,
                                  "start": off, "end": off + len(seg_text),
                                  "nseg": len(segs), "rate": res["rate"], "voice": res["voice"]})

    def _speak_later(self, text, voice, rate):
        task = asyncio.create_task(self.tts.clip(text, voice, rate))
        self._bg.add(task)

        def done(t):
            self._bg.discard(t)
            if not t.cancelled() and t.exception():
                log.info("background speech failed: %s", t.exception())
        task.add_done_callback(done)

    async def preview_voice(self, request):
        q = request.query
        sample = q.get("text") or ("Es war einmal ein Buch, das in zwei Sprachen sprach." if q.get("lang") == "de"
                                   else "Once upon a time there was a book that spoke in two tongues.")
        try:
            res = await self.tts.clip(sample, q["voice"], int(q.get("rate", 0)))
        except Exception as e:
            return web.json_response({"error": "tts", "detail": str(e)[:200]}, status=502)
        return web.json_response({"url": f"/audio/{res['key']}.mp3"})

    async def audio(self, request):
        key = request.match_info["key"]
        if not key.isalnum():
            raise web.HTTPNotFound()
        f = AUDIO / f"{key}.mp3"
        if not f.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(f, headers={"Content-Type": "audio/mpeg", "Cache-Control": "max-age=31536000"})

    async def voices(self, request):
        return web.json_response({"voices": await self.tts.voices()})

    # ---- settings / models ------------------------------------------------------
    async def get_settings(self, request):
        return web.json_response(self.db.settings())

    async def set_settings(self, request):
        d = await request.json()
        for k in [k for k in d if k.startswith(("phone", "ai"))]:   # only on the Mac, via /api/phone and /api/ai
            d.pop(k)
        return web.json_response(self.db.update_settings(d))

    # ---- events -------------------------------------------------------------
    async def events(self, request):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                           "X-Accel-Buffering": "no"})
        q = asyncio.Queue(maxsize=500)
        self.bus.subs.add(q)
        if not self.from_this_mac(request):
            self.bus.phones.add(q)
        try:
            await resp.prepare(request)
            await resp.write(b": hello\n\n")
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), 15)
                    if msg is None:
                        break
                    await resp.write(f"data: {json.dumps(msg, ensure_ascii=False)}\n\n".encode())
                except asyncio.TimeoutError:
                    await resp.write(b": ping\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.bus.subs.discard(q)
            self.bus.phones.discard(q)
        return resp

    # ---- wiring -------------------------------------------------------------
    def build(self):
        app = web.Application(middlewares=[self.auth], client_max_size=1024 ** 3)
        r = app.router
        r.add_get("/", self.index)
        r.add_get("/api/library", self.library)
        r.add_post("/api/import", self.import_book)
        r.add_get("/api/books/{id}", self.book)
        r.add_delete("/api/books/{id}", self.delete_book)
        r.add_post("/api/books/{id}/meta", self.rename_book)
        r.add_get("/api/books/{id}/ch/{n}", self.chapter)
        r.add_get("/cover/{id}", self.cover)
        r.add_post("/api/progress", self.progress)
        r.add_get("/api/books/{id}/translated", self.translated)
        r.add_post("/api/translate", self.translate)
        r.add_post("/api/explain", self.explain)
        r.add_get("/api/ai", self.get_ai)
        r.add_post("/api/ai", self.set_ai)
        r.add_post("/api/ai/test", self.test_ai)
        r.add_get("/api/speech", self.speech)
        r.add_get("/api/voice-preview", self.preview_voice)
        r.add_get("/audio/{key}.mp3", self.audio)
        r.add_get("/api/voices", self.voices)
        r.add_get("/api/settings", self.get_settings)
        r.add_post("/api/settings", self.set_settings)
        r.add_get("/api/phone", self.get_phone)
        r.add_post("/api/phone", self.set_phone)
        r.add_post("/api/marks", self.marks)
        r.add_post("/api/known", self.set_known)
        r.add_get("/api/books/{id}/coverage", self.coverage)
        r.add_get("/api/books/{id}/bookmarks", self.get_bookmarks)
        r.add_post("/api/books/{id}/bookmarks", self.add_bookmark)
        r.add_post("/api/bookmarks/{bid}", self.edit_bookmark)
        r.add_delete("/api/bookmarks/{bid}", self.delete_bookmark)
        r.add_get("/api/words", self.words)
        r.add_post("/api/words", self.add_word)
        r.add_delete("/api/words/{id}", self.delete_word)
        r.add_post("/api/words/{id}/review", self.review_word)
        r.add_get("/api/events", self.events)
        r.add_static("/static/", WEB, show_index=False, append_version=False)
        return app


def housekeeping():
    """Remove leftovers of interrupted imports."""
    cutoff = time.time() - 3600
    for f in list(BOOKS.glob(".upload-*")) + list((SUPPORT / "inbox").glob("*")):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except Exception:
            pass


async def main():
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(LOGS / "backend.log", maxBytes=1_000_000, backupCount=2),
                                  logging.StreamHandler(sys.stderr)])
    housekeeping()
    token = os.environ.get("ZW_TOKEN") or secrets.token_hex(16)
    port = int(os.environ.get("ZW_PORT", "47800"))
    a = App(token)
    await a.listen(port)
    print(f"ZW_READY {a.port} {token}", flush=True)
    log.info("listening on 127.0.0.1:%s", a.port)
    a.stay_reachable()

    async def prune_forever():
        while True:
            await asyncio.to_thread(prune_cache)
            await asyncio.sleep(1800)

    async def back_up_forever():
        while True:
            try:
                made = await asyncio.to_thread(backup.daily)
                if made:
                    log.info("library backed up to %s", made.name)
            except Exception:
                log.exception("library backup failed")
            await asyncio.sleep(3600)

    jobs = [asyncio.create_task(prune_forever()), asyncio.create_task(back_up_forever())]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, stop.set)

    parent = os.getppid()

    async def watchdog():           # quit if the app window process disappears
        while not stop.is_set():
            await asyncio.sleep(2)
            if os.environ.get("ZW_STANDALONE") != "1" and os.getppid() != parent:
                stop.set()

    jobs.append(asyncio.create_task(watchdog()))     # kept referenced, or Python may drop them
    await stop.wait()
    log.info("shutting down")
    await a.translator.close()
    a.bus.close()
    for c in (a.caffeinate, a.awake_on_power):
        if c and c.poll() is None:
            c.terminate()
    await a.runner.cleanup()


def run():
    asyncio.run(main())
