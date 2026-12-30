"""Microsoft Edge neural voices (via edge-tts) with an on-disk cache and word timings."""
import asyncio
import hashlib
import json
import os
import re
import time

import edge_tts

from .paths import AUDIO

CACHE_LIMIT = 300 * 1024 * 1024      # prune the audio cache above this
FALLBACK_VOICES = [
    {"id": "de-DE-KatjaNeural", "locale": "de-DE", "gender": "Female"},
    {"id": "de-DE-ConradNeural", "locale": "de-DE", "gender": "Male"},
    {"id": "de-DE-TanjaNeural", "locale": "de-DE", "gender": "Female"},
    {"id": "de-DE-ChristophNeural", "locale": "de-DE", "gender": "Male"},
    {"id": "en-GB-RyanNeural", "locale": "en-GB", "gender": "Male"},
    {"id": "en-GB-SoniaNeural", "locale": "en-GB", "gender": "Female"},
    {"id": "en-US-AriaNeural", "locale": "en-US", "gender": "Female"},
    {"id": "en-US-AndrewNeural", "locale": "en-US", "gender": "Male"},
]
# Voices that still work with the service but are no longer listed by it.
EXTRA_DE = ["de-DE-KatjaNeural", "de-DE-ConradNeural", "de-DE-AmalaNeural", "de-DE-KillianNeural",
            "de-DE-FlorianMultilingualNeural", "de-DE-SeraphinaMultilingualNeural"]


def speakable(text: str) -> str:
    t = text.replace("\n", " ")
    t = re.sub(r"[»«›‹„“”]", '"', t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def segments(text: str, limit=1500, target=1200):
    """Pieces the voice reads in one go -> [(start_offset, segment_text)].
    A paragraph is read whole, with no stops between its sentences; only a very long one
    (over `limit` characters) is split, at sentence ends, into pieces of about `target`."""
    body = text.strip()
    if not body:
        return [(0, text)]
    if len(body) <= limit:
        return [(len(text) - len(text.lstrip()), body)]
    ends = [m.end() for m in re.finditer(r"[.!?…;:][»«“”\"')\]]*(?=\s)", text)] + [len(text)]
    out, start, prev = [], 0, None
    for e in ends:
        if e - start > target and prev is not None and prev > start:
            seg = text[start:prev]
            if seg.strip():
                out.append((start + len(seg) - len(seg.lstrip()), seg.strip()))
            start = prev
        prev = e
    seg = text[start:]
    if seg.strip():
        if out and len(seg.strip()) < 200:        # a short tail joins the piece before it
            o0 = out[-1][0]
            out[-1] = (o0, text[o0:].strip())
        else:
            out.append((start + len(seg) - len(seg.lstrip()), seg.strip()))
    return out or [(0, text)]


def map_words(text: str, words):
    """Find each spoken word in the displayed paragraph -> [start, end, t0, t1]."""
    out, pos = [], 0
    low = text.lower()
    for w in words:
        wt = w["text"].strip()
        if not wt:
            continue
        i = text.find(wt, pos)
        if i < 0 or i - pos > 60:
            i = low.find(wt.lower(), pos)
        if i < 0 or i - pos > 60:
            continue
        t0 = w["offset"] / 1e7
        out.append([i, i + len(wt), round(t0, 3), round(t0 + w["duration"] / 1e7, 3)])
        pos = i + len(wt)
    return out


class TTS:
    def __init__(self):
        self.inflight = {}
        self.sem = asyncio.Semaphore(3)
        self._voices = None

    async def voices(self):
        if self._voices is None:
            try:
                vs = await asyncio.wait_for(edge_tts.list_voices(), 10)
                lst = [{"id": v["ShortName"], "locale": v["Locale"], "gender": v["Gender"]}
                       for v in vs if v["Locale"][:2] in ("de", "en")]
                ids = {v["id"] for v in lst}
                for extra in EXTRA_DE:
                    if extra not in ids:
                        lst.append({"id": extra, "locale": "de-DE",
                                    "gender": "Male" if any(n in extra for n in ("Conrad", "Killian", "Florian")) else "Female"})
                # multilingual voices can also read German
                self._voices = sorted(lst, key=lambda v: (v["locale"], v["id"]))
            except Exception:
                return FALLBACK_VOICES
        return self._voices

    async def clip(self, text: str, voice: str, rate: int):
        rate = max(-50, min(100, int(rate)))
        key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:24]
        mp3, meta = AUDIO / f"{key}.mp3", AUDIO / f"{key}.json"
        if mp3.exists() and meta.exists():
            try:
                os.utime(mp3, None)
                return {"key": key, **json.loads(meta.read_text())}
            except Exception:
                pass
        task = self.inflight.get(key)
        if task is None:
            task = self.inflight[key] = asyncio.create_task(self._make(key, text, voice, rate, mp3, meta))
            task.add_done_callback(lambda t: t.cancelled() or t.exception())      # mark retrieved
        return await asyncio.shield(task)       # a listener who leaves doesn't stop it for the others

    async def _make(self, key, text, voice, rate, mp3, meta):
        try:
            async with self.sem:
                comm = edge_tts.Communicate(speakable(text), voice, rate=f"{rate:+d}%", boundary="WordBoundary",
                                            receive_timeout=30)
                audio = bytearray()
                words = []
                async for ch in comm.stream():
                    if ch["type"] == "audio":
                        audio.extend(ch["data"])
                    elif ch["type"] == "WordBoundary":
                        words.append(ch)
            if not audio:
                raise RuntimeError("no audio received")
            info = {"words": map_words(text, words), "voice": voice, "rate": rate}
            tmp = mp3.with_suffix(".tmp")
            tmp.write_bytes(audio)
            tmp.rename(mp3)
            meta.write_text(json.dumps(info))
            return {"key": key, **info}
        finally:
            self.inflight.pop(key, None)


def prune_cache():
    files = []
    total = 0
    for f in AUDIO.glob("*.mp3"):
        st = f.stat()
        files.append((st.st_mtime, st.st_size, f))
        total += st.st_size
    if total <= CACHE_LIMIT:
        return
    files.sort()
    for _, size, f in files:
        if total <= CACHE_LIMIT * 0.7:
            break
        try:
            f.unlink()
            f.with_suffix(".json").unlink(missing_ok=True)
            total -= size
        except Exception:
            pass
