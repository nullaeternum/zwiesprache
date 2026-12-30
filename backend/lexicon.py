"""How common a word is (OpenSubtitles 2018 top-50k lists), which dictionary form it belongs to,
and spaced-repetition scheduling for the saved word list."""
import sqlite3
import threading
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

BANDS = [  # (max rank, pips, label)
    (500, 5, "essential — top 500"),
    (2000, 4, "very common — top 2,000"),
    (6000, 3, "common — top 6,000"),
    (20000, 2, "less common"),
    (50000, 1, "rare"),
]


class Frequency:
    def __init__(self):
        self.ranks = {}

    def _load(self, lang):
        if lang not in self.ranks:
            table = {}
            f = DATA / f"freq_{lang}.txt"
            if f.exists():
                with open(f, encoding="utf-8") as fh:
                    for i, line in enumerate(fh, 1):
                        w = line.split(" ", 1)[0]
                        table.setdefault(w, i)
            self.ranks[lang] = table
        return self.ranks[lang]

    def of(self, word, lang="de"):
        if not word:
            return None
        table = self._load(lang)
        w = word.strip().lower()
        rank = table.get(w)
        if rank is None and " " in w:              # "sich freuen", "das Haus"
            rank = table.get(w.split()[-1])
        for mx, pips, label in BANDS:
            if rank is not None and rank <= mx:
                return {"rank": rank, "pips": pips, "label": label}
        return {"rank": None, "pips": 0, "label": "very rare — not in the 50,000 most used words"}


class Dictionary:
    """German word forms from Wiktionary (data/dict_de.sqlite): Träumen -> Traum."""

    def __init__(self):
        f = DATA / "dict_de.sqlite"
        self.db = sqlite3.connect(f"file:{f}?mode=ro", uri=True, check_same_thread=False) if f.exists() else None
        self.lock = threading.Lock()

    def _q(self, sql, args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def lemma_of(self, form):
        """Fast best guess of the dictionary form, without sentence context (for marking a whole page)."""
        if not self.db:
            return None
        # the exact spelling first (Träumen -> Traum, not träumen), then other capitalisations
        for v in dict.fromkeys((form, form.lower(), form[:1].upper() + form[1:])):
            if self._q("SELECT 1 FROM lemma WHERE word=? LIMIT 1", (v,)):
                return v
            r = self._q("SELECT lemma, info FROM form WHERE form=? LIMIT 12", (v,))
            if r:   # a capitalised form is most likely a noun form (Träumen -> Traum), not a gerund
                r.sort(key=lambda x: (x[0][:1].isupper() != v[:1].isupper(), "gerund" in (x[1] or "")))
                return r[0][0]
        return None

    def lemmas_of(self, form):
        """Every dictionary form this spelling could belong to, lower-cased (gefunden -> gefunden, finden)."""
        if not self.db:
            return set()
        out = set()
        for v in dict.fromkeys((form, form.lower(), form[:1].upper() + form[1:])):
            if self._q("SELECT 1 FROM lemma WHERE word=? LIMIT 1", (v,)):
                out.add(v.lower())
            out.update(x[0].lower() for x in self._q("SELECT lemma FROM form WHERE form=? LIMIT 12", (v,)))
        return out


# ---- spaced repetition (a compact SM-2) -------------------------------------------
DAY = 86400.0


def schedule(card, grade, now=None):
    """grade: 0 again, 1 hard, 2 good, 3 easy. Returns the updated fields."""
    now = now or time.time()
    reps, ease, interval, lapses = card["reps"] or 0, card["ease"] or 2.5, card["interval"] or 0.0, card["lapses"] or 0
    if grade == 0:
        reps, lapses = 0, lapses + 1
        ease = max(1.3, ease - 0.2)
        interval = 10 / 1440                     # ten minutes
    else:
        if reps == 0:
            interval = {1: 0.5, 2: 1, 3: 3}[grade]
        elif reps == 1:
            interval = {1: 2, 2: 4, 3: 7}[grade]
        else:
            interval = interval * {1: 1.2, 2: ease, 3: ease * 1.35}[grade]
        ease = max(1.3, ease + {1: -0.15, 2: 0.0, 3: 0.15}[grade])
        reps += 1
    return {"reps": reps, "ease": round(ease, 3), "interval": round(interval, 4), "lapses": lapses,
            "due": now + interval * DAY}


def preview_intervals(card):
    """Human labels for what each answer would schedule (shown under the buttons)."""
    out = []
    for g in range(4):
        d = schedule(card, g)["interval"]
        out.append("10 min" if d < 0.02 else f"{round(d * 24)} h" if d < 1 else f"{round(d)} d" if d < 45 else f"{round(d / 30)} mo")
    return out
